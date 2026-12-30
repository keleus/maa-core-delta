"""Assemble resource-only Alpha updates on Ubuntu from a verified native release."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from zipfile import ZipFile

import delta
import publish
from . import baseline, build, release, targets
from .targets import REPO, REVISION, Target

TAG = re.compile(rf"coreml-r{REVISION}-alpha-[1-9][0-9]*-[1-9][0-9]*")


def published(tag):
    if not TAG.fullmatch(tag):
        raise ValueError("invalid native replay tag")
    item = targets.public_release(tag)
    if (not item or not item["prerelease"] or item["author"]["login"] != "github-actions[bot]"
            or not targets.SHA.fullmatch(item["target_commitish"])):
        raise ValueError("untrusted Core ML release")
    name = f"MaaCore-{tag}-macos-arm64.zip"
    assets = {a["name"]: a for a in item["assets"]}
    if (len(item["assets"]) != 2 or set(assets) != {name, "manifest.json"}
            or any(a["state"] != "uploaded" or not 0 < a["size"] < 1 << 30
                   or not targets.DIGEST.fullmatch(a.get("digest") or "") for a in assets.values())
            or assets["manifest.json"]["size"] > 256 << 10):
        raise ValueError("invalid baseline assets")
    note = assets["manifest.json"]
    data = subprocess.check_output(["gh", "api", f"repos/{REPO}/releases/assets/{int(note['id'])}",
                                    "-H", "Accept: application/octet-stream"], timeout=60)
    if len(data) != note["size"] or "sha256:" + hashlib.sha256(data).hexdigest() != note["digest"]:
        raise ValueError("baseline manifest digest changed")
    meta = json.loads(data)
    source = Target.decode(meta["target"])
    if (source.tag != tag or meta["builder"]["commit"] != item["target_commitish"]
            or meta["core"] != source.version(meta["official_version"])
            or meta["kind"] != "macos-arm64-coreml" or meta["format"] != 1
            or meta["full"] != {key: assets[name][key] for key in ("name", "size", "digest")}):
        raise ValueError("baseline metadata mismatch")
    return meta


def find_native(target):
    # Follow at most one link. Never re-stamp a previously re-stamped binary.
    items = publish.api(f"repos/{REPO}/releases?per_page=100")
    candidates = [r for r in items if not r["draft"] and TAG.fullmatch(r["tag_name"])
                  and r["tag_name"] != target.tag]
    if not candidates:
        return None
    newest = max(candidates, key=lambda r: r["published_at"])
    meta = published(newest["tag_name"])
    origin = meta.get("replay_from")
    if not origin:
        return None  # predates version fields
    if origin != newest["tag_name"]:
        meta = published(origin)
    if meta["replay_from"] != origin or meta["target"]["release"] != origin:
        raise ValueError("recursive replay origin")
    return meta


def download(meta, work):
    full = meta["full"]
    path = work / full["name"]
    url = f"https://github.com/{REPO}/releases/download/{meta['replay_from']}/{path.name}"
    subprocess.run(["curl", "-q", "-fsSL", "--proto", "=https", "--retry", "3", "--connect-timeout", "15",
                    "--max-time", "600", "--max-filesize", str(full["size"]), "-o", path, url], check=True)
    if path.stat().st_size != full["size"] or delta.sha256(path) != full["digest"]:
        raise ValueError("native ZIP checksum mismatch")
    return path


def signed_libraries(archive, meta, version, folder):
    for name in sorted(build.REBUILT):
        path = folder / name
        binary = archive.read(meta["core"] + "/" + name)
        path.write_bytes(baseline.stamp(binary, meta["core"], version))
        subprocess.run(["rcodesign", "sign", "--timestamp-url", "none", path], check=True)
        baseline.stamp(path.read_bytes(), version, version)


def assemble(target, source, runtime, base, dist, meta, native_zip):
    if (meta["dependencies"] != build.PINS or meta["replay_from"] != meta["target"]["release"]
            or meta["native_inputs"] != baseline.fingerprint(source, runtime, build.REBUILT)):
        raise ValueError("native inputs changed")
    libs = sorted(p.name for p in runtime.glob("*.dylib"))
    if libs != meta["verified_dylibs"]:
        raise ValueError("native library set changed")
    with ZipFile(native_zip) as archive:
        signed_libraries(archive, meta, runtime.name, runtime)
        prefix = meta["core"] + "/"
        notices = archive.read(prefix + "THIRD-PARTY-NOTICES.txt")
        for name, entry in delta.members(archive).items():
            if name.startswith("resource/mygo-coreml/"):
                dest = runtime / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                with dest.open("xb") as out:
                    out.write(archive.read(entry))
    path = build.write_zip(target, source, runtime, dist, notices)
    build.write_manifest(target, base, path, meta["models"], libs, meta["checks"],
                         meta["native_inputs"], meta["replay_from"])


def try_reuse(target, source, work, dist, weights):
    meta = find_native(target)
    if not meta or meta["dependencies"] != build.PINS:
        print("No compatible native baseline yet")
        return False
    work.mkdir()
    original, base = build.official(target, work)
    runtime = work / target.version(base)
    build.extract(original, runtime)
    build.verify_preflight(runtime, weights)
    for lib in runtime.glob("*.dylib"):
        if lib.name not in build.REBUILT:
            lib.write_bytes(release.arm64_slice(lib.read_bytes()))
    if baseline.fingerprint(source, runtime, build.REBUILT) != meta["native_inputs"]:
        print("Source, recipe, dependencies, models or replay inputs changed")
        return False
    assemble(target, source, runtime, base, dist, meta, download(meta, work))
    return True


def audit(path, meta, work):
    # Reproduce both ad-hoc signed libraries independently on the audit runner.
    native = published(meta["replay_from"])
    if (native["target"]["release"] != native["replay_from"]
            or any(native[k] != meta[k] for k in ("native_inputs", "dependencies", "models", "checks",
                                                 "verified_dylibs", "replay_from"))):
        raise ValueError("native replay does not match the published baseline")
    with ZipFile(download(native, work)) as archive, ZipFile(path) as candidate:
        signed_libraries(archive, native, meta["core"], work)
        for name in build.REBUILT:
            if candidate.read(meta["core"] + "/" + name) != (work / name).read_bytes():
                raise ValueError("repackaged library differs from the native baseline")


if __name__ == "__main__":
    target = Target.decode(json.loads(os.environ["COREML_TARGET"]))
    reused = try_reuse(target, Path("upstream"), Path("work"), Path("dist"), json.loads(os.environ["COREML_WEIGHTS"]))
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as out:
        print("reused=" + str(reused).lower(), file=out)
