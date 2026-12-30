"""Offline ONNX fixtures. This suite runs only with the pinned converter dependencies."""
from pathlib import Path
import unittest

import onnx
from onnx import TensorProto, helper

from scripts.test_support import isolated_test
from . import build, models, preflight


def classifier(path, *, bias=0.0, side=64):
    nodes = [
        helper.make_node("GlobalAveragePool", ["input"], ["pooled"]),
        helper.make_node("Flatten", ["pooled"], ["vector"]),
        helper.make_node("Add", ["vector", "bias"], ["output"]),
    ]
    graph = helper.make_graph(
        nodes, "tiny-skill",
        [helper.make_tensor_value_info("input", TensorProto.FLOAT, [1, 3, side, side])],
        [helper.make_tensor_value_info("output", TensorProto.FLOAT, [1, 3])],
        [helper.make_tensor("bias", TensorProto.FLOAT, [3], [bias, 1.0, 2.0])],
    )
    model = helper.make_model(graph, ir_version=9, opset_imports=[helper.make_opsetid("", 17)])
    onnx.save(model, path)


class Preflight(unittest.TestCase):
    def test_weight_refresh_requires_corresponding_official_archive(self):
        with isolated_test() as (root, _):
            paths = models.weights(root)
            for path in paths.values():
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"fixture")
            classifier(paths["skill"])
            hashes = {k: models.digest(p) for k, p in paths.items()}
            build.verify_preflight(root, hashes)
            spec, = (s for s in models.SPECS if s[0] == "skill")
            self.assertEqual(preflight.check_model(paths["skill"], spec), hashes["skill"])
            classifier(paths["skill"], bias=3.0)
            refreshed = preflight.check_model(paths["skill"], spec)
            self.assertNotEqual(refreshed, hashes["skill"])
            with self.assertRaisesRegex(ValueError, "differ"):
                build.verify_preflight(root, hashes)
            build.verify_preflight(root, {**hashes, "skill": refreshed})

    def test_breaking_shape_and_non_finite_output_rejected(self):
        spec, = (s for s in models.SPECS if s[0] == "skill")
        with isolated_test() as (root, _):
            path = root / "skill.onnx"
            classifier(path, side=32)
            with self.assertRaisesRegex(ValueError, "shape changed"):
                preflight.check_model(path, spec)
            classifier(path, bias=float("nan"))
            with self.assertRaisesRegex(ValueError, "non-finite"):
                preflight.check_model(path, spec)

    def test_linux_and_mac_onnx_versions_match(self):
        def pins(name):
            lines = (Path(__file__).parent / name).read_text().splitlines()
            return {line.split()[0] for line in lines if line and not line.startswith("#")}

        linux = pins("requirements-linux.txt")
        self.assertTrue({"onnx", "onnxruntime", "numpy"} <= {s.split("==")[0] for s in linux})
        self.assertLessEqual(linux, pins("requirements.txt"))


if __name__ == "__main__":
    unittest.main()
