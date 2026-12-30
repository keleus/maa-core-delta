"""Build the r3 add-on on Linux. The Mac compiles and runs its Core ML graphs."""
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import tempfile
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

import alpha
import delta
import publish
from .. import build, models, release, targets
from ..targets import Target

HERE = Path(__file__).resolve().parent
ORT = "libonnxruntime.1.29.0.dylib"
WHEEL = ("https://files.pythonhosted.org/packages/41/f8/d375facf60edaf41f5732f9f689c98a800fcc52df5cf6ddfb406703eb5a1/"
         "onnxruntime-1.29.0-cp313-cp313-macosx_14_0_arm64.whl")
WHEEL_SHA = "be0f8ed688cfb1d4d5765a137193b7bfab0c8ea214eed99260b380bb525a3a7f"
HEADERS = {
    "onnxruntime_c_api.h": "acc0cf4b3f28d39339c76770d76164bb7a0637dc89f5fde764b4017b632f6743",
    "onnxruntime_ep_c_api.h": "e6c986c9e98583f8113b2c6bc3864814883b806d501cf24da4d239c45753e235",
    "onnxruntime_error_code.h": "5ce3b054e798eced8d14f5b86e98692fd33470463f96194ce0700a2d53dd8721",
}
LIBS = ("libMaaCore.dylib", "libMaaUtils.dylib", "libfastdeploy_ppocr.dylib", ORT)
PREFIX = "resource/mygo-r3/"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def get(path, url, digest):
    subprocess.run(["curl", "-q", "-fsSL", "--proto", "=https", "--retry", "3", "--max-time", "180",
                    "--max-filesize", str(96 << 20), "-o", path, url], check=True)
    if models.digest(path) != digest:
        raise ValueError(f"unexpected download: {path.name}")


def macho(data):
    if struct.unpack_from("<4I", data)[0:4:3] != (0xfeedfacf, 6) or struct.unpack_from("<I", data, 4)[0] != release.ARM64:
        raise ValueError("expected an arm64 Mach-O dylib")


def compile_adapter(work, rows):
    import ziglang
    for name, digest in HEADERS.items():
        get(work / name, "https://raw.githubusercontent.com/microsoft/onnxruntime/v1.29.0/"
            "include/onnxruntime/core/session/" + name, digest)
    (work / "specs.inc").write_text("\n".join(rows) + "\n")
    zig = Path(ziglang.__file__).parent / "zig"
    subprocess.run([zig, "cc", "-target", "aarch64-macos.14.0", "-O2", "-g0", "-shared", "-I", ".",
                    "-Wl,-install_name,@rpath/" + ORT, "-Wl,-compatibility_version,1.29.0",
                    HERE / "adapter.c", "-o", ORT], cwd=work, check=True)
    data = (work / ORT).read_bytes()
    macho(data)
    for symbol in (b"_OrtGetApiBase", b"_MaaMyGOOrtPrepareV3", b"_MaaMyGOOrtCountV3"):
        if symbol not in data:
            raise ValueError("missing adapter export")
    return data


def graph(path, spec):
    import onnx
    import numpy as np
    from ..preflight import check_model, predict
    key, _, size, shape, _ = spec
    digest = check_model(path, spec)
    original = onnx.load(path, load_external_data=False)
    model = models.specialize(path, spec)
    x, = model.graph.input
    y, = model.graph.output
    dims = models.input_shape(size)
    for tensor, expected in [(x, dims), (y, shape)]:
        for dim, n in zip(tensor.type.tensor_type.shape.dim, expected, strict=True):
            if dim.dim_param:
                dim.dim_value = n
            elif dim.dim_value != n:
                raise ValueError("unknown tensor shape")
    onnx.checker.check_model(model)
    data = model.SerializeToString(deterministic=True)
    predict(data, np.zeros(dims, dtype=np.float32), shape)
    names = (x.name, original.graph.output[0].name, y.name)
    if any(not re.fullmatch(r"[a-zA-Z0-9_./:-]+", name) for name in names):
        raise ValueError("unsupported tensor name")
    fields = [key, digest, *names, *dims[2:], shape, len(shape)]
    return data, json.dumps(fields).replace("[", "{").replace("]", "}") + ",", digest


def assemble(target, work, dest):
    # Prefer the authenticated Actions endpoint. Alpha.unpack verifies both
    # size and GitHub's SHA-256 for either download route before using the ZIP.
    runtime = target.runtime
    path = work / runtime.name
    with path.open("xb") as output:
        result = subprocess.run(["gh", "api", f"repos/{publish.UPSTREAM}/actions/artifacts/{runtime.artifact}/zip"],
                                stdout=output, timeout=600)
    if result.returncode:
        path.unlink()
    original, base = build.official(target, work)
    version = target.version(base)
    with ZipFile(original) as z:
        entries = delta.members(z)
        libs = {}
        for name in LIBS:
            data = z.read(entries[name])
            macho(release.arm64_slice(data))
            libs[name] = sha(data)
        paths = models.weights(work)
        for path in paths.values():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(z.read(entries[path.relative_to(work).as_posix()]))
    rows, files, weights = [], {}, {}
    for spec in models.SPECS:
        k = spec[0]
        data, row, digest = graph(paths[k], spec)
        rows.append(row)
        files[PREFIX + k + ".onnx"] = data
        weights[k] = digest
        print(k, "CPU preflight passed", digest, flush=True)
    files[ORT] = compile_adapter(work, rows)
    get(work / "ort.whl", WHEEL, WHEEL_SHA)
    with ZipFile(work / "ort.whl") as wheel:
        files["coreml-ort.dylib"] = wheel.read("onnxruntime/capi/" + ORT)
        macho(files["coreml-ort.dylib"])
        for name in ("LICENSE", "ThirdPartyNotices.txt"):
            files[PREFIX + "ORT-" + name] = wheel.read("onnxruntime/" + name)
    files[PREFIX + "LICENSE"] = (HERE.parents[1] / "LICENSE").read_bytes()
    builder = build.builder()
    files[PREFIX + "SOURCE.md"] = (
        f"Adapter source https://github.com/{publish.REPO}/tree/{builder['commit']}/coreml/r3\n"
        f"Original model source https://github.com/{publish.UPSTREAM}/tree/{target.commit}/resource\n"
        "ONNX Runtime v1.29.0 https://github.com/microsoft/onnxruntime/tree/v1.29.0\n"
    ).encode()
    dest.mkdir()
    path = dest / target.name
    with ZipFile(path, "x") as z:
        for name, data in sorted(files.items()):
            z.writestr(ZipInfo(version + "/" + name), data, compress_type=ZIP_DEFLATED, compresslevel=6)
    meta = dict(format=3, kind="macos-arm64-ort-coreml", target=target.encode(), builder=builder,
                core=version, official_version=base, libraries=libs, weights=weights,
                files={name: sha(data) for name, data in files.items()},
                full=dict(name=target.name, size=path.stat().st_size, digest=delta.sha256(path)))
    (dest / "manifest.json").write_text(json.dumps(meta, indent=2) + "\n")
    print(meta["full"], flush=True)
    return meta


def verify(folder, expected):
    if {p.name for p in folder.iterdir()} != {p.name for p in expected.iterdir()}:
        raise ValueError("unexpected r3 assets")
    for ref in expected.iterdir():
        path = folder / ref.name
        if path.is_symlink() or not path.is_file() or models.digest(path) != models.digest(ref):
            raise ValueError("independent rebuild differs: " + ref.name)


def main():
    phase = os.environ["PHASE"]
    target = Target.decode(json.loads(os.environ["COREML_TARGET"]))
    r = target.runtime
    if alpha.artifact_for(publish.api(f"repos/{publish.UPSTREAM}/actions/runs/{r.run}")) != r:
        raise ValueError("official build changed")
    dest = Path("dist")
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        if phase == "build":
            assemble(target, work, dest)
            return
        if phase != "audit":
            raise ValueError("unknown build phase")
        assemble(target, work, work / "expected")
        verify(dest, work / "expected")
        print("Verified both assets against an independent Ubuntu rebuild")


if __name__ == "__main__":
    main()
