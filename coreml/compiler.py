"""Cross-Alpha object reuse with full header checks and no remote cache backend."""
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tarfile
import tempfile
import time

from .models import digest

CCACHE = "4.14.4"
ARCHIVE = f"ccache-{CCACHE}-darwin"
URL = f"https://github.com/ccache/ccache/releases/download/v{CCACHE}/{ARCHIVE}.tar.gz"
CHECKSUM = "de1429cbcd37d761c5b01153aa99f6f7df7b9a6796d0bd6661bea72782954c72"


def dependency(url, path, pin):
    if path.is_symlink():
        raise ValueError(f"unexpected dependency link: {path.name}")
    if not path.exists():
        # A cancellation must not leave a partial file in the next build's cache.
        with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
            archive = Path(tmp) / path.name
            subprocess.run(["curl", "-q", "-fsSL", "--proto", "=https", "--max-filesize", str(128 << 20),
                            "--retry", "3", "--connect-timeout", "15", "--max-time", "300",
                            "-o", archive, url], check=True)
            if digest(archive) != pin["sha256"]:
                raise ValueError(f"unexpected dependency: {path.name}")
            archive.replace(path)
    elif not path.is_file() or digest(path) != pin["sha256"]:
        raise ValueError(f"unexpected dependency: {path.name}")


def cache_prefix(pins):
    # Clang still hashes the source, compiler, flags and each header within this scope.
    values = [CCACHE, pins, platform.machine(), platform.mac_ver()[0],
              subprocess.check_output(["xcrun", "clang", "--version"], text=True),
              subprocess.check_output(["xcrun", "--show-sdk-build-version"], text=True)]
    ident = hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()[:32]
    return f"mac-objects-v1-{ident}-"


def launcher(work, downloads):
    path = downloads / (ARCHIVE + ".tar.gz")
    try:
        dependency(URL, path, {"sha256": CHECKSUM})
    except subprocess.CalledProcessError:
        print("ccache unavailable, compiling with Clang only", flush=True)
        return None
    # No executable, configuration or hooks come from the restored object cache.
    binary = work / "ccache"
    with tarfile.open(path, "r:gz") as tar:
        item = tar.getmember(ARCHIVE + "/ccache")
        if not item.isfile() or not 0 < item.size < 16 << 20:
            raise ValueError("invalid ccache binary")
        with tar.extractfile(item) as src, binary.open("xb") as dest:
            shutil.copyfileobj(src, dest)
    binary.chmod(0o700)
    return binary


def environment(work, cache, base, namespace):
    env = {k: v for k, v in os.environ.items() if not k.startswith("CCACHE_")}
    config = work / "ccache.conf"
    config.write_text("")
    env.update(CCACHE_CONFIGPATH=str(config), CCACHE_DIR=str(cache), CCACHE_BASEDIR=str(base),
               CCACHE_MAXSIZE="768M", CCACHE_COMPILERCHECK="content", CCACHE_NAMESPACE=namespace,
               CCACHE_TEMPDIR=str(work / "ccache-tmp"), CCACHE_STATSLOG=str(work / "ccache.stats"))
    return env


def prune_lto(root, limit=256 << 20):
    # Apple ld also expires old entries. Bound aggregate space after an SDK change.
    total = 0
    entries = []
    for scope in root.glob("mac-objects-v1-*"):
        if scope.is_symlink() or not scope.is_dir():
            continue
        for path in scope.glob("llvmcache-*"):
            if not path.is_symlink() and path.is_file():
                info = path.stat()
                entries.append((info.st_mtime_ns, path, info.st_size))
                total += info.st_size
    for _, path, size in sorted(entries):
        if total <= limit:
            break
        path.unlink(missing_ok=True)
        total -= size


def compile_core(source, build, version, cache, pins, *, parallel=3, downloads=None):
    start = time.monotonic()
    work = build.parent
    tool = launcher(work, downloads or work)
    scope = cache_prefix(pins)
    env = environment(work, cache / "ccache", os.path.commonpath([source, build]), scope)
    lto = cache / "thinlto" / scope
    if any(p.is_symlink() for p in (cache, cache / "ccache", lto.parent, lto)):
        raise ValueError("unexpected compiler cache link")
    lto.mkdir(exist_ok=True, parents=True)
    launchers = [f"-DCMAKE_{lang}_COMPILER_LAUNCHER={tool}" for lang in ("C", "CXX", "OBJCXX")] if tool else []
    subprocess.run(["cmake", "-S", source, "-B", build, "-G", "Ninja", "-DCMAKE_BUILD_TYPE=Release",
                    f"-DMAA_HASH_VERSION={version}", "-DWITH_MAC_SCK=ON", "-DWITH_EXTRA_CALLERS=ON",
                    "-DCMAKE_OSX_ARCHITECTURES=arm64", "-DCMAKE_OSX_DEPLOYMENT_TARGET=14.0",
                    "-DENABLE_CCACHE=OFF", f"-DMYGO_LTO_CACHE={lto}", *launchers], check=True, env=env)
    subprocess.run(["cmake", "--build", build, "--target", "MaaCore", "--parallel", str(parallel)],
                   check=True, env=env)
    stats = Path(env["CCACHE_STATSLOG"])
    counts = Counter(stats.read_text().splitlines()) if tool and stats.exists() else Counter()
    hits = counts["direct_cache_hit"] + counts["preprocessed_cache_hit"]
    misses = counts["cache_miss"]
    elapsed = round(time.monotonic() - start, 2)
    prune_lto(lto.parent)
    print(f"MaaCore build: {elapsed}s, ccache {hits}/{hits + misses} hits, {misses} misses", flush=True)
    return {"seconds": elapsed, "hits": hits, "misses": misses}
