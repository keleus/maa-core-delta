"""Bind a native replay to its source, inference inputs and runtime dependencies."""
import hashlib
import json
from pathlib import Path
import subprocess

from .models import HERE, digest

# Compare Git tree objects even in a sparse checkout. The resource tree is
# deliberately separate: only model and replay inputs affect native reuse.
TREES = ("CMakeLists.txt", "LICENSE", "3rdparty", "cmake", "include", "src/MaaCore",
         "src/MaaUtils", "tools/maadeps-download.py")
MARKER = b"MaaMyGO-version:"
FIELD_SIZE = 160


def fingerprint(source, runtime, rebuilt):
    tree = subprocess.check_output(["git", "ls-tree", "HEAD", "--", *TREES], cwd=source)
    if {row.split(b"\t")[1].decode() for row in tree.splitlines()} != set(TREES):
        raise ValueError("missing native source trees")
    files = [HERE / f for f in ("build.py", "compiler.py", "models.py", "check.py", "probe.py",
                                "samples.json", "requirements.txt", "baseline.py")]
    for pattern in ("native/*", "*.cmake", "*.patch"):
        files.extend(p for p in HERE.glob(pattern) if p.is_file())
    recipe = {p.relative_to(HERE).as_posix(): digest(p) for p in files}
    inputs = {p.name: digest(p) for p in runtime.glob("*.dylib") if p.name not in rebuilt}
    resource = runtime / "resource"
    for pattern in ("onnx/**", "PaddleOCR/**", "PaddleCharOCR/**", "ocr_compat/**"):
        for p in resource.glob(pattern + "/*"):
            if p.is_file():
                inputs[p.relative_to(runtime).as_posix()] = digest(p)
    inputs["resource/ocr_config.json"] = digest(resource / "ocr_config.json")
    return hashlib.sha256(tree + json.dumps([recipe, inputs], sort_keys=True).encode()).hexdigest()


def field(version):
    value = MARKER + version.encode("ascii")
    if len(value) >= FIELD_SIZE or b"\0" in value:
        raise ValueError("invalid packaged version")
    return value.ljust(FIELD_SIZE, b"\0")


def stamp(binary, previous, current):
    old = field(previous)
    if binary.count(MARKER) != 1 or old not in binary:
        raise ValueError("missing or ambiguous native version field")
    return binary.replace(old, field(current))
