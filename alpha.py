"""Publish direct Alpha deltas that reconstruct the authenticated Actions ZIP."""
import argparse
from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
from zipfile import ZipFile, ZIP_STORED

import delta
from publish import Runtime, UPSTREAM, REPO, api, add_patch, finish, get_release

REPOSITORY_ID = 384520418
ARTIFACT = "MAA-macos-runtime-universal"
BRANCH = "dev-v2"
WORKFLOW = ".github/workflows/ci.yml"
RUNTIME = re.compile(r"MAA-(v\d+\.\d+\.\d+(?:-(?:beta|rc)\.\d+)?(?:-\d+-g([0-9a-f]{7,40}))?)-macos-runtime-universal\.zip", re.ASCII)


@dataclass(frozen=True)
class Alpha(Runtime):
    artifact: int
    run: int
    commit: str

    @property
    def name(self):
        return self.tag + ".zip"

    @property
    def url(self):
        return f"https://nightly.link/{UPSTREAM}/actions/artifacts/{self.artifact}.zip"

    def download(self, folder):
        path = folder / self.name
        if not path.exists():
            # Prefer the authenticated Actions endpoint over nightly.link.
            # Both routes are verified against GitHub's artifact size and SHA-256.
            print(f"Downloading {self.name} via Actions API", flush=True)
            try:
                with path.open("xb") as output:
                    result = subprocess.run(
                        ["gh", "api", f"repos/{UPSTREAM}/actions/artifacts/{self.artifact}/zip"],
                        stdout=output, timeout=600)
            except (OSError, subprocess.SubprocessError):
                path.unlink(missing_ok=True)
            else:
                if result.returncode == 0 and path.stat().st_size == self.size and delta.sha256(path) == self.digest:
                    return path
                path.unlink(missing_ok=True)
        return super().download(folder)

    def unpack(self, folder):
        outer = self.download(folder)
        with ZipFile(outer) as archive:
            item, = archive.infolist()
            match = RUNTIME.fullmatch(item.orig_filename)
            if (not match or (match[2] and not self.commit.startswith(match[2]))
                    or item.compress_type != ZIP_STORED
                    or stat.S_IFMT(item.external_attr >> 16) not in (0, stat.S_IFREG)
                    or not 0 < item.file_size == item.compress_size < self.size):
                raise ValueError("expected one stored macOS runtime matching the official commit")
            offset = delta.data_start(archive.fp, item)
            inner = folder / (self.tag + ".runtime.zip")
            with archive.open(item) as src, inner.open("wb") as dst:
                shutil.copyfileobj(src, dst)
            return outer, inner, offset, match[1]


def trusted(run):
    return (run["event"] == "push" and run["path"] == WORKFLOW and run["head_branch"] == BRANCH
            and run["status"] == "completed" and run["conclusion"] == "success"
            and run["run_number"] > 0 and run["id"] > 0
            and re.fullmatch("[0-9a-f]{40}", run["head_sha"])
            and all(r and r["id"] == REPOSITORY_ID and r["full_name"] == UPSTREAM
                    for r in (run["repository"], run["head_repository"])))


def artifact_for(run):
    if not trusted(run):
        raise ValueError("unexpected upstream workflow")
    data = api(f"repos/{UPSTREAM}/actions/runs/{run['id']}/artifacts?per_page=100")
    matches = [a for a in data["artifacts"] if a["name"] == ARTIFACT and not a["expired"]]
    if not matches:
        return None
    a, = matches
    source = a["workflow_run"]
    expected = f"https://api.github.com/repos/{UPSTREAM}/actions/artifacts/{a['id']}/zip"
    if (source["id"] != run["id"] or source["head_sha"] != run["head_sha"]
            or source["head_branch"] != BRANCH or source["repository_id"] != REPOSITORY_ID
            or source["head_repository_id"] != REPOSITORY_ID or a["archive_download_url"] != expected
            or a["id"] <= 0 or not 0 < a["size_in_bytes"] < 1 << 30
            or not re.fullmatch("sha256:[0-9a-f]{64}", a.get("digest") or "")):
        raise ValueError("untrusted Actions artifact")
    return Alpha(f"alpha-{run['run_number']}-{a['id']}", a["size_in_bytes"], a["digest"],
                 a["id"], run["id"], run["head_sha"])


def publish_alpha(target, bases, existing, folder, upload):
    full, inner, offset, version = target.unpack(folder)
    manifest = {"format": 1, "tag": target.tag, "upstream": target.url,
                "full": {"name": target.name, "size": target.size, "digest": target.digest},
                "patches": []}
    files = []
    notes = [
        f"MaaMyGO 内测版增量补丁 · `{version}`。仅供客户端自动还原，不能直接解压覆盖。",
        f"[官方构建](https://github.com/{UPSTREAM}/actions/runs/{target.run}) · "
        f"[源码](https://github.com/{UPSTREAM}/tree/{target.commit}) · "
        f"[许可](https://github.com/{UPSTREAM}/blob/{target.commit}/LICENSE) · "
        f"[用户协议](https://github.com/{UPSTREAM}/blob/{target.commit}/terms-of-service.md)",
        f"官方 Actions 附件 SHA-256 `{target.digest[7:]}`",
    ]
    seen = {version}
    for base in bases:
        _, source, _, tag = base.unpack(folder)
        if tag not in seen:
            add_patch(target, tag, base.digest, source, full, manifest, files, notes,
                      inner=inner, prefix=offset)
            seen.add(tag)
    if not files:
        notes.append("没有可节省至少 10% 的直达补丁，请使用官方完整包。")
    finish(target, existing, manifest, files, notes, folder, upload)


def latest():
    """Use the same trusted run for the universal delta and Apple Silicon builds."""
    endpoint = f"repos/{UPSTREAM}/actions/workflows/ci.yml/runs?branch={BRANCH}&event=push&status=success&per_page=5"
    runs = sorted(filter(trusted, api(endpoint)["workflow_runs"]), key=lambda r: r["run_number"], reverse=True)
    if not runs or not (target := artifact_for(runs[0])):
        raise ValueError("no macOS artifact on the latest official build")
    return target, [run for run in runs[1:] if run["run_number"] < runs[0]["run_number"]]


def sync(upload):
    target, previous = latest()
    existing = get_release(target.tag)
    if existing and not existing["draft"]:
        if not existing["prerelease"] or not any(a["name"] == "manifest.json" and a["state"] == "uploaded"
                                                 for a in existing["assets"]):
            raise ValueError("unexpected published Alpha release")
        print(f"{target.tag} already published. No archive downloads.")
        return
    bases = []
    for run in previous:
        if base := artifact_for(run):
            bases.append(base)
            if len(bases) == 2:
                break
    if not bases:
        raise ValueError("no previous official Alpha runtime")
    with tempfile.TemporaryDirectory() as tmp:
        publish_alpha(target, bases, existing, Path(tmp), upload)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--publish", action="store_true")
    args = parser.parse_args()
    if args.publish and (os.getenv("GITHUB_REPOSITORY") != REPO or os.getenv("GITHUB_REF") != "refs/heads/main"
                         or os.getenv("GITHUB_EVENT_NAME") not in {"schedule", "workflow_dispatch"}):
        raise ValueError("only the main branch release workflow may publish")
    sync(args.publish)
