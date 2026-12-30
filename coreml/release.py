"""Review a Mac artifact on Linux without executing anything from the builder."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import struct
import tempfile
import unicodedata
from zipfile import ZipFile

import alpha
import delta
import publish
from . import build, check, models, targets
from .targets import REPO, UPSTREAM, Target

HEX = re.compile("[0-9a-f]{64}")
ARM64 = 0x0100000C


def arm64_slice(data):
    magic, count = struct.unpack_from(">II", data)
    if magic != 0xcafebabe or count != 2:
        raise ValueError("expected an official universal binary")
    rows = [struct.unpack_from(">5I", data, 8 + i * 20) for i in range(count)]
    (_, _, offset, size, _), = [row for row in rows if row[0] == ARM64]
    if not 0 < offset < offset + size <= len(data):
        raise ValueError("invalid arm64 slice")
    return data[offset:offset+size]


def model_files(manifest, original, members):
    identities = manifest["models"]
    if set(identities) != {spec[0] for spec in models.SPECS}:
        raise ValueError("wrong model set")
    expected = {}
    for key, stem, *_ in models.SPECS:
        entry = identities[key]
        sha = hashlib.sha256(original.read(members[f"resource/onnx/{stem}.onnx"])).hexdigest()
        if (entry["onnx"] != sha or not re.fullmatch(f"macml-{key}-[0-9a-f]{{24}}-{sha}", entry["key"])
                or "coremldata.bin" not in entry["files"]):
            raise ValueError("compiled model does not match official weights")
        for name, digest in entry["files"].items():
            if not HEX.fullmatch(digest) or not re.fullmatch(r"[\w./-]+", name, re.ASCII):
                raise ValueError("invalid model manifest")
            expected[f"resource/mygo-coreml/{key}.mlmodelc/{name}"] = digest
    return expected


def verify_zip(path, official, manifest, target):
    prefix = manifest["core"] + "/"
    with ZipFile(official) as original, ZipFile(path) as archive:
        before = {unicodedata.normalize("NFC", k): v for k, v in delta.members(original).items()}
        after = delta.members(archive)
        extra = model_files(manifest, original, before)
        docs = {"LICENSE", "SOURCE.md", "THIRD-PARTY-NOTICES.txt"}
        if (set(after) != set(before) | set(extra) or len(archive.infolist()) != len(after) + len(docs)
                or set(archive.namelist()) != {prefix + k for k in set(after) | docs}
                or any(not stat.S_IFMT(i.external_attr >> 16) in (0, stat.S_IFREG)
                       or i.file_size > delta.MAX_MEMBER for i in archive.infolist())):
            raise ValueError("unexpected ZIP entries")
        if (archive.read(prefix + "LICENSE") != (models.HERE.parent / "LICENSE").read_bytes()
                or archive.read(prefix + "SOURCE.md") != build.sources(target, build.builder()["commit"]).encode()
                or not archive.read(prefix + "THIRD-PARTY-NOTICES.txt").startswith(b"MaaUtils\n\n")):
            raise ValueError("missing license or source information")
        libs = sorted(k for k in before if "/" not in k and k.endswith(".dylib"))
        if not build.REBUILT <= set(libs) or libs != manifest["verified_dylibs"]:
            raise ValueError("library list changed")
        for name, item in after.items():
            data = archive.read(item)
            if name in extra:
                if hashlib.sha256(data).hexdigest() != extra[name]:
                    raise ValueError("compiled model digest mismatch")
            elif name in libs:
                if struct.unpack_from("<4I", data)[0::3] != (0xfeedfacf, 6) or struct.unpack_from("<I", data, 4)[0] != ARM64:
                    raise ValueError("expected an arm64 Mach-O dynamic library")
                if name not in build.REBUILT and data != arm64_slice(original.read(before[name])):
                    raise ValueError(f"modified upstream dependency: {name}")
            elif data != original.read(before[name]):
                raise ValueError(f"modified upstream resource: {name}")


def verify_manifest(folder, target):
    path, note = folder / target.name, folder / "manifest.json"
    if (set(folder.iterdir()) != {path, note} or any(p.is_symlink() or not p.is_file() for p in (path, note))
            or not 0 < note.stat().st_size <= 256 * 1024 or not 0 < path.stat().st_size < 1 << 30):
        raise ValueError("unexpected artifact files")
    meta = json.loads(note.read_text())
    if (meta["format"] != 1 or meta["kind"] != "macos-arm64-coreml" or meta["dependencies"] != build.PINS
            or meta["builder"] != build.builder() or meta["target"] != target.encode()
            or meta["core"] != target.version(meta["official_version"])
            or meta["full"] != dict(name=target.name, size=path.stat().st_size, digest=delta.sha256(path))):
        raise ValueError("incorrect build origin or checksum")
    if set(meta["checks"]) != set(check.COUNTS):
        raise ValueError("incomplete offline replay")
    for mode, (hits, failures) in check.COUNTS.items():
        report = meta["checks"][mode]
        if (report["hits"] != hits or report["failures"] != failures or len(report["reviews"]) != 3
                or any(type(n) is not int or not 0 <= n <= k for n, k in zip(report["reviews"], hits, strict=True))):
            raise ValueError(f"unexpected {mode} counts")
    return meta


def confirm_source(target):
    r = target.runtime
    if isinstance(r, alpha.Alpha):
        run = publish.api(f"repos/{UPSTREAM}/actions/runs/{r.run}")
        if alpha.artifact_for(run) != r:
            raise ValueError("official Alpha artifact changed")
    else:
        item = publish.api(f"repos/{UPSTREAM}/releases/tags/{r.tag}")
        if publish.Runtime.parse(item) != r or publish.api(f"repos/{UPSTREAM}/commits/{r.tag}")["sha"] != target.commit:
            raise ValueError("official release changed")
    if not targets.mirrored(r):
        raise ValueError("official mirror unavailable")


def authorized(env):
    return (env.get("GITHUB_REPOSITORY") == REPO and env.get("GITHUB_REF") == "refs/heads/main"
            and env.get("GITHUB_EVENT_NAME") in {"push", "workflow_run", "workflow_dispatch"}
            and env.get("COREML_PUBLISH") == "true")


def release(target, folder, upload):
    if upload and not authorized(os.environ):
        raise ValueError("publication requires the authorized main workflow")
    meta = verify_manifest(folder, target)
    confirm_source(target)
    with tempfile.TemporaryDirectory() as tmp:
        original, base = build.official(target, Path(tmp))
        if meta["official_version"] != base:
            raise ValueError("unexpected upstream core version")
        verify_zip(folder / target.name, original, meta, target)
    print(f"{target.tag}: verified source, replay counts, arm64 slices, resources and compiled models")
    if not upload or targets.present(target):
        return
    existing = publish.get_release(target.tag)
    owner = meta["builder"]
    notes = [
        f"**非官方 Apple Silicon 预发布包** · `{meta['core']}` · macOS 14+ arm64。"
        "仅供选择此构建的客户端使用。采用 ad-hoc 签名，未做 Developer ID 公证。",
        "战斗技能、部署方向和血条使用 Core ML，系统决定实际计算单元。保留原版 ONNX 和文字模型。"
        "运行前设置 `MAA_MYGO_DISABLE_COREML=1` 可关闭加速。",
        f"[官方渠道镜像](https://github.com/{REPO}/releases/tag/{target.runtime.tag}) · "
        f"[上游源码](https://github.com/{UPSTREAM}/tree/{target.commit}) · "
        f"[上游许可](https://github.com/{UPSTREAM}/blob/{target.commit}/LICENSE) · "
        f"[用户协议](https://github.com/{UPSTREAM}/blob/{target.commit}/terms-of-service.md)",
        f"[加速源码与构建脚本](https://github.com/{REPO}/tree/{owner['commit']}/coreml) · "
        f"[构建与回放](https://github.com/{REPO}/actions/runs/{owner['run']})",
        f"完整包 SHA-256 `{meta['full']['digest'][7:]}`",
    ]
    if existing and (existing.get("target_commitish") != owner["commit"]
                     or existing.get("body", "").replace("\r\n", "\n") != "\n\n".join(notes)):
        raise ValueError("draft belongs to another build, retry the original publishing job")
    publish.finish(target, existing, meta, [folder / target.name], notes, folder, True)
    if not targets.present(target):
        raise ValueError("release not visible after publication")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--publish", action="store_true")
    args = parser.parse_args()
    release(Target.decode(json.loads(os.environ["COREML_TARGET"])), Path("dist"), args.publish)
