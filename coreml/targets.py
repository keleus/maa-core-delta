"""Publish only the latest verified, mirrored dev-v2 Alpha."""
import dataclasses
import json
import os
from pathlib import Path
import re
import subprocess

import alpha
import publish

REVISION = 2
UPSTREAM = publish.UPSTREAM
REPO = publish.REPO
SHA = re.compile("[0-9a-f]{40}")
DIGEST = re.compile("sha256:[0-9a-f]{64}")
ALPHA = re.compile(r"alpha-([1-9][0-9]*)-([1-9][0-9]*)")


@dataclasses.dataclass(frozen=True)
class Target:
    runtime: alpha.Alpha
    commit: str

    def __post_init__(self):
        r = self.runtime
        if (not SHA.fullmatch(self.commit) or not DIGEST.fullmatch(r.digest)
                or type(r.size) is not int or not 0 < r.size < 1 << 30):
            raise ValueError("invalid upstream identity")
        match = ALPHA.fullmatch(r.tag)
        if (not isinstance(r, alpha.Alpha) or not match or self.commit != r.commit or int(match[2]) != r.artifact
                or type(r.artifact) is not int or type(r.run) is not int or r.run <= 0):
            raise ValueError("incorrect Alpha identity")

    @property
    def tag(self):
        return f"coreml-r{REVISION}-{self.runtime.tag}"

    @property
    def name(self):
        return f"MaaCore-{self.tag}-macos-arm64.zip"

    @property
    def beta(self):
        # Keep publish.finish from changing the historical latest release.
        return True

    def encode(self):
        return dict(commit=self.commit, upstream=dataclasses.asdict(self.runtime), release=self.tag)

    @classmethod
    def decode(cls, data):
        source = data["upstream"]
        if not ALPHA.fullmatch(source["tag"]):
            raise ValueError("only Alpha runtimes are supported")
        target = cls(alpha.Alpha(**source), data["commit"])
        if data != target.encode():
            raise ValueError("unexpected release identity")
        return target

    def version(self, base):
        match = alpha.RUNTIME.fullmatch(f"MAA-{base}-macos-runtime-universal.zip")
        if not match or match[2] and not self.commit.startswith(match[2]):
            raise ValueError("core version does not match the Alpha commit")
        return f"{base}+mygo.coreml.{REVISION}"


def public_release(tag):
    # Constant cost even after many months of Alpha releases. A missing public
    # release may still have an unpublished draft; the publisher checks by ID.
    if not re.fullmatch(r"[A-Za-z0-9.-]+", tag):
        raise ValueError("invalid tag")
    p = subprocess.run(["gh", "api", f"repos/{REPO}/releases/tags/{tag}"],
                       capture_output=True, text=True, timeout=60)
    if p.returncode:
        if "HTTP 404" in p.stderr:
            return None
        raise RuntimeError(f"release lookup failed for {tag}: {p.stderr[-250:]}")
    item = json.loads(p.stdout)
    if item["tag_name"] != tag:
        raise ValueError("wrong release tag")
    return None if item["draft"] else item


def mirrored(r):
    item = public_release(r.tag)
    if item is None:
        return False
    note, = (a for a in item["assets"] if a["name"] == "manifest.json")
    if not item["prerelease"] or note["state"] != "uploaded" or not 0 < note["size"] < 256 * 1024:
        raise ValueError("unverified Alpha mirror")
    meta = publish.api(f"repos/{REPO}/releases/assets/{int(note['id'])}", "-H", "Accept: application/octet-stream")
    if (meta["tag"] != r.tag or meta["upstream"] != r.url
            or meta["full"] != dict(name=r.name, size=r.size, digest=r.digest)):
        raise ValueError("Alpha mirror identity changed")
    return True


def present(target):
    item = public_release(target.tag)
    if item is None:
        return False
    assets = {a["name"]: a for a in item["assets"]}
    if (not item["prerelease"] or len(item["assets"]) != 2 or set(assets) != {target.name, "manifest.json"}
            or any(a["state"] != "uploaded" or not DIGEST.fullmatch(a.get("digest") or "")
                   or not 0 < a["size"] < 1 << 30 for a in assets.values())
            or assets["manifest.json"]["size"] > 256 * 1024):
        raise ValueError(f"unexpected existing release {target.tag}")
    ident = int(assets["manifest.json"]["id"])
    manifest = publish.api(f"repos/{REPO}/releases/assets/{ident}", "-H", "Accept: application/octet-stream")
    full = assets[target.name]
    if (manifest.get("target") != target.encode() or manifest.get("full") !=
            {k: full[k] for k in ("name", "size", "digest")}):
        raise ValueError(f"published upstream identity changed: {target.tag}")
    return True


def plan(force=False):
    runtime, previous = alpha.latest()
    target = Target(runtime, runtime.commit)
    if not mirrored(runtime):
        # Only a manual, non-publishing run may exercise an earlier mirror.
        if force:
            for run in previous:
                candidate = alpha.artifact_for(run)
                if candidate and mirrored(candidate):
                    print(f"{runtime.tag}: mirror pending, testing {candidate.tag} without publishing")
                    return Target(candidate, candidate.commit).encode()
        print(f"{target.tag}: official mirror not ready, waiting for a later sync")
    elif not force and present(target):
        print(f"{target.tag}: verified release already exists")
    else:
        return target.encode()
    return None


if __name__ == "__main__":
    if os.environ.get("COREML_CHANNEL", "alpha") != "alpha":
        raise ValueError("only Alpha runtimes are supported")
    target = plan(os.environ.get("COREML_VERIFY_EXISTING") == "true")
    payload = json.dumps(target, separators=(",", ":"))
    print(payload)
    if output := os.environ.get("GITHUB_OUTPUT"):
        with Path(output).open("a") as f:
            print("target=" + payload, file=f)
            print("needed=" + str(target is not None).lower(), file=f)
