"""One MaaCore per process. Do not import another ORT or OpenCV into this process."""
import ctypes as c
import json
import os
from pathlib import Path
import sys

CALLBACK = c.CFUNCTYPE(None, c.c_int32, c.c_char_p, c.c_void_p)


def replay(runtime, fixtures, mode):
    home = Path(os.environ["MAA_MAC_HOME"]).resolve()
    if (home != Path.cwd() or os.environ.get("MAA_MAC_TEST") != "1"
            or not (home / ".maamac-test").is_file()):
        raise RuntimeError("use isolated_test")
    lib = c.CDLL(str(runtime / "libMaaCore.dylib"))
    ptr, text, size, flag, integer = c.c_void_p, c.c_char_p, c.c_uint64, c.c_uint8, c.c_int32

    def bind(name, result, *args):
        fn = getattr(lib, name)
        fn.restype, fn.argtypes = result, list(args)
        return fn

    def require(value, label):
        if not value:
            raise RuntimeError(f"{mode}: {label} failed")

    version = bind("AsstGetVersion", text)().decode()
    frame = bind("MaaMyGOFrameOcrV1", flag, ptr, ptr, size, text, CALLBACK, ptr)
    battle = bind("MaaMyGOBattleProbeV1", flag, ptr, ptr, size, integer, integer, integer, CALLBACK, ptr)
    count = bind("MaaMyGOModelCountV1", size, integer, integer)
    load = bind("AsstLoadResource", flag, text)
    events = []
    callback = CALLBACK(lambda code, data, _: events.append((code, data)))
    require(bind("AsstSetUserDir", flag, text)(os.fsencode(home)), "set user dir")
    require(load(os.fsencode(runtime)), "load resource")
    if mode == "overlay":
        # A valid model with different metadata. The overlay has priority over
        # the packaged weights, even though the original ONNX file still exists.
        name = "resource/onnx/skill_ready_cls.onnx"
        dest = home / "ota" / name
        dest.parent.mkdir(parents=True)
        dest.write_bytes((runtime / name).read_bytes() + b"\x32\x03ota")  # ModelProto.doc_string
        require(load(os.fsencode(home / "ota")), "load model overlay")
    handle = bind("AsstCreate", ptr)()
    require(handle, "create")
    try:
        raw = (fixtures / "clock.bgr").read_bytes()
        request = dict(format="bgr", roi=[400, 52, 480, 136], without_det=True)

        def ocr(data, **opts):
            return frame(handle, data, len(data), json.dumps({**request, **opts}).encode(), callback, None)

        require(not ocr(raw, roi=[1279, 0, 2, 1]) and not ocr(raw[:30]) and not ocr(raw, format="unknown")
                and not battle(handle, raw, len(raw), 0, 0, 0, callback, None) and not events, "invalid input guard")
        clocks = []
        for fmt in ("bgr", "rgb", "png"):
            # The input is grayscale, so RGB/BGR have identical channel order.
            require(ocr((fixtures / "clock.png").read_bytes() if fmt == "png" else raw, format=fmt), fmt)
            (code, data), = events
            events.clear()
            item = json.loads(data)
            require(code == 20003 and item["what"] == "OcrEvalItem" and item["details"]["ok"], "OCR callback")
            clocks.append([w["text"] for w in item["details"]["results"]])
        results = {}
        for row in json.loads((fixtures / "samples.json").read_text()):
            name = row["name"]
            raw = (fixtures / (name + ".bgr")).read_bytes()
            for kind, key in enumerate(("skill", "direction", "bars")):
                if key not in row:
                    continue
                x, y = row[key][0][:2] if kind != 2 else (0, 0)
                require(battle(handle, raw, len(raw), kind, x, y, callback, None), name)
                (code, data), = events
                events.clear()
                require(code == kind, "battle callback")
                results[name] = json.loads(data)["values"]
        counts = {k: [count(i, j) for i in range(3)] for j, k in enumerate(("hits", "failures", "reviews"))}
        report = dict(version=version, clocks=clocks, results=results, **counts)
        Path("result.json").write_text(json.dumps(report, allow_nan=False))
    finally:
        bind("AsstDestroy", None, ptr)(handle)


if __name__ == "__main__":
    replay(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3])
