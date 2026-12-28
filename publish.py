"""Mirror official macOS runtimes and publish verified, direct upgrade patches."""
import argparse
from dataclasses import dataclass
from http.client import HTTPSConnection
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

import delta

UPSTREAM = "MaaAssistantArknights/MaaAssistantArknights"
REPO = "keleus/maa-core-delta"
TAG = re.compile(r"v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-(beta|rc)\.(0|[1-9]\d*))?", re.ASCII)


def version(tag):
    match = TAG.fullmatch(tag)
    if not match:
        raise ValueError("invalid release tag")
    major, minor, patch, stage, number = match.groups()
    return int(major), int(minor), int(patch), {"beta": 0, "rc": 1, None: 2}[stage], int(number or 0)


@dataclass(frozen=True)
class Runtime:
    tag: str
    size: int
    digest: str

    @property
    def name(self):
        return f"MAA-{self.tag}-macos-runtime-universal.zip"

    @property
    def url(self):
        return f"https://github.com/{UPSTREAM}/releases/download/{self.tag}/{self.name}"

    @property
    def beta(self):
        return "-" in self.tag

    @classmethod
    def parse(cls, release):
        tag = release["tag_name"]
        if release["draft"] or not TAG.fullmatch(tag) or release["prerelease"] != ("-" in tag):
            return None
        assets = [a for a in release["assets"] if a["name"] == f"MAA-{tag}-macos-runtime-universal.zip"]
        if not assets:
            return None
        asset, = assets
        item = cls(tag, asset["size"], asset.get("digest"))
        if (asset["state"] != "uploaded" or asset["browser_download_url"] != item.url
                or not 0 < item.size < 1 << 30 or not re.fullmatch(r"sha256:[0-9a-f]{64}", item.digest or "")):
            raise ValueError(f"invalid official runtime metadata for {tag}")
        return item

    def download(self, folder):
        path = folder / self.name
        if not path.exists():
            print(f"Downloading {self.name}", flush=True)
            subprocess.run(["curl", "-q", "-fsSL", "--proto", "=https", "--retry", "3",
                            "--connect-timeout", "15", "--max-time", "600",
                            "--max-filesize", str(self.size), "-o", path, self.url], check=True)
        if path.stat().st_size != self.size or delta.sha256(path) != self.digest:
            raise ValueError(f"official size or SHA-256 mismatch for {self.tag}")
        return path


def plan(stable, history):
    """Never promote a prerelease to stable. Select direct upgrades, not a patch chain."""
    if stable is None or stable.beta:
        raise ValueError("official latest stable runtime is not ready")
    releases = sorted(set(history) | {stable}, key=lambda r: version(r.tag), reverse=True)
    previous = [r for r in releases if not r.beta and version(r.tag) < version(stable.tag)]
    betas = [r for r in releases if r.beta]
    bases = previous[:2]
    # Allow the last preview of a release to graduate to its final build.
    bases += [b for b in betas if version(b.tag)[:3] == version(stable.tag)[:3]][:1]
    yield stable, bases
    if betas and version(betas[0].tag) > version(stable.tag):
        latest = betas[0]
        same = [b for b in betas[1:] if version(b.tag)[:3] == version(latest.tag)[:3]]
        yield latest, [stable] + same[:1]


def api(endpoint, *args):
    return json.loads(subprocess.check_output(["gh", "api", endpoint, *args]))


def upload_file(draft_id, path):
    # Use the draft ID, including before the tag or release is visible in lists.
    conn = HTTPSConnection("uploads.github.com", timeout=300)
    try:
        with path.open("rb") as data:
            conn.request("POST", f"/repos/{REPO}/releases/{draft_id}/assets?name={path.name}",
                         body=data, headers={
                             "Authorization": "Bearer " + os.environ["GH_TOKEN"],
                             "Content-Length": str(path.stat().st_size),
                             "Content-Type": "application/zip" if path.suffix == ".zip" else "application/json",
                             "User-Agent": "maa-core-delta",
                         })
        response = conn.getresponse()
        if response.status != 201:
            raise RuntimeError(f"upload failed for {path.name}: HTTP {response.status}")
        return json.load(response)
    finally:
        conn.close()


def get_release(tag):
    # The list endpoint also sees unpublished drafts owned by this workflow.
    page = 1
    while True:
        releases = api(f"repos/{REPO}/releases?per_page=100&page={page}")
        matches = [r for r in releases if r["tag_name"] == tag]
        if len(matches) > 1:
            raise ValueError(f"duplicate releases for {tag}")
        if matches:
            return matches[0]
        # Alpha always checks the most recent run. Stable and beta may have
        # been pushed off the first page by frequent Alpha releases.
        if len(releases) < 100 or tag.startswith("alpha-"):
            return None
        page += 1


def verify_assets(release, expected):
    assets = {a["name"]: (a["size"], a.get("digest")) for a in release["assets"]
              if a["state"] == "uploaded"}
    if any(assets.get(name) != identity for name, identity in expected.items()):
        raise ValueError("GitHub attachment sizes or SHA-256 hashes do not match")


def complete(target, release):
    if release is None or release["draft"]:
        return False
    if release["tag_name"] != target.tag or release["prerelease"] != target.beta:
        raise ValueError("unexpected published release")
    verify_assets(release, {target.name: (target.size, target.digest)})
    if not any(a["name"] == "manifest.json" and a["state"] == "uploaded" for a in release["assets"]):
        raise ValueError("incomplete published release, review before republishing")
    return True


def publish(target, bases, existing, folder, upload):
    if complete(target, existing):
        print(f"{target.tag} is already published. No archive downloads.")
        return
    full = target.download(folder)
    files = [full]
    manifest = {"format": 1, "tag": target.tag, "upstream": target.url,
                "full": {"name": target.name, "size": target.size, "digest": target.digest},
                "patches": []}
    notes = [
        f"非官方 macOS 通用运行库镜像，供 [MaaMyGO](https://github.com/keleus/maa-mygo) 使用。"
        f"完整 ZIP 与 [MAA 官方发布](https://github.com/{UPSTREAM}/releases/tag/{target.tag}) 逐字节一致。",
        f"首次安装请下载 `{target.name}`。增量包由 MaaMyGO 自动应用，不能直接解压覆盖。",
        f"完整包 SHA-256 `{target.digest[7:]}`",
        f"[对应版本源码](https://github.com/{UPSTREAM}/tree/{target.tag}) · "
        f"[上游许可](https://github.com/{UPSTREAM}/blob/{target.tag}/LICENSE) · "
        f"[用户协议](https://github.com/{UPSTREAM}/blob/{target.tag}/terms-of-service.md)",
    ]
    for base in bases:
        add_patch(target, base.tag, base.digest, base.download(folder), full, manifest, files, notes)
    finish(target, existing, manifest, files, notes, folder, upload)


def add_patch(target, source_tag, source_digest, source, full, manifest, files, notes, **payload):
    patch = full.parent / f"MaaCore-{source_tag}-to-{target.tag}-macos-universal.delta.zip"
    delta.build(source, full, patch, source_tag, target.tag, **payload)
    size = patch.stat().st_size
    if size >= target.size * 0.9:
        print(f"{source_tag} → {target.tag} saves less than 10%, skipping patch")
        return
    delta.verify(source, patch, target.size, target.digest)
    manifest["patches"].append({"from": source_tag, "source_digest": source_digest,
                                "name": patch.name, "size": size, "digest": delta.sha256(patch)})
    files.append(patch)
    stat = f"{source_tag} → {target.tag} · {size / 1e6:.2f} MB · 节省 {1 - size / target.size:.1%}"
    print(f"Verified {stat}", flush=True)
    notes.append(stat)


def finish(target, existing, manifest, files, notes, folder, upload):
    output = folder / "manifest.json"
    output.write_text(json.dumps(manifest, indent=2) + "\n")
    files.append(output)
    if not upload:
        return
    base_url = f"repos/{REPO}/releases"
    draft = existing
    if draft is None:
        draft = api(base_url, "-X", "POST", "-f", f"tag_name={target.tag}", "-F", "draft=true",
                    "-f", "target_commitish=" + os.environ["GITHUB_SHA"],
                    "-F", "prerelease=" + str(target.beta).lower(),
                    "-f", f"name=MaaCore {target.tag} · macOS", "-f", "body=" + "\n\n".join(notes))
    if (not draft["draft"] or draft["tag_name"] != target.tag or draft["prerelease"] != target.beta
            or draft["author"]["login"] != "github-actions[bot]"):
        raise ValueError("unexpected draft, refusing to upload")
    expected = {f.name: (f.stat().st_size, delta.sha256(f)) for f in files}
    present = {a["name"] for a in draft["assets"]}
    if not present <= expected.keys():
        raise ValueError("unexpected attachments in draft")
    verify_assets(draft, {name: expected[name] for name in present})
    for path in files:
        if path.name not in present:
            print(f"Uploading {path.name}", flush=True)
            asset = upload_file(draft["id"], path)
            verify_assets({"assets": [asset]}, {path.name: expected[path.name]})
    endpoint = f"{base_url}/{draft['id']}"
    check = api(endpoint)
    if not check["draft"] or check["tag_name"] != target.tag or len(check["assets"]) != len(files):
        raise ValueError("unexpected draft state")
    verify_assets(check, expected)
    published = api(endpoint, "-X", "PATCH", "-F", "draft=false",
                    "-f", "make_latest=" + str(not target.beta).lower(),
                    "-f", "target_commitish=" + os.environ["GITHUB_SHA"])
    if (published["draft"] or published["tag_name"] != target.tag
            or published["prerelease"] != target.beta):
        raise ValueError("release is still a draft")
    verify_assets(published, expected)
    print(f"Published https://github.com/{REPO}/releases/tag/{target.tag}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--publish", action="store_true", help="upload from this repository's main workflow")
    args = parser.parse_args()
    if args.publish and (os.getenv("GITHUB_REPOSITORY") != REPO or os.getenv("GITHUB_REF") != "refs/heads/main"
                         or os.getenv("GITHUB_EVENT_NAME") not in {"schedule", "workflow_dispatch"}):
        raise ValueError("only the main branch release workflow may publish")
    stable = Runtime.parse(api(f"repos/{UPSTREAM}/releases/latest"))
    recent = api(f"repos/{UPSTREAM}/releases?per_page=30")
    history = [runtime for r in recent if (runtime := Runtime.parse(r))]
    with tempfile.TemporaryDirectory() as tmp:
        for target, bases in plan(stable, history):
            publish(target, bases, get_release(target.tag), Path(tmp), args.publish)


if __name__ == "__main__":
    main()
