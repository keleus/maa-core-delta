"""Exercise the packaged library and compare final battle decisions with ONNX."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from scripts.test_support import isolated_test
from .models import HERE, digest

SAMPLES = HERE / "samples.json"
CASES = json.loads(SAMPLES.read_text())
# Expected successful Core ML predictions and failed model initializations
# for skill, direction, bars, text detection and recognition. A disabled backend should not be attempted.
COUNTS = {
    "onnx": ([0, 0, 0, 0, 0], [0, 0, 0, 0, 0]),
    "native": ([3, 2, 1, 1, 5], [0, 0, 0, 0, 0]),
    "overlay": ([0, 2, 1, 1, 0], [1, 0, 0, 0, 1]),
    "missing": ([0, 0, 0, 0, 0], [1, 1, 1, 1, 1]),
}


def samples(folder):
    import cv2
    import numpy as np

    def prepare(row):
        name = row["name"]
        file = folder / (name + ".png")
        if not file.exists():
            subprocess.run(["curl", "-q", "-fsSL", "--proto", "=https", "--max-filesize", str(4 << 20),
                            "--connect-timeout", "15", "--max-time", "120", "--retry", "3", "--retry-all-errors",
                            "-o", file, row["url"]], check=True)
        if digest(file) != row["sha256"]:
            raise ValueError(f"fixture digest changed: {name}")
        image = cv2.imread(str(file), cv2.IMREAD_COLOR)
        if "bars" in row:
            canvas = cv2.resize(image, (1280, 720), interpolation=cv2.INTER_AREA)
        else:
            r = 32 if "skill" in row else 48
            if image.shape != (2*r, 2*r, 3):
                raise ValueError(f"wrong crop size: {name}")
            canvas = np.zeros((720, 1280, 3), np.uint8)
            canvas[360-r:360+r, 640-r:640+r] = image
        (folder / (name + ".bgr")).write_bytes(canvas.tobytes())

    folder.mkdir(exist_ok=True)
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(prepare, CASES))
    shutil.copyfile(SAMPLES, folder / SAMPLES.name)
    clock = np.zeros((34, 120, 3), np.uint8)
    cv2.putText(clock, "17:29:57", (4, 24), cv2.FONT_HERSHEY_DUPLEX, .66, (242,)*3, 1, cv2.LINE_AA)
    canvas = np.zeros((720, 1280, 3), np.uint8)
    canvas[52:188, 400:880] = cv2.resize(clock, (480, 136))
    (folder / "clock.bgr").write_bytes(canvas.tobytes())
    (folder / "clock.png").write_bytes(cv2.imencode(".png", canvas)[1].tobytes())


def measure(runtime, fixtures, mode):
    with isolated_test() as (home, env):
        if mode == "onnx":
            env["MAA_MYGO_DISABLE_COREML"] = "1"
        subprocess.run([sys.executable, "-IB", HERE / "probe.py", runtime.resolve(), fixtures.resolve(), mode],
                       env=env, cwd=home, check=True, timeout=180)
        return json.loads((home / "result.json").read_text())


def iou(a, b):
    x, y, w, h = a[:4]
    u, v, s, t = b[:4]
    if min(w, h, s, t) <= 0:
        return 0
    area = max(0, min(x+w, u+s) - max(x, u)) * max(0, min(y+h, v+t) - max(y, v))
    return area / (w*h + s*t - area)


def compare(report, baseline, version, mode):
    if report["version"] != version or (report["hits"], report["failures"]) != COUNTS[mode]:
        raise ValueError(f"incorrect version or backend counts: {report}")
    if (report["words"] != baseline["words"] or len(report["words"]) != 7
            or not any("基建" in word for word, _ in report["words"])):
        raise ValueError("Chinese OCR changed text or geometry")
    if report["clocks"] != [["17:29:57"]] * 3:
        raise ValueError(f"incorrect dorm clock: {report['clocks']}")
    for row in CASES:
        name = row["name"]
        values, original = report["results"][name], baseline["results"][name]
        if "bars" in row:
            # These three labels are far apart. Associate each with its one box.
            def associate(boxes):
                if len(boxes) != len(row["bars"]):
                    raise ValueError(f"changed detection count: {boxes}")
                matched = []
                for x, y in row["bars"]:
                    box, = [b for b in boxes if abs(b[0] + b[2]//2 - x) <= 24 and abs(b[1] + b[3]//2 - y) <= 16]
                    matched.append(box)
                return matched
            if any(iou(a, b) < .5 for a, b in zip(associate(values), associate(original), strict=True)):
                raise ValueError("changed operator boxes")
            continue
        skill = "skill" in row
        if (len(values) != (3 if skill else 4) or not all(0 <= p <= 1 for p in values)
                or abs(sum(values) - 1) > .001):
            raise ValueError(f"invalid scores: {name}")
        winner = values.index(max(values))
        expected = row["skill" if skill else "direction"][0][2]
        if winner != original.index(max(original)) or (
                expected is not None and (winner == 2 if skill else winner) != expected):
            raise ValueError(f"changed classification: {name} {values}")


def verify(runtime, fixtures):
    samples(fixtures)
    counts = {}
    for mode in COUNTS:
        if mode == "missing":
            # Work exclusively on the extracted test copy. Do not edit the ZIP.
            with tempfile.TemporaryDirectory(dir=runtime) as folder:
                models = runtime / "resource/mygo-coreml"
                moved = Path(folder) / "hidden"
                models.rename(moved)
                try:
                    report = measure(runtime, fixtures, mode)
                finally:
                    moved.rename(models)
        else:
            report = measure(runtime, fixtures, mode)
        if mode == "onnx":
            reference = report
        compare(report, reference, runtime.name, mode)
        counts[mode] = {k: report[k] for k in ("hits", "failures", "reviews")}
        print(f"{mode}: passed battle and dorm clock checks, {counts[mode]}", flush=True)
    return counts
