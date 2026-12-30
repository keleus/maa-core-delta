"""Compile five SHA-bound models for battle and OCR. Keep the original ONNX files."""
import hashlib
import json
from pathlib import Path
import platform
import re
import shutil
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
# key, model stem, input size, output shape, format
SPECS = (
    ("skill", "skill_ready_cls", 64, (1, 3), "NeuralNetwork"),
    ("direction", "deploy_direction_cls", 96, (1, 4), "NeuralNetwork"),
    ("bars", "operators_det", 640, (1, 5, 8400), "MLProgram"),
    ("det", "det", (544, 960), (1, 1, 544, 960), "MLProgram"),
    ("rec", "rec", (48, 320), (1, 40, 18710), "MLProgram"),
)


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def weights(runtime):
    return {key: (runtime / "resource/PaddleOCR" / stem / "inference.onnx" if key in ("det", "rec")
                  else runtime / "resource/onnx" / (stem + ".onnx")) for key, stem, *_ in SPECS}


def input_shape(size):
    h, w = size if isinstance(size, tuple) else (size, size)
    return (1, 3, h, w)


def hashes(folder):
    files = {}
    for f in sorted(folder.rglob("*")):
        if f.is_symlink():
            raise ValueError("compiled models must not contain links")
        if f.is_dir():
            continue
        name = f.relative_to(folder).as_posix()
        if not f.is_file() or not re.fullmatch(r"[\w./-]+", name, re.ASCII):
            raise ValueError("invalid model file")
        files[name] = digest(f)
    if not files:
        raise ValueError("empty compiled model")
    return files


def cache_ids(runtime):
    # Independent keys let two assets survive a one-model training update.
    toolchain = [digest(Path(__file__)), digest(HERE / "requirements.txt"), platform.machine(),
                 platform.mac_ver()[0], subprocess.check_output(["xcrun", "--show-sdk-build-version"], text=True).strip()]
    salt = hashlib.sha256(json.dumps(toolchain).encode()).hexdigest()[:24]
    return {name: f"macml-{name}-{salt}-{digest(path)}" for name, path in weights(runtime).items()}


def specialize(path, spec):
    import onnx
    key, _, size, shape, _ = spec
    model = onnx.load(path, load_external_data=False)
    if any(t.data_location == onnx.TensorProto.EXTERNAL for t in model.graph.initializer):
        raise ValueError("external data not supported")
    onnx.checker.check_model(model)
    graph = model.graph
    x, = graph.input
    y, = graph.output
    names = ("images", "output0") if key == "bars" else ("input", "output")
    ocr = key in ("det", "rec")
    if ocr:
        names = ("x", "fetch_name_0")
    if (x.name, y.name) != names:
        raise ValueError(f"{key}: input/output names changed")
    for tensor, expected in [(x, input_shape(size)), (y, shape)]:
        info = tensor.type.tensor_type
        if info.elem_type != onnx.TensorProto.FLOAT:
            raise ValueError("expected float input/output")
        for i, (dim, value) in enumerate(zip(info.shape.dim, expected, strict=True)):
            if dim.dim_value != value and not ((ocr or (i == 0 and key == "skill")) and dim.dim_param):
                raise ValueError(f"{key} model shape changed")
    if key == "direction":
        last = graph.node.pop()
        if (last.op_type != "LogSoftmax" or list(last.output) != [y.name] or len(last.input) != 1
                or not any(a.name == "axis" and a.i == 1 for a in last.attribute)):
            raise ValueError("unexpected direction classifier head")
        # Apple NeuralNetwork needs a single partition. Restore this op in MacModels.mm.
        y.name = last.input[0]
    elif key == "bars":
        from onnxruntime.transformers.float16 import convert_float_to_float16
        from onnxruntime.transformers.onnx_model import OnnxModel
        model = convert_float_to_float16(model, keep_io_types=True)
        OnnxModel(model).topological_sort()
    onnx.checker.check_model(model)
    return model


def compile_one(source, spec, destination):
    import numpy as np
    import onnx
    import onnxruntime as ort
    key, _, size, expected, fmt = spec
    shape = input_shape(size)
    model = specialize(source, spec)
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 2
    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_BASIC
    for dim, value in zip(model.graph.input[0].type.tensor_type.shape.dim, shape, strict=True):
        if dim.dim_param:
            opts.add_free_dimension_override_by_name(dim.dim_param, value)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        onnx.save(model, work / "model.onnx")
        opts.enable_profiling = True
        opts.profile_file_prefix = str(work / "trace")
        provider = {"ModelFormat": fmt, "MLComputeUnits": "CPUAndGPU" if key in ("det", "rec") else "CPUAndNeuralEngine",
                    "RequireStaticInputShapes": "1", "ModelCacheDirectory": str(work / "cache")}
        session = ort.InferenceSession(str(work / "model.onnx"), sess_options=opts,
                                       providers=[("CoreMLExecutionProvider", provider)])
        session.disable_fallback()
        tensor = np.random.default_rng(42).random(shape, dtype=np.float32)
        result, = session.run(None, {session.get_inputs()[0].name: tensor})
        profile = json.loads(Path(session.end_profiling()).read_text())
        del session
        nodes = [e["args"].get("provider") for e in profile if e["cat"] == "Node"]
        if (nodes != ["CoreMLExecutionProvider"] or result.shape != expected or result.dtype != np.float32
                or not np.isfinite(result).all()):
            raise ValueError(f"incomplete or invalid {key} conversion")
        bundle, = (work / "cache").rglob("compiled_model.mlmodelc")
        shutil.copytree(bundle, destination, symlinks=True)


def prepare(runtime, cache, header):
    if platform.system() != "Darwin" or platform.machine() != "arm64":
        raise ValueError("Core ML compilation requires Apple Silicon")
    paths = weights(runtime)
    keys = cache_ids(runtime)
    out = runtime / "resource/mygo-coreml"
    out.mkdir()
    fingerprint = ["// Generated from the verified runtime and compiled model files.",
                   "constexpr Fingerprint fingerprints[] = {"]
    identity = {}
    for index, spec in enumerate(SPECS):
        name = spec[0]
        key = keys[name]
        entry = cache / name
        label = entry / "identity.json"
        compiled = entry / (name + ".mlmodelc")
        if entry.is_symlink() or compiled.is_symlink() or label.is_symlink():
            raise ValueError("unexpected cache link")
        hit = False
        if label.is_file():
            data = json.loads(label.read_text())
            if data["key"] == key:
                if data["files"] != hashes(compiled):
                    raise ValueError(f"{name}: cached model corrupted")
                hit = True
        if not hit:
            if entry.exists():
                shutil.rmtree(entry)
            entry.mkdir(parents=True)
            compile_one(paths[name], spec, compiled)
            label.write_text(json.dumps({"key": key, "files": hashes(compiled)}, sort_keys=True))
        print(f"{name}: {'reused' if hit else 'converted'} {key}", flush=True)
        model = out / compiled.name
        shutil.copytree(compiled, model)
        files = hashes(model)
        sha = digest(paths[name])
        fingerprint.append(f'    {{ {index}, "", "{sha}" }},')
        for file, checksum in files.items():
            fingerprint.append(f'    {{ {index}, "{file}", "{checksum}" }},')
        identity[name] = {"onnx": sha, "files": files, "key": key}
    header.write_text("\n".join(fingerprint + ["};", ""]))
    return identity
