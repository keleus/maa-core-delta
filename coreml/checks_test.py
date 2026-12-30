"""Run explicitly in the Core ML workflow so mirror tests stay independent."""
import hashlib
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
from . import baseline, build, check, compiler, models, release, reuse, targets
from .targets import Target
from .r3 import package, plan

SHA = "a" * 40
HASH = "sha256:" + "b" * 64
ALPHA = Target(alpha.Alpha("alpha-27-56", 200, HASH, 56, 72, SHA), SHA)
ENV = {"GITHUB_REPOSITORY": publish.REPO, "GITHUB_REF": "refs/heads/main", "GITHUB_EVENT_NAME": "workflow_run",
       "COREML_PUBLISH": "true", "GITHUB_SHA": SHA, "GITHUB_RUN_ID": "45"}


class Planning(unittest.TestCase):
    @patch.object(alpha, "latest", return_value=(ALPHA.runtime, []))
    @patch.object(plan, "present", return_value=False)
    def test_adapter_does_not_need_an_alpha_mirror(self, present, latest):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(plan.plan(), ALPHA.encode())
            present.return_value = True
            self.assertIsNone(plan.plan())
            os.environ["COREML_VERIFY_EXISTING"] = "true"
            self.assertEqual(plan.plan(), ALPHA.encode())

    def test_adapter_rebuild_rejects_changed_or_extra_files(self):
        with tempfile.TemporaryDirectory() as temp:
            original, rebuilt = Path(temp) / "artifact", Path(temp) / "rebuilt"
            for folder in (original, rebuilt):
                folder.mkdir()
                for name in (ALPHA.name, "manifest.json"):
                    (folder / name).write_bytes(b"expected")
            package.verify(original, rebuilt)
            for name in (ALPHA.name, "manifest.json", "extra"):
                (original / name).write_bytes(b"changed")
                with self.assertRaises(ValueError):
                    package.verify(original, rebuilt)
                (original / name).write_bytes(b"expected")

    def test_isolated_names(self):
        self.assertEqual(Target.decode(ALPHA.encode()), ALPHA)
        self.assertTrue(ALPHA.beta)
        self.assertTrue(ALPHA.tag.startswith("coreml-r"))
        self.assertNotEqual(ALPHA.name, ALPHA.runtime.name)
        self.assertIsNone(publish.TAG.fullmatch(ALPHA.tag))
        self.assertEqual(ALPHA.version("v1.0.0-1-gaaaaaaa"), "v1.0.0-1-gaaaaaaa+mygo.coreml.3")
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

    def test_only_manual_verification_can_fall_back_to_an_older_mirror(self):
        older = alpha.Alpha("alpha-26-55", 200, HASH, 55, 71, SHA)
        with patch.object(alpha, "latest", return_value=(ALPHA.runtime, ["expired", "older"])), \
                patch.object(alpha, "artifact_for", side_effect=[None, older]) as artifact, \
                patch.object(targets, "mirrored", side_effect=lambda runtime: runtime == older):
            self.assertIsNone(targets.plan())
            artifact.assert_not_called()
            self.assertEqual(targets.plan(force=True), Target(older, SHA).encode())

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
        utility = utils.parent / "source/Logger/Logger.cpp"
        utility.parent.mkdir(parents=True)
        utility.write_text('#pragma message("MaaUtils MAA_VERSION: " MAA_VERSION)\nlog << MAA_VERSION;')
        build.isolate_version(self.tmp)
        self.assertIn("packagedVersion()", utility.read_text())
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
        for path in paths.values():
            path.parent.mkdir(parents=True, exist_ok=True)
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
                    native_inputs="a"*64, replay_from=ALPHA.tag,
                    builder=build.builder(), full=dict(name=ALPHA.name, size=7, digest=delta.sha256(zip_path)),
                    checks={m: dict(hits=h, failures=f, reviews=[0]*len(h)) for m, (h, f) in check.COUNTS.items()})
        note.write_text(json.dumps(meta))
        self.assertEqual(release.verify_manifest(self.tmp, ALPHA), meta)
        for change in [dict(native_inputs="bad"), dict(replay_from="v1.0.0"),
                       dict(builder={"commit": SHA, "run": 46}), dict(checks={}),
                       dict(target=dict(ALPHA.encode(), commit="f" * 40))]:
            note.write_text(json.dumps({**meta, **change}))
            with self.assertRaises(ValueError):
                release.verify_manifest(self.tmp, ALPHA)
        note.write_text(json.dumps(meta))
        zip_path.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            release.verify_manifest(self.tmp, ALPHA)

    def test_ocr_and_battle_manifest_must_match_each_original(self):
        archive = self.tmp / "source.zip"
        paths = models.weights(Path("."))
        self.assertEqual(set(paths), {"skill", "direction", "bars", "det", "rec"})
        identities = {}
        with ZipFile(archive, "w") as z:
            for name, path in paths.items():
                z.writestr(path.as_posix(), name.encode())
                sha = hashlib.sha256(name.encode()).hexdigest()
                identities[name] = dict(onnx=sha, key=f"macml-{name}-{'a'*24}-{sha}",
                                        files={"coremldata.bin": sha})
        with ZipFile(archive) as z:
            members = {i.filename: i for i in z.infolist()}
            manifest = {"models": identities}
            self.assertEqual(len(release.model_files(manifest, z, members)), 5)
            identities["rec"]["onnx"] = identities["det"]["onnx"]
            with self.assertRaisesRegex(ValueError, "weights"):
                release.model_files(manifest, z, members)
            del identities["det"]
            with self.assertRaisesRegex(ValueError, "model set"):
                release.model_files(manifest, z, members)

    def test_native_field_changes_only_the_version(self):
        old = ALPHA.version("v1.0.0-1-gaaaaaaa")
        new = ALPHA.version("v1.0.0-108-gaaaaaaa")
        binary = b"before" + baseline.field(old) + b"after"
        result = baseline.stamp(binary, old, new)
        self.assertEqual(len(result), len(binary))
        self.assertEqual(result, b"before" + baseline.field(new) + b"after")
        for bad in (b"", binary * 2, result, binary.replace(b"\0", b"x")):
            with self.assertRaisesRegex(ValueError, "version"):
                baseline.stamp(bad, old, new)
        with self.assertRaisesRegex(ValueError, "version"):
            baseline.stamp(binary, old, "x" * 160)

    def test_resource_only_reuse_requires_all_native_inputs(self):
        tree = b"".join(b"040000 tree aaaa\t" + name.encode() + b"\n" for name in baseline.TREES)
        resource = self.tmp / "resource"
        tracked = ["ocr_config.json", "PaddleOCR/rec/keys.txt", "PaddleCharOCR/det/inference.onnx",
                   "ocr_compat/client_cn.png", "onnx/skill_ready_cls.onnx"]
        files = [resource / name for name in tracked] + [self.tmp / "libonnxruntime.dylib"]
        for path in files:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"initial")

        def fingerprint():
            return baseline.fingerprint(self.tmp, self.tmp, build.REBUILT)

        with patch.object(baseline.subprocess, "check_output", return_value=tree) as git:
            original = fingerprint()
            (resource / "version.json").write_bytes(b"new resource version")
            (self.tmp / "libMaaCore.dylib").write_bytes(b"new official core")
            self.assertEqual(original, fingerprint())
            for path in files:
                path.write_bytes(b"different")
                self.assertNotEqual(original, fingerprint(), path)
                path.write_bytes(b"initial")
            git.return_value = tree.replace(b"aaaa", b"bbbb")
            self.assertNotEqual(original, fingerprint())
            git.return_value = b""
            with self.assertRaisesRegex(ValueError, "source trees"):
                fingerprint()

    def test_follow_only_the_original_native_release(self):
        previous = "coreml-r3-alpha-26-55"
        origin = "coreml-r3-alpha-25-54"
        items = [dict(tag_name=previous, draft=False, published_at="2026-09-19")]
        meta = dict(target=dict(release=origin), replay_from=origin)
        with patch.object(publish, "api", return_value=items), patch.object(reuse, "published") as lookup:
            lookup.side_effect = [dict(replay_from=origin), meta]
            self.assertEqual(reuse.find_native(ALPHA), meta)
            lookup.side_effect = [dict(replay_from=origin), dict(meta, replay_from=previous)]
            with self.assertRaisesRegex(ValueError, "recursive"):
                reuse.find_native(ALPHA)
            items.clear()
            self.assertIsNone(reuse.find_native(ALPHA))

    def test_replay_metadata_must_match_both_release_assets(self):
        full = dict(name=ALPHA.name, size=123, digest=HASH)
        meta = dict(kind="macos-arm64-coreml", format=1, target=ALPHA.encode(),
                    builder=dict(commit=SHA), full=full, official_version="v1.0.0", core=ALPHA.version("v1.0.0"))
        note = json.dumps(meta).encode()
        manifest = dict(name="manifest.json", size=len(note), id=3, state="uploaded",
                        digest="sha256:" + hashlib.sha256(note).hexdigest())
        archive = dict(full, state="uploaded")
        item = dict(author=dict(login="github-actions[bot]"), prerelease=True,
                    target_commitish=SHA, assets=[archive, manifest])
        with patch.object(targets, "public_release", return_value=item), \
                patch.object(reuse.subprocess, "check_output", return_value=note):
            self.assertEqual(reuse.published(ALPHA.tag), meta)
            archive["size"] += 1
            with self.assertRaisesRegex(ValueError, "metadata"):
                reuse.published(ALPHA.tag)
            manifest["digest"] = HASH
            with self.assertRaisesRegex(ValueError, "manifest digest"):
                reuse.published(ALPHA.tag)

    def test_untrusted_replay_publisher(self):
        with patch.object(targets, "public_release", return_value=dict(prerelease=True, author=dict(login="user"))):
            with self.assertRaisesRegex(ValueError, "untrusted"):
                reuse.published(ALPHA.tag)
        with self.assertRaisesRegex(ValueError, "tag"):
            reuse.published("coreml-r1-alpha-1-2")

    def test_ubuntu_stops_before_downloading_on_source_change(self):
        native = dict(dependencies=build.PINS, native_inputs="a"*64)
        with patch.object(reuse, "find_native", return_value=native), \
                patch.object(build, "official", return_value=(None, "v1.0.0")), \
                patch.object(build, "extract"), patch.object(build, "verify_preflight"), \
                patch.object(baseline, "fingerprint", return_value="b"*64), patch.object(reuse, "download") as get:
            self.assertFalse(reuse.try_reuse(ALPHA, self.tmp, self.tmp/"work", self.tmp/"dist", {}))
            get.assert_not_called()

    def test_closed_backend_cannot_pass_native(self):
        fake = dict(version="v", hits=[0]*5, failures=[0]*5)
        with self.assertRaisesRegex(ValueError, "backend"):
            check.compare(fake, fake, "v", "native")


if __name__ == "__main__":
    unittest.main()
