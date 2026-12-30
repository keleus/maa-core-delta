"""Build an opt-in arm64 runtime in a fresh workspace, then replay the final ZIP."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import unicodedata
from zipfile import ZipFile, ZIP_DEFLATED

import alpha
import delta
from . import check, models
from .models import HERE, digest
from .targets import REPO, UPSTREAM, SHA, Target

UTILS = "f093a19d07db89f2a03bf0ec50c2061a49758783"
DEPS = "v2.15.2"
PINS = {
    "MaaUtils": {"ref": UTILS, "sha256": "fbdfd3e96a669bd6445979001c49dab27f07a8f3072192f9873b69e0c2c4d849"},
    "MaaDeps": {"ref": DEPS, "sha256": "5e1cfa9801a707b6e9c96c1459207c6202d7058150fac591d55d5a6aef1cd1bc"},
}
REBUILT = {"libMaaCore.dylib", "libMaaUtils.dylib"}


def output(*args, cwd=None):
    return subprocess.check_output(args, cwd=cwd, text=True).strip()


def dependency(url, path, pin):
    if not path.exists():
        subprocess.run(["curl", "-q", "-fsSL", "--proto", "=https", "--max-filesize", str(128 << 20),
                        "--retry", "3", "--connect-timeout", "15", "--max-time", "300",
                        "-o", path, url], check=True)
    if digest(path) != pin["sha256"]:
        raise ValueError(f"unexpected dependency: {path.name}")


def validate_source(source, target):
    commit = output("git", "rev-parse", "HEAD", cwd=source)
    gitlink = output("git", "ls-tree", "HEAD", "src/MaaUtils", cwd=source)
    script = (source / "tools/maadeps-download.py").read_text()
    if commit != target.commit or output("git", "status", "--porcelain", cwd=source):
        raise ValueError("expected a clean checkout of the exact upstream commit")
    if (gitlink != f"160000 commit {UTILS}\tsrc/MaaUtils"
            or re.findall(r'^VERSION = "([^"]+)"$', script, re.M) != [DEPS]
            or re.findall(r'^REPO = "([^"]+)"$', script, re.M) != ["MaaAssistantArknights/MaaDeps"]):
        raise ValueError("upstream dependencies changed, review and update the pins")


def prepare_source(source, work):
    utils = source / "src/MaaUtils"
    deps = utils / "MaaDeps"
    dependency(f"https://codeload.github.com/MaaXYZ/MaaUtils/tar.gz/{UTILS}", work / "utils.tar.gz", PINS["MaaUtils"])
    dependency(f"https://github.com/MaaAssistantArknights/MaaDeps/releases/download/{DEPS}/MaaDeps-arm64-osx.tar.xz",
               work / "deps.tar.xz", PINS["MaaDeps"])
    utils.mkdir(exist_ok=True)
    subprocess.run(["tar", "-xf", work / "utils.tar.gz", "--strip-components=1", "-C", utils], check=True)
    deps.mkdir(exist_ok=True)
    subprocess.run(["tar", "-xf", work / "deps.tar.xz", "-C", deps], check=True)
    core = source / "src/MaaCore"
    modern = "check_device_ready" in (core / "Config/OnnxSessions.h").read_text()
    for patch in ["common", "battle" if modern else "battle-legacy"]:
        subprocess.run(["/usr/bin/patch", "-d", core, "-p1", "-F", "0", "-i", HERE / (patch + ".patch")],
                       check=True, stdin=subprocess.DEVNULL)
    for native in (HERE / "native").iterdir():
        if native.suffix in {".mm", ".cpp", ".h"}:
            if (core / native.name).exists():
                raise ValueError("upstream native source name collision")
            shutil.copyfile(native, core / native.name)


def official(target, folder):
    if isinstance(target.runtime, alpha.Alpha):
        _, archive, _, base = target.runtime.unpack(folder)
        return archive, base
    return target.runtime.download(folder), target.runtime.tag


def extract(archive, folder):
    folder.mkdir()
    with ZipFile(archive) as z:
        members = delta.members(z)
        if len({item.orig_filename.split("/")[0] for item in members.values()}) != 1:
            raise ValueError("multiple runtime roots")
        for name, item in members.items():
            if item.file_size > delta.MAX_MEMBER or stat.S_IFMT(item.external_attr >> 16) not in (0, stat.S_IFREG):
                raise ValueError("unsupported runtime entry")
            dest = folder / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            with z.open(item) as src, dest.open("xb") as dst:
                shutil.copyfileobj(src, dst)


def prepare(target, source, work):
    validate_source(source, target)
    work.mkdir(exist_ok=True)
    archive, base = official(target, work)
    runtime = work / target.version(base)
    extract(archive, runtime)
    (work / "base.txt").write_text(base)
    keys = models.cache_ids(runtime)
    if dest := os.environ.get("GITHUB_OUTPUT"):
        with Path(dest).open("a") as f:
            for name, key in keys.items():
                print(f"{name}={key}", file=f)
    print("Verified upstream", target.commit, target.runtime.digest, keys, flush=True)


def compile_core(source, build, version):
    subprocess.run(["cmake", "-S", source, "-B", build, "-G", "Ninja", "-DCMAKE_BUILD_TYPE=Release",
                    f"-DMAA_HASH_VERSION={version}", "-DWITH_MAC_SCK=ON", "-DWITH_EXTRA_CALLERS=ON",
                    "-DCMAKE_OSX_ARCHITECTURES=arm64", "-DCMAKE_OSX_DEPLOYMENT_TARGET=14.0"], check=True)
    subprocess.run(["cmake", "--build", build, "--target", "MaaCore", "--parallel", "3"], check=True)


def check_libraries(runtime):
    files = {p.name for p in runtime.glob("*.dylib")}
    if not REBUILT <= files:
        raise ValueError("missing core libraries")
    for name in sorted(files):
        lib = runtime / name
        if output("lipo", "-archs", lib) != "arm64":
            raise ValueError(f"{name} is not arm64")
        subprocess.run(["codesign", "--verify", "--strict", lib], check=True)
        commands = output("otool", "-l", lib)
        paths = re.findall(r"cmd LC_RPATH\s+cmdsize \d+\s+path (.+?) \(offset ", commands)
        if any(p.rstrip("/") not in {"@loader_path", "@executable_path"} for p in paths):
            raise ValueError(f"nonportable RPATH in {name}")
        for line in output("otool", "-L", lib).splitlines()[1:]:
            linked = line.strip().split(" (compatibility")[0]
            # v6.23.5 ships this optional, dynamically loaded MaaFramework
            # plugin without its external host. Keep its original arm64 slice.
            if (runtime.name.startswith("v6.23.5+") and name == "libMaaAdbControlUnit.dylib"
                    and linked == "@rpath/libMaaControlUnit.dylib"):
                continue
            if not linked.startswith(("/System/Library/", "/usr/lib/")) and not (
                    linked.startswith("@rpath/") and linked.removeprefix("@rpath/") in files):
                raise ValueError(f"unexpected dependency in {name}: {linked}")
    return sorted(files)


def install_libraries(build, runtime):
    for file in runtime.glob("*.dylib"):
        if file.name in REBUILT:
            shutil.copyfile(build / "bin" / file.name, file)
        else:
            thin = file.with_suffix(".arm64")
            subprocess.run(["lipo", file, "-thin", "arm64", "-output", thin], check=True)
            thin.replace(file)
    return check_libraries(runtime)


def builder():
    sha, run = os.environ["GITHUB_SHA"], os.environ["GITHUB_RUN_ID"]
    if not SHA.fullmatch(sha) or not re.fullmatch("[1-9][0-9]*", run):
        raise ValueError("invalid builder identity")
    return {"commit": sha, "run": int(run)}


def sources(target, sha):
    return f"""# MaaCore for Apple Silicon

This is an unofficial modified arm64 distribution. It includes native Core ML
battle inference, ONNX fallback, in-memory OCR and isolated replay probes.
The original MAA resources and runtime dependencies retain their licenses.

* MaaCore source and license: https://github.com/{UPSTREAM}/tree/{target.commit}
* User agreement: https://github.com/{UPSTREAM}/blob/{target.commit}/terms-of-service.md
* Patches, source, conversion and build scripts: https://github.com/{REPO}/tree/{sha}/coreml
* Build workflow: https://github.com/{REPO}/blob/{sha}/.github/workflows/coreml-build.yml
* MaaUtils: https://github.com/MaaXYZ/MaaUtils/tree/{UTILS}
* MaaDeps: https://github.com/MaaAssistantArknights/MaaDeps/releases/tag/{DEPS}

AGPL-3.0. See LICENSE and the corresponding upstream sources.
Set MAA_MYGO_DISABLE_COREML=1 before starting the core to disable Core ML.
"""


def package(target, source, runtime, base, identity, dist, fixtures):
    owner = builder()
    dist.mkdir()
    archive = dist / target.name
    utils = source / "src/MaaUtils"
    share = utils / "MaaDeps/vcpkg/installed/maa-arm64-osx/share"
    notices = [b"MaaUtils\n\n" + (utils / "LICENSE.md").read_bytes()]
    for file in sorted(share.glob("*/copyright")):
        notices.append(file.parent.name.encode() + b"\n\n" + file.read_bytes())
    if len(notices) == 1:
        raise ValueError("MaaDeps copyright notices missing")
    with ZipFile(archive, "x", compression=ZIP_DEFLATED, compresslevel=6) as z:
        z.write(source / "LICENSE", runtime.name + "/LICENSE")
        z.writestr(runtime.name + "/THIRD-PARTY-NOTICES.txt", b"\n\n".join(notices))
        z.writestr(runtime.name + "/SOURCE.md", sources(target, owner["commit"]))
        for file in sorted(runtime.rglob("*")):
            if file.is_symlink():
                raise ValueError("unexpected runtime link")
            if file.is_file():
                path = unicodedata.normalize("NFC", file.relative_to(runtime.parent).as_posix())
                z.write(file, path)
    with tempfile.TemporaryDirectory(dir=runtime.parent) as tmp:
        copy = Path(tmp) / runtime.name
        extract(archive, copy)
        libs = check_libraries(copy)
        checks = check.verify(copy, fixtures)
    full = {"name": archive.name, "size": archive.stat().st_size, "digest": delta.sha256(archive)}
    manifest = {"format": 1, "kind": "macos-arm64-coreml", "target": target.encode(), "builder": owner,
                "official_version": base, "core": runtime.name, "full": full, "dependencies": PINS,
                "models": identity, "verified_dylibs": libs, "checks": checks}
    (dist / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"Validated {full}", flush=True)


def build(target, source, work, cache, dist):
    validate_source(source, target)
    base = (work / "base.txt").read_text()
    runtime = work / target.version(base)
    prepare_source(source, work)
    identity = models.prepare(runtime, cache, source / "src/MaaCore/MacModelHashes.h")
    compile_core(source, work / "build", runtime.name)
    install_libraries(work / "build", runtime)
    package(target, source, runtime, base, identity, dist, work / "fixtures")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=["prepare", "build"])
    args = parser.parse_args()
    target = Target.decode(json.loads(os.environ["COREML_TARGET"]))
    source, work, cache, dist = [Path(p).resolve() for p in ("upstream", "work", "cache", "dist")]
    if args.phase == "prepare":
        prepare(target, source, work)
    else:
        build(target, source, work, cache, dist)
