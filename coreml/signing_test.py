"""Exercise Linux signing with SDK-free version fixtures, never a distributable core."""
from pathlib import Path
import subprocess
from zipfile import ZipFile

from scripts.test_support import isolated_test
from . import baseline, build, reuse
from .models import HERE

OLD = "v1.0.0-1-gaaaaaaa+mygo.coreml.2"
NEW = "v1.0.0-101-gbbbbbbbbbb+mygo.coreml.2"


def verify(output):
    with isolated_test() as (home, env):
        obj = home / "version.o"
        subprocess.run(["clang++", "-target", "arm64-apple-macos14", "-std=c++20", "-O3", "-c",
                        HERE / "native/MacVersion.cpp", f'-DMYGO_RUNTIME_VERSION="{OLD}"', "-o", obj],
                       env=env, check=True)
        with ZipFile(home / "native.zip", "x") as archive:
            for name in sorted(build.REBUILT):
                lib = home / name
                subprocess.run(["ld64.lld", "-arch", "arm64", "-platform_version", "macos", "14.0", "14.0",
                                "-dylib", "-adhoc_codesign", "-install_name", "@rpath/" + name,
                                obj, "-o", lib], env=env, check=True)
                archive.write(lib, OLD + "/" + name)
        second = home / "audit"
        with ZipFile(home / "native.zip") as archive:
            for folder in (output, second):
                folder.mkdir()
                reuse.signed_libraries(archive, {"core": OLD}, NEW, folder)
        for name in sorted(build.REBUILT):
            data = (output / name).read_bytes()
            if (data != (second / name).read_bytes() or baseline.field(NEW) not in data
                    or OLD.encode() in data):
                raise ValueError(f"non-reproducible version update in {name}")
            print(f"{name}: {NEW}, reproducible ad-hoc signature")


if __name__ == "__main__":
    verify(Path("version-fixtures"))
