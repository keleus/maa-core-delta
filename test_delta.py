import json
import os
from pathlib import Path
import random
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import delta
import publish
from publish import Runtime


class PatchTests(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.TemporaryDirectory()
        self.addCleanup(self.work.cleanup)
        self.root = Path(self.work.name)

    def runtime(self, tag, new=False):
        tree = self.root / f"MAA-{tag}-macos-runtime-universal"
        resources = tree / "resource"
        resources.mkdir(parents=True)
        lib = bytearray(random.Random(42).randbytes(64 * 1024))
        if new:
            lib[7:11] = b"edit"
        (tree / "libMaaCore.dylib").write_bytes(lib)
        (tree / "alias.dylib").symlink_to("libMaaCore.dylib")
        (resources / "version.json").write_text(json.dumps({"tag": tag}))
        (resources / "中文资源.json").write_bytes(b"ABC" * 4000)
        (resources / ("new" if new else "old")).write_bytes(b"content")
        (tree / "ignored.txt").write_text("not installed")
        archive = self.root / (tag + ".zip")
        subprocess.run(["/usr/bin/zip", "-q", "-9", "-X", "-y", "-r", archive, tree.name],
                       cwd=self.root, check=True)
        return archive

    def test_round_trip_old_install_to_exact_zip(self):
        old = self.runtime("v1.0.0")
        new = self.runtime("v1.0.1", True)
        patch_file = self.root / "delta.zip"
        delta.build(old, new, patch_file, "v1.0.0", "v1.0.1")
        self.assertLess(patch_file.stat().st_size, new.stat().st_size)
        with ZipFile(patch_file) as patch_zip:
            manifest = json.loads(patch_zip.read("manifest.json"))
            copied = {f[0]: f[-1] for f in manifest["files"]}
            self.assertEqual(copied, {"libMaaCore.dylib": [0], "resource/中文资源.json": []})
        delta.verify(old, patch_file, new.stat().st_size, delta.sha256(new))
        with self.assertRaises(ValueError):
            delta.verify(old, patch_file, new.stat().st_size, "sha256:" + "0" * 64)

    def test_no_untrusted_paths(self):
        for path in ["../outside", "/file", "resource/../../file", "resource/x\\y", "resource/a\nb"]:
            zip_path = self.root / "malformed.zip"
            with ZipFile(zip_path, "w") as archive:
                for name in ("libMaaCore.dylib", "resource/version.json", path):
                    archive.writestr(f"bundle/{name}", b"A")
            with ZipFile(zip_path) as archive, self.assertRaisesRegex(ValueError, "unsafe"):
                delta.members(archive)


class ReleaseTests(unittest.TestCase):
    @staticmethod
    def item(tag):
        return Runtime(tag, 1234, "sha256:" + "ab" * 32)

    def test_trusted_metadata(self):
        runtime = self.item("v1.2.3")
        asset = dict(name=runtime.name, size=runtime.size, digest=runtime.digest,
                     browser_download_url=runtime.url, state="uploaded")
        data = dict(tag_name=runtime.tag, draft=False, prerelease=False, assets=[asset])
        self.assertEqual(Runtime.parse(data), runtime)
        for change in [dict(draft=True), dict(tag_name="../v1.2.3"), dict(prerelease=True), dict(assets=[])]:
            self.assertIsNone(Runtime.parse(data | change))
        for change in [dict(size=0), dict(digest="bad"), dict(browser_download_url="https://example.org/")]:
            with self.assertRaises(ValueError):
                Runtime.parse(data | {"assets": [asset | change]})

    def test_direct_upgrades_and_release_order(self):
        versions = ["v6.9.9", "v6.9.8", "v6.9.7", "v6.10.0-beta.2", "v6.10.0-rc.1",
                    "v6.10.1-beta.1", "v6.10.1-beta.10", "v6.10.1-beta.2"]
        stable = self.item("v6.10.0")
        plans = list(publish.plan(stable, list(map(self.item, versions))))
        self.assertEqual([(t.tag, [v.tag for v in b]) for t, b in plans],
                         [("v6.10.0", ["v6.9.9", "v6.9.8", "v6.10.0-rc.1"]),
                          ("v6.10.1-beta.10", ["v6.10.0", "v6.10.1-beta.2"])])
        self.assertEqual(list(publish.plan(stable, [])), [(stable, [])])

    def test_existing_release_never_downloads_or_overwrites(self):
        target = self.item("v1.2.3")
        existing = dict(tag_name=target.tag, draft=False, prerelease=False, assets=[
            dict(state="uploaded", name=target.name, size=target.size, digest=target.digest),
            dict(state="uploaded", name="manifest.json", size=32)])
        with patch.object(Runtime, "download", side_effect=AssertionError("download")):
            publish.publish(target, [], existing, None, True)
        self.assertFalse(publish.complete(target, existing | {"draft": True}))
        existing["assets"][0]["digest"] = "sha256:" + "0" * 64
        with self.assertRaises(ValueError):
            publish.complete(target, existing)

    def test_resume_draft_by_id_and_publish_only_after_verifying_attachments(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, GITHUB_SHA="1" * 40):
            folder = Path(tmp)
            archive = folder / self.item("v1.2.3").name
            archive.write_bytes(b"verified archive")
            target = Runtime("v1.2.3", archive.stat().st_size, delta.sha256(archive))
            full = dict(name=target.name, size=target.size, digest=target.digest, state="uploaded")
            draft = dict(id=123, tag_name=target.tag, author={"login": "github-actions[bot]"},
                         draft=True, prerelease=False, assets=[full])
            uploads = []

            def upload(draft_id, path):
                self.assertEqual(draft_id, 123)
                uploads.append(path.name)
                asset = dict(name=path.name, size=path.stat().st_size, digest=delta.sha256(path),
                             state="uploaded")
                draft["assets"].append(asset)
                return asset

            def request(endpoint, *args):
                self.assertEqual(endpoint, f"repos/{publish.REPO}/releases/123")
                self.assertEqual(len(draft["assets"]), 2)
                if "PATCH" in args:
                    self.assertIn("draft=false", args)
                    self.assertIn("make_latest=true", args)
                    return draft | {"draft": False}
                return draft

            with patch("publish.api", side_effect=request) as api, patch("publish.upload_file", side_effect=upload):
                publish.publish(target, [], draft, folder, True)
                self.assertEqual(api.call_count, 2)
                self.assertEqual(uploads, ["manifest.json"])
                full["digest"] = "sha256:" + "0" * 64
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    publish.publish(target, [], draft, folder, True)
                self.assertEqual(api.call_count, 2)
                self.assertEqual(uploads, ["manifest.json"])

    def test_untrusted_or_corrupt_draft_never_goes_live(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, GITHUB_SHA="1" * 40):
            folder = Path(tmp)
            archive = folder / self.item("v1.2.3-beta.1").name
            archive.write_bytes(b"runtime")
            target = Runtime("v1.2.3-beta.1", archive.stat().st_size, delta.sha256(archive))
            draft = dict(id=456, tag_name=target.tag, author={"login": "someone"},
                         draft=True, prerelease=True, assets=[])
            with patch("publish.api", return_value=draft) as api, patch("publish.upload_file") as upload:
                with self.assertRaisesRegex(ValueError, "unexpected draft"):
                    publish.publish(target, [], draft, folder, True)
                api.assert_not_called()
                upload.assert_not_called()
                draft["author"]["login"] = "github-actions[bot]"
                upload.return_value = dict(name=target.name, size=target.size, digest="broken",
                                           state="uploaded")
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    publish.publish(target, [], None, folder, True)
                api.assert_called_once()
                self.assertIn("POST", api.call_args.args)
                self.assertIn("prerelease=true", api.call_args.args)
                upload.assert_called_once_with(456, archive)

    def test_corrupt_cached_full_package_is_rejected(self):
        target = self.item("v1.2.3")
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / target.name).write_bytes(b"x" * target.size)
            with self.assertRaises(ValueError):
                target.download(folder)


if __name__ == "__main__":
    unittest.main()
