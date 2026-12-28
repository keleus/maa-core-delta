"""Build a delta against the installed macOS runtime, preserving the exact upstream ZIP."""
import hashlib
import json
from pathlib import Path
import shutil
import stat
import struct
import subprocess
import tempfile
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

BLOCK = 4096
MAX_FILES = 100_000
MAX_EXPANDED = 2 << 30
MAX_MEMBER = 128 << 20
MAX_MANIFEST = 16 << 20


def sha256(path):
    with path.open("rb") as stream:
        return "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest()


def members(archive):
    """Use the same subset and filename encoding as MaaMac's runtime installer."""
    entries = {}
    remaining = MAX_EXPANDED
    if len(archive.infolist()) > MAX_FILES:
        raise ValueError("too many ZIP entries")
    for item in sorted(archive.infolist(), key=lambda i: i.header_offset):
        if item.is_dir() or stat.S_ISLNK(item.external_attr >> 16):
            continue
        name = item.orig_filename
        if not item.flag_bits & 0x800:
            name = name.encode("cp437").decode("utf-8")
        parts = name.split("/")
        if any(c in name for c in "\0\\\r\n") or any(p in ("", ".", "..") for p in parts):
            raise ValueError("unsafe upstream entry")
        if not ((len(parts) > 2 and parts[1] == "resource")
                or (len(parts) == 2 and parts[1].endswith(".dylib"))):
            continue
        key = "/".join(parts[1:])
        remaining -= item.file_size
        if key in entries or remaining < 0:
            raise ValueError("duplicate or oversized runtime entry")
        entries[key] = item
    if not {"libMaaCore.dylib", "resource/version.json"} <= entries.keys():
        raise ValueError("not a macOS MaaCore runtime")
    return entries


def data_start(stream, item):
    stream.seek(item.header_offset)
    header = stream.read(30)
    if not header.startswith(b"PK\x03\x04"):
        raise ValueError("invalid ZIP local header")
    name, extra = struct.unpack_from("<HH", header, 26)
    return item.header_offset + 30 + name + extra


def reusable(old, new, before, after):
    # Sparse changes are common in otherwise identical re-signed dylibs.
    if not 0 < after.file_size <= MAX_MEMBER or before.file_size != after.file_size:
        return None
    a, b = old.read(before), new.read(after)
    if a == b:
        return [], b""
    indexes = []
    payload = bytearray()
    for i in range(0, len(b), BLOCK):
        if a[i:i + BLOCK] != b[i:i + BLOCK]:
            indexes.append(i // BLOCK)
            payload.extend(b[i:i + BLOCK])
            if len(payload) >= after.compress_size // 2:
                return None
    return indexes, payload


def entry(name):
    info = ZipInfo(name)
    info.compress_type = ZIP_DEFLATED
    return info


def copy_exact(src, dst, size):
    if size < 0:
        raise ValueError("overlapping payloads")
    while size:
        data = src.read(min(size, 1 << 20))
        if not data:
            raise ValueError("truncated payload")
        dst.write(data)
        size -= len(data)


def build(old_path, new_path, patch, source, target, *, inner=None, prefix=0):
    """Keep ZIP headers, directories, symlinks and changed members verbatim."""
    # A stored Actions artifact wraps the runtime ZIP. Offsets and literals
    # must refer to the outer file covered by the official SHA-256.
    files = []
    blocks = bytearray()
    with (ZipFile(old_path) as old, ZipFile(inner or new_path) as new, new_path.open("rb") as raw,
          ZipFile(patch, "w") as out, out.open(entry("literals"), "w") as literals):
        base = members(old)
        cursor = 0
        for name, item in members(new).items():
            if name not in base or not item.compress_size:
                continue
            reused = reusable(old, new, base[name], item)
            if reused is None:
                continue
            indexes, edits = reused
            offset = prefix + data_start(new.fp, item)
            raw.seek(cursor)
            copy_exact(raw, literals, offset - cursor)
            cursor = offset + item.compress_size
            blocks.extend(edits)
            files.append([name, offset, item.compress_size, item.file_size, indexes])
        raw.seek(cursor)
        shutil.copyfileobj(raw, literals)
    manifest = {"format": 1, "from": source, "to": target,
                "size": new_path.stat().st_size, "digest": sha256(new_path), "files": files}
    data = json.dumps(manifest, ensure_ascii=False, separators=(",", ":")).encode()
    if len(data) > MAX_MANIFEST:
        raise ValueError("delta manifest too large")
    with ZipFile(patch, "a") as out:
        out.writestr(entry("blocks"), blocks)
        out.writestr(entry("manifest.json"), data)


def verify(old_path, patch, expected_size, expected_digest):
    """Rebuild from the base + patch alone, using Info-ZIP as on macOS."""
    with (tempfile.TemporaryDirectory(dir=patch.parent) as work,
          ZipFile(old_path) as old, ZipFile(patch) as delta):
        folder = Path(work)
        meta = json.loads(delta.read("manifest.json"))
        if (meta["format"], meta["size"], meta["digest"]) != (1, expected_size, expected_digest):
            raise ValueError("wrong delta target")
        base = members(old)
        names = []
        with delta.open("blocks") as blocks:
            for i, (path, _, _, size, indexes) in enumerate(meta["files"]):
                original = bytearray(old.read(base[path]))
                if len(original) != size:
                    raise ValueError("wrong file size")
                for index in indexes:
                    start = index * BLOCK
                    original[start:start + BLOCK] = blocks.read(min(BLOCK, size - start))
                name = str(i)
                (folder / name).write_bytes(original)
                names.append(name)
            if blocks.read(1):
                raise ValueError("unexpected block data")
        if not names:
            raise ValueError("no reusable files")
        subprocess.run(["/usr/bin/zip", "-q", "-9", "-X", "-nw", "reuse.zip", "-@"],
                       cwd=folder, input=("\n".join(names) + "\n").encode(), check=True)
        result = folder / "result.zip"
        with (ZipFile(folder / "reuse.zip") as encoded, (folder / "reuse.zip").open("rb") as raw,
              delta.open("literals") as literals, result.open("wb") as output):
            for i, (_, offset, length, _, _) in enumerate(meta["files"]):
                copy_exact(literals, output, offset - output.tell())
                item = encoded.getinfo(str(i))
                if item.compress_size != length:
                    raise ValueError(f"cannot reproduce compressed member {i}")
                raw.seek(data_start(raw, item))
                copy_exact(raw, output, length)
            shutil.copyfileobj(literals, output)
        if result.stat().st_size != expected_size or sha256(result) != expected_digest:
            raise ValueError("reconstructed ZIP does not match the official release")
