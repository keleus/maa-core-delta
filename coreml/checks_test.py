"""Run explicitly in the Core ML workflow so mirror tests stay independent."""
import json
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import alpha
import delta
import publish
from . import build, check, compiler, models, release, targets
from .targets import Target

SHA = "a" * 40
HASH = "sha256:" + "b" * 64
ALPHA = Target(alpha.Alpha("alpha-27-56", 200, HASH, 56, 72, SHA), SHA)
ENV = {"GITHUB_REPOSITORY": publish.REPO, "GITHUB_REF": "refs/heads/main", "GITHUB_EVENT_NAME": "workflow_run",
       "COREML_PUBLISH": "true", "GITHUB_SHA": SHA, "GITHUB_RUN_ID": "45"}


class Planning(unittest.TestCase):
    def test_isolated_names(self):
        self.assertEqual(Target.decode(ALPHA.encode()), ALPHA)
        self.assertTrue(ALPHA.beta)
        self.assertTrue(ALPHA.tag.startswith("coreml-r"))
        self.assertNotEqual(ALPHA.name, ALPHA.runtime.name)
        self.assertIsNone(publish.TAG.fullmatch(ALPHA.tag))
        self.assertEqual(ALPHA.version("v1.0.0-1-gaaaaaaa"), "v1.0.0-1-gaaaaaaa+mygo.coreml.1")
        with self.assertRaises(ValueError):
            ALPHA.version("v1.0.0-1-g1234567")

    def test_no_other_channel_can_enter_release_workflow(self):
        for tag in ("v6.23.5", "v6.24.0-beta.1", "v6.24.0-rc.1"):
            with self.assertRaises(ValueError):
                Target(publish.Runtime(tag, 100, HASH), SHA)
            historical = dict(upstream=dict(tag=tag, size=100, digest=HASH), commit=SHA,
                              release=f"coreml-r1-{tag}")
            with self.assertRaises(ValueError):
                Target.decode(historical)
        with patch.dict(os.environ, {**ENV, "GITHUB_EVENT_NAME": "schedule"}, clear=True), \
                patch("sys.argv", ["publish.py", "--publish"]), patch.object(publish, "api") as api, \
                self.assertRaisesRegex(ValueError, "manual"):
            publish.main()
        api.assert_not_called()

    def test_untrusted_identity(self):
        for data in [dict(ALPHA.encode(), release="v6.23.5"), dict(ALPHA.encode(), commit="main"),
                     dict(ALPHA.encode(), upstream=dict(ALPHA.encode()["upstream"], artifact=42)),
                     dict(ALPHA.encode(), upstream={"tag": "v1.0.0/x", "size": 100, "digest": HASH})]:
            with self.assertRaises(ValueError):
                Target.decode(data)

    @patch.object(alpha, "latest", return_value=(ALPHA.runtime, []))
    @patch.object(targets, "mirrored", return_value=False)
    @patch.object(targets, "present", return_value=True)
    def test_wait_for_mirror_and_skip_published(self, present, mirrored, latest):
        with patch.object(publish, "api", side_effect=AssertionError("unexpected release lookup")):
            self.assertIsNone(targets.plan())
            self.assertIsNone(targets.plan(force=True))
            present.assert_not_called()
            mirrored.return_value = True
            self.assertIsNone(targets.plan())
            present.assert_called_once_with(ALPHA)
            self.assertEqual(targets.plan(force=True), ALPHA.encode())
            present.return_value = False
            self.assertEqual(targets.plan(), ALPHA.encode())

    def test_alpha_mirror_digest(self):
        r = ALPHA.runtime
        note = {"name": "manifest.json", "size": 185, "state": "uploaded", "id": 4}
        meta = dict(tag=r.tag, upstream=r.url, full=dict(name=r.name, size=r.size, digest=r.digest))
        with patch.object(targets, "public_release", return_value=dict(prerelease=True, assets=[note])), \
                patch.object(publish, "api", return_value=meta):
            self.assertTrue(targets.mirrored(r))
            meta["full"]["size"] += 1
            with self.assertRaises(ValueError):
                targets.mirrored(r)

    def test_existing_release_must_match_commit_and_attachment(self):
        full = {"name": ALPHA.name, "size": 123, "digest": HASH}
        note = {"name": "manifest.json", "size": 512, "state": "uploaded", "id": 6, "digest": HASH}
        data = dict(prerelease=True, assets=[note, dict(full, state="uploaded")])
        manifest = dict(target=ALPHA.encode(), full=full)
        with patch.object(targets, "public_release", return_value=data), patch.object(publish, "api", return_value=manifest):
            self.assertTrue(targets.present(ALPHA))
            manifest["target"]["commit"] = "f" * 40
            with self.assertRaises(ValueError):
                targets.present(ALPHA)

    def test_only_authorized_main(self):
        self.assertTrue(release.authorized(ENV))
        for key, wrong in dict(GITHUB_REPOSITORY="other/repo", GITHUB_REF="refs/heads/ci/coreml-arm64",
                               GITHUB_EVENT_NAME="pull_request", COREML_PUBLISH="false").items():
            with patch.dict(os.environ, {**ENV, key: wrong}, clear=True), self.assertRaises(ValueError):
                release.release(ALPHA, Path("nonexistent"), True)

    def test_changed_dependency_stops_before_patching(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "tools").mkdir()
            (root / "tools/maadeps-download.py").write_text('REPO = "MaaAssistantArknights/MaaDeps"\nVERSION = "new"')
            with patch.object(build, "output", side_effect=[SHA, f"160000 commit {build.UTILS}\tsrc/MaaUtils", ""]), \
                    self.assertRaisesRegex(ValueError, "dependencies"):
                build.validate_source(root, ALPHA)


class Integrity(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.tmp = Path(workspace.name)

    def test_object_cache_tracks_tools_and_ignores_ambient_configuration(self):
        with patch.object(compiler.subprocess, "check_output", side_effect=["clang", "a", "clang", "b", "clang", "a"]):
            first = compiler.cache_prefix(build.PINS)
            self.assertNotEqual(first, compiler.cache_prefix(build.PINS))
            self.assertNotEqual(first, compiler.cache_prefix({"MaaUtils": "changed"}))
        objects = self.tmp / "objects"
        with patch.dict(os.environ, CCACHE_REMOTE_STORAGE="http://example.invalid", CCACHE_SLOPPINESS="time_macros",
                        CCACHE_CONFIGPATH="bad"):
            env = compiler.environment(self.tmp, objects, "/src", first)
        self.assertNotIn("CCACHE_REMOTE_STORAGE", env)
        self.assertNotIn("CCACHE_SLOPPINESS", env)
        self.assertEqual(env["CCACHE_COMPILERCHECK"], "content")
        self.assertEqual(Path(env["CCACHE_CONFIGPATH"]).read_text(), "")
        self.assertEqual(env["CCACHE_NAMESPACE"], first)
        self.assertNotEqual(Path(env["CCACHE_CONFIGPATH"]).parent, objects)

    def test_unverified_launcher_cannot_run(self):
        archive = self.tmp / (compiler.ARCHIVE + ".tar.gz")
        archive.write_bytes(b"corrupt")
        with self.assertRaisesRegex(ValueError, "dependency"):
            compiler.launcher(self.tmp, self.tmp)
        self.assertFalse((self.tmp / "ccache").exists())

    def test_prune_thinlto_across_toolchains(self):
        root = self.tmp / "thinlto"
        for i in (1, 2):
            folder = root / f"mac-objects-v1-{i}"
            folder.mkdir(parents=True)
            item = folder / "llvmcache-object"
            item.write_bytes(b"1234")
            os.utime(item, (i, i))
        (root / "mac-objects-v1-link").symlink_to(self.tmp)
        keep = self.tmp / "llvmcache-test"
        keep.write_bytes(b"outside")
        compiler.prune_lto(root, 4)
        self.assertEqual(list(root.glob("mac-objects-v1-?/llvmcache-*")), [item])
        self.assertTrue(keep.exists())

    def test_version_and_time_are_isolated(self):
        utils = self.tmp / "src/MaaUtils/cmake"
        core = self.tmp / "src/MaaCore"
        utils.mkdir(parents=True)
        (core / "Utils").mkdir(parents=True)
        config = utils / "version.cmake"
        config.write_text('add_compile_definitions(MAA_VERSION="${MAA_HASH_VERSION}")')
        build.isolate_version(self.tmp)
        self.assertNotIn("MAA_VERSION", config.read_text())
        cmake = (core / "CMakeLists.txt").read_text()
        self.assertIn("MacVersion.cpp", cmake)
        self.assertIn("Logger.cpp", cmake)
        logger = core / "Utils/Logger.hpp"
        original = 'trace("Built at", __DATE__, __TIME__);\n' * 3
        logger.write_text(original)
        with patch.object(build.subprocess, "run"):
            build.patch_core(self.tmp, dry_run=True)
            self.assertEqual(logger.read_text(), original)
            build.patch_core(self.tmp)
        self.assertNotIn("__TIME__", logger.read_text())
        with self.assertRaisesRegex(ValueError, "timestamp"):
            build.patch_core(self.tmp, dry_run=True)

    def test_corrupt_cache_cannot_generate_header(self):
        source = self.tmp / "runtime"
        paths = models.weights(source)
        paths["skill"].parent.mkdir(parents=True)
        for path in paths.values():
            path.write_bytes(b"onnx")
        with patch.object(models.platform, "system", return_value="Darwin"), \
                patch.object(models.platform, "machine", return_value="arm64"), \
                patch.object(models.subprocess, "check_output", return_value="sdk"), \
                patch.object(models, "compile_one") as compile_one:
            keys = models.cache_ids(source)
            paths["bars"].write_bytes(b"new")
            changed = models.cache_ids(source)
            self.assertEqual([k for k in keys if keys[k] != changed[k]], ["bars"])
            cache = self.tmp / "cache"
            compiled = cache / "skill/skill.mlmodelc"
            compiled.mkdir(parents=True)
            (compiled / "model").write_bytes(b"corrupt")
            (compiled.parent / "identity.json").write_text(json.dumps({"key": keys["skill"], "files": {}}))
            with self.assertRaisesRegex(ValueError, "corrupted"):
                models.prepare(source, cache, self.tmp / "header.h")
            compile_one.assert_not_called()
            self.assertFalse((self.tmp / "header.h").exists())

    def test_unsafe_or_mixed_zip(self):
        for unsafe in ("other/resource/data", "root/resource/../bad", "root/resource/hidden\\file"):
            path = self.tmp / "in.zip"
            with ZipFile(path, "w") as z:
                z.writestr("root/resource/version.json", "{}")
                z.writestr("root/libMaaCore.dylib", "stub")
                z.writestr(unsafe, "invalid")
            with tempfile.TemporaryDirectory() as d, self.assertRaises(ValueError):
                build.extract(path, Path(d) / "stage")

    def test_slices(self):
        header = struct.pack(">12I", 0xcafebabe, 2, 7, 0, 48, 1, 0, release.ARM64, 0, 49, 2, 0)
        self.assertEqual(release.arm64_slice(header + b"123"), b"23")
        with self.assertRaises(ValueError):
            release.arm64_slice(header + b"12")

    @patch.dict(os.environ, ENV, clear=True)
    def test_manifest_binds_artifact_and_replay(self):
        zip_path = self.tmp / ALPHA.name
        zip_path.write_bytes(b"payload")
        note = self.tmp / "manifest.json"
        meta = dict(format=1, kind="macos-arm64-coreml", dependencies=build.PINS,
                    target=ALPHA.encode(), core=ALPHA.version("v1.0.0-1-gaaaaaaa"), official_version="v1.0.0-1-gaaaaaaa",
                    builder=build.builder(), full=dict(name=ALPHA.name, size=7, digest=delta.sha256(zip_path)),
                    checks={m: dict(hits=h, failures=f, reviews=[0]*3) for m, (h, f) in check.COUNTS.items()})
        note.write_text(json.dumps(meta))
        self.assertEqual(release.verify_manifest(self.tmp, ALPHA), meta)
        for change in [dict(builder={"commit": SHA, "run": 46}), dict(checks={}),
                       dict(target=dict(ALPHA.encode(), commit="f" * 40))]:
            note.write_text(json.dumps({**meta, **change}))
            with self.assertRaises(ValueError):
                release.verify_manifest(self.tmp, ALPHA)
        note.write_text(json.dumps(meta))
        zip_path.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            release.verify_manifest(self.tmp, ALPHA)

    def test_closed_backend_cannot_pass_native(self):
        fake = dict(version="v", hits=[0]*3, failures=[0]*3)
        with self.assertRaisesRegex(ValueError, "backend"):
            check.compare(fake, fake, "v", "native")


if __name__ == "__main__":
    unittest.main()
