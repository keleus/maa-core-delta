"""Resolve only verified upstream builds that already have an official mirror."""
import dataclasses
import json
import os
from pathlib import Path
import re
import subprocess

import alpha
import publish

REVISION = 1
UPSTREAM = publish.UPSTREAM
REPO = publish.REPO
SHA = re.compile("[0-9a-f]{40}")
DIGEST = re.compile("sha256:[0-9a-f]{64}")
ALPHA = re.compile(r"alpha-([1-9][0-9]*)-([1-9][0-9]*)")


@dataclasses.dataclass(frozen=True)
class Target:
    runtime: publish.Runtime
    commit: str

    def __post_init__(self):
        r = self.runtime
        if (not SHA.fullmatch(self.commit) or not DIGEST.fullmatch(r.digest)
                or type(r.size) is not int or not 0 < r.size < 1 << 30):
            raise ValueError("invalid upstream identity")
        if isinstance(r, alpha.Alpha):
            match = ALPHA.fullmatch(r.tag)
            if (not match or self.commit != r.commit or int(match[2]) != r.artifact
                    or type(r.artifact) is not int or type(r.run) is not int or r.run <= 0):
                raise ValueError("incorrect Alpha identity")
        else:
            publish.version(r.tag)

    @property
    def tag(self):
        return f"coreml-r{REVISION}-{self.runtime.tag}"

    @property
    def name(self):
        return f"MaaCore-{self.tag}-macos-arm64.zip"

    @property
    def beta(self):
        # Even a stable upstream version is a separate, opt-in prerelease.
        return True

    def encode(self):
        return dict(commit=self.commit, upstream=dataclasses.asdict(self.runtime), release=self.tag)

    @classmethod
    def decode(cls, data):
        source = data["upstream"]
        kind = alpha.Alpha if ALPHA.fullmatch(source["tag"]) else publish.Runtime
        target = cls(kind(**source), data["commit"])
        if data != target.encode():
            raise ValueError("unexpected release identity")
        return target

    def version(self, base):
        if isinstance(self.runtime, alpha.Alpha):
            match = alpha.RUNTIME.fullmatch(f"MAA-{base}-macos-runtime-universal.zip")
            if not match or match[2] and not self.commit.startswith(match[2]):
                raise ValueError("core version does not match the Alpha commit")
        elif base != self.runtime.tag:
            raise ValueError("core version does not match the upstream tag")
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
    if isinstance(r, alpha.Alpha):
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
    return publish.complete(r, item)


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


def select(channel):
    if channel not in {"all", "runtime", "stable", "beta", "alpha"}:
        raise ValueError("unsupported channel")
    if channel != "alpha":
        stable = publish.Runtime.parse(publish.api(f"repos/{UPSTREAM}/releases/latest"))
        releases = publish.api(f"repos/{UPSTREAM}/releases?per_page=30")
        recent = [r for item in releases if (r := publish.Runtime.parse(item))]
        for r, _ in publish.plan(stable, recent):
            if channel in {"all", "runtime", "beta" if r.beta else "stable"}:
                sha = publish.api(f"repos/{UPSTREAM}/commits/{r.tag}")["sha"]
                yield Target(r, sha)
    if channel in {"all", "alpha"}:
        url = f"repos/{UPSTREAM}/actions/workflows/ci.yml/runs?branch={alpha.BRANCH}&event=push&status=success&per_page=5"
        runs = filter(alpha.trusted, publish.api(url)["workflow_runs"])
        run = max(runs, key=lambda r: r["run_number"], default=None)
        if not run or not (r := alpha.artifact_for(run)):
            raise ValueError("no verified upstream Alpha artifact")
        yield Target(r, r.commit)


def plan(channel, force=False):
    for target in select(channel):
        if not mirrored(target.runtime):
            print(f"{target.tag}: official mirror not ready, waiting for a later sync")
        elif not force and present(target):
            print(f"{target.tag}: verified release already exists")
        else:
            yield target.encode()


if __name__ == "__main__":
    channel = os.environ.get("COREML_CHANNEL", "all")
    rows = list(plan(channel, os.environ.get("COREML_VERIFY_EXISTING") == "true"))
    matrix = json.dumps({"include": rows}, separators=(",", ":"))
    print(matrix)
    if output := os.environ.get("GITHUB_OUTPUT"):
        with Path(output).open("a") as f:
            print("matrix=" + matrix, file=f)
            print("needed=" + str(bool(rows)).lower(), file=f)
