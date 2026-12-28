"""Mirror official macOS runtimes and publish verified, direct upgrade patches."""
import argparse
from dataclasses import dataclass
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


def api(endpoint):
    return json.loads(subprocess.check_output(["gh", "api", endpoint]))


def get_release(tag):
    # The list endpoint also sees unpublished drafts owned by this workflow.
    releases = api(f"repos/{REPO}/releases?per_page=100")
    matches = [r for r in releases if r["tag_name"] == tag]
    if len(matches) > 1:
        raise ValueError(f"duplicate releases for {tag}")
    return matches[0] if matches else None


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
        f"非官方 macOS 通用运行库镜像，供 [MaaMac](https://github.com/keleus/maa-mac) 使用。"
        f"完整 ZIP 与 [MAA 官方发布](https://github.com/{UPSTREAM}/releases/tag/{target.tag}) 逐字节一致。",
        f"首次安装请下载 `{target.name}`。增量包由 MaaMac 自动应用，不能直接解压覆盖。",
        f"完整包 SHA-256 `{target.digest[7:]}`",
        f"[对应版本源码](https://github.com/{UPSTREAM}/tree/{target.tag}) · "
        f"[上游许可](https://github.com/{UPSTREAM}/blob/{target.tag}/LICENSE) · "
        f"[用户协议](https://github.com/{UPSTREAM}/blob/{target.tag}/terms-of-service.md)",
    ]
    for base in bases:
        source = base.download(folder)
        patch = folder / f"MaaCore-{base.tag}-to-{target.tag}-macos-universal.delta.zip"
        delta.build(source, full, patch, base.tag, target.tag)
        size = patch.stat().st_size
        if size >= target.size * 0.9:
            print(f"{base.tag} → {target.tag} saves less than 10%, keeping full ZIP only")
            continue
        delta.verify(source, patch, target.size, target.digest)
        manifest["patches"].append({"from": base.tag, "source_digest": base.digest,
                                    "name": patch.name, "size": size, "digest": delta.sha256(patch)})
        files.append(patch)
        stat = f"{base.tag} → {target.tag} · {size / 1e6:.2f} MB · 节省 {1 - size / target.size:.1%}"
        print(f"Verified {stat}", flush=True)
        notes.append(stat)
    output = folder / "manifest.json"
    output.write_text(json.dumps(manifest, indent=2) + "\n")
    files.append(output)
    if not upload:
        return
    gh = ["gh", "release"]
    repo = ["--repo", REPO]
    if existing is None:
        subprocess.run(gh + ["create", target.tag] + repo + [
            "--draft", "--target", os.environ["GITHUB_SHA"], "--title", f"MaaCore {target.tag} · macOS",
            "--prerelease=" + str(target.beta).lower(), "--notes", "\n\n".join(notes)], check=True)
    elif existing["prerelease"] != target.beta:
        raise ValueError("unexpected draft channel")
    # Resume an interrupted draft without ever replacing an existing public file.
    draft = get_release(target.tag)
    if not draft or not draft["draft"]:
        raise ValueError("refusing to upload to a published release")
    expected = {f.name: (f.stat().st_size, delta.sha256(f)) for f in files}
    present = {a["name"] for a in draft["assets"]}
    if not present <= expected.keys():
        raise ValueError("unexpected attachments in draft")
    verify_assets(draft, {name: expected[name] for name in present})
    missing = [f for f in files if f.name not in present]
    if missing:
        subprocess.run(gh + ["upload", target.tag] + repo + missing, check=True)
    draft = api(f"repos/{REPO}/releases/{draft['id']}")
    if not draft["draft"] or draft["tag_name"] != target.tag or len(draft["assets"]) != len(files):
        raise ValueError("unexpected draft state")
    verify_assets(draft, expected)
    subprocess.run(gh + ["edit", target.tag] + repo + [
        "--draft=false", "--latest=" + str(not target.beta).lower()], check=True)
    verify_assets(api(f"repos/{REPO}/releases/tags/{target.tag}"), expected)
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
