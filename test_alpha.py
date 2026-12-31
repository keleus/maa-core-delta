import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile, ZIP_DEFLATED, ZIP_STORED

import alpha
import delta
import test_delta


class AlphaTests(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.TemporaryDirectory()
        self.addCleanup(self.work.cleanup)
        self.root = Path(self.work.name)
        repo = dict(id=alpha.REPOSITORY_ID, full_name=alpha.UPSTREAM)
        self.run = dict(repository=repo, head_repository=repo, id=123, run_number=77, event="push",
                        status="completed", conclusion="success", head_branch="dev-v2",
                        path=".github/workflows/ci.yml", head_sha="a" * 40)
        self.asset = dict(name=alpha.ARTIFACT, id=456, expired=False,
                          archive_download_url=f"https://api.github.com/repos/{alpha.UPSTREAM}/actions/artifacts/456/zip",
                          size_in_bytes=500, digest="sha256:" + "a" * 64,
                          workflow_run=dict(id=123, head_sha="a" * 40, head_branch="dev-v2",
                                            repository_id=repo["id"], head_repository_id=repo["id"]))

    def test_official_build_identity(self):
        for change in (dict(event="pull_request"), dict(path="other"), dict(head_branch="other"),
                       dict(head_repository=None), dict(conclusion="failure"), dict(head_sha="bad")):
            self.assertFalse(alpha.trusted(self.run | change))
        with patch("alpha.api", return_value={"artifacts": [self.asset]}):
            target = alpha.artifact_for(self.run)
            self.assertEqual(target.tag, "alpha-77-456")
            self.assertTrue(target.beta)
            self.assertEqual(target.url, f"https://nightly.link/{alpha.UPSTREAM}/actions/artifacts/456.zip")
            self.asset["expired"] = True
            self.assertIsNone(alpha.artifact_for(self.run))
            self.asset["expired"] = False
            self.asset["workflow_run"]["head_repository_id"] = 12
            with self.assertRaises(ValueError):
                alpha.artifact_for(self.run)

    def artifact(self, number, char, method=ZIP_STORED):
        tag = f"alpha-{number}-{number + 100}"
        version = f"v1.2.3-beta.1-{number}-g{char * 10}"
        runtime = test_delta.PatchTests.runtime(self, version, number == 77)
        outer = self.root / (tag + ".zip")
        with ZipFile(outer, "w", compression=method) as archive:
            archive.write(runtime, f"MAA-{version}-macos-runtime-universal.zip")
        return alpha.Alpha(tag, outer.stat().st_size, delta.sha256(outer), number + 100, number, char * 40)

    def test_rebuild_whole_artifact_and_publish_only_deltas(self):
        old = self.artifact(76, "b")
        target = self.artifact(77, "a")
        with patch("publish.upload_file") as upload:
            alpha.publish_alpha(target, [old], None, self.root, False)
            upload.assert_not_called()
        manifest = json.loads((self.root / "manifest.json").read_text())
        self.assertEqual(manifest["full"], dict(name=target.name, size=target.size, digest=target.digest))
        self.assertEqual(manifest["upstream"], target.url)
        item, = manifest["patches"]
        self.assertEqual(item["from"], "v1.2.3-beta.1-76-gbbbbbbbbbb")
        self.assertEqual(item["name"], f'MaaCore-{item["from"]}-to-{target.tag}-macos-universal.delta.zip')
        self.assertLess(item["size"], target.size * 0.9)
        delta.verify(self.root / (old.tag + ".runtime.zip"), self.root / item["name"], target.size, target.digest)

    def test_reject_compressed_wrapper_and_commit_mismatch(self):
        with self.assertRaises(ValueError):
            self.artifact(77, "a", ZIP_DEFLATED).unpack(self.root)
        base = self.artifact(76, "b")
        wrong = alpha.Alpha(base.tag, base.size, base.digest, base.artifact, base.run, "c" * 40)
        with self.assertRaises(ValueError):
            wrong.unpack(self.root)

    def test_existing_alpha_does_not_download(self):
        with (patch("alpha.api", side_effect=[{"workflow_runs": [self.run]}, {"artifacts": [self.asset]}]),
              patch("alpha.get_release", return_value=dict(draft=False, prerelease=True,
                    assets=[dict(name="manifest.json", state="uploaded")])),
              patch("alpha.publish_alpha") as publish):
            alpha.sync(True)
            publish.assert_not_called()

    def test_download_prefers_actions_api_and_falls_back_to_nightly(self):
        payload = b"verified-actions-zip"
        sample = self.root / "sample.bin"
        sample.write_bytes(payload)
        target = alpha.Alpha("alpha-77-456", len(payload), delta.sha256(sample), 456, 123, "a" * 40)
        expected_gh = ["gh", "api", f"repos/{alpha.UPSTREAM}/actions/artifacts/456/zip"]

        def run_with(gh_handler):
            calls = []

            def fake_run(cmd, **kwargs):
                calls.append(cmd[0])
                if cmd[0] == "gh":
                    self.assertEqual(cmd, expected_gh)
                    return gh_handler(cmd, kwargs["stdout"])
                self.assertEqual(cmd[0], "curl")
                self.assertEqual(cmd[-1], target.url)
                Path(cmd[cmd.index("-o") + 1]).write_bytes(payload)
                return subprocess.CompletedProcess(cmd, 0)

            return calls, fake_run

        folder = self.root / "api-ok"
        folder.mkdir()
        calls, fake_run = run_with(lambda cmd, out: (out.write(payload), subprocess.CompletedProcess(cmd, 0))[1])
        with patch("subprocess.run", side_effect=fake_run):
            path = target.download(folder)
            self.assertEqual(path.read_bytes(), payload)
        self.assertEqual(calls, ["gh"])

        def raise_timeout(cmd, out):
            raise subprocess.TimeoutExpired(cmd, 600)

        for name, handler in [
            ("nonzero", lambda cmd, out: (out.write(b"partial"), subprocess.CompletedProcess(cmd, 1))[1]),
            ("corrupt", lambda cmd, out: (out.write(b"x" * len(payload)), subprocess.CompletedProcess(cmd, 0))[1]),
            ("timeout", raise_timeout),
        ]:
            sub = self.root / name
            sub.mkdir()
            calls, fake_run = run_with(handler)
            with patch("subprocess.run", side_effect=fake_run):
                path = target.download(sub)
                self.assertEqual(path.read_bytes(), payload)
            self.assertEqual(calls, ["gh", "curl"])

        cached = self.root / "corrupt-cache"
        cached.mkdir()
        (cached / target.name).write_bytes(b"x" * len(payload))
        with patch("subprocess.run") as run, self.assertRaises(ValueError):
            target.download(cached)
        run.assert_not_called()
