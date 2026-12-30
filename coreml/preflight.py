"""Check upstream source and exercise the ONNX transformations before reserving a Mac."""
import json
import os
from pathlib import Path

import numpy as np
import onnxruntime as ort

from . import build, models
from .targets import Target


def predict(blob, image, expected):
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    session = ort.InferenceSession(blob, sess_options=options, providers=["CPUExecutionProvider"])
    result, = session.run(None, {session.get_inputs()[0].name: image})
    if result.shape != expected or result.dtype != np.float32 or not np.isfinite(result).all():
        raise ValueError("unexpected ONNX output shape, type or non-finite predictions")
    return result


def check_model(path, spec):
    name, _, size, shape, _ = spec
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= 128 << 20:
        raise ValueError(f"invalid ONNX input for {name}")
    # Same shape checks, direction head removal and FP16 graph as the Mac converter.
    adapted = models.specialize(path, spec)
    image = np.random.default_rng(42).random(models.input_shape(size), dtype=np.float32)
    original = predict(path.read_bytes(), image, shape)
    candidate = predict(adapted.SerializeToString(), image, shape)
    if name == "direction":
        # Mirror the native bridge's restoration of the final LogSoftmax.
        candidate = candidate - np.logaddexp.reduce(candidate, axis=1, keepdims=True)
    # The detector intentionally uses FP16. Real boxes and classification decisions
    # are compared against the unmodified ONNX path on the Mac, after packaging.
    if name != "bars" and not np.allclose(original, candidate, rtol=1e-5, atol=1e-5):
        raise ValueError(f"{name}: transformed classifier differs from ONNX")
    return models.digest(path)


def verify(source, target):
    build.validate_source(source, target)
    build.patch_core(source, dry_run=True)
    paths = models.weights(source)
    weights = {}
    for spec in models.SPECS:
        name = spec[0]
        weights[name] = check_model(paths[name], spec)
        print(f"{name}: ONNX source and transformed CPU probes passed, SHA-256 {weights[name]}", flush=True)
    return weights


if __name__ == "__main__":
    target = Target.decode(json.loads(os.environ["COREML_TARGET"]))
    weights = verify(Path("upstream").resolve(), target)
    if output := os.environ.get("GITHUB_OUTPUT"):
        with Path(output).open("a") as f:
            print("weights=" + json.dumps(weights, separators=(",", ":")), file=f)
