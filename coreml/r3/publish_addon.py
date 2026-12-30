"""Only the main-branch publisher receives write access. Never execute an asset."""
import json
import os
from pathlib import Path
import alpha
import delta
import publish
from .. import build, release, targets


def main():
    if not release.authorized(os.environ):
        raise ValueError("requires the authorized main workflow")
    target = targets.Target.decode(json.loads(os.environ["COREML_TARGET"]))
    folder = Path("dist")
    note, archive = folder / "manifest.json", folder / target.name
    if (delta.sha256(note) != os.environ["AUDITED_MANIFEST"] or
            {note, archive} != set(folder.iterdir()) or note.is_symlink() or archive.is_symlink()):
        raise ValueError("unreviewed manifest")
    meta = json.loads(note.read_bytes())
    if (meta["builder"] != build.builder() or meta["target"] != target.encode() or
            meta["full"] != dict(name=target.name, size=archive.stat().st_size, digest=delta.sha256(archive))):
        raise ValueError("unreviewed package")
    if targets.present(target):
        return
    if alpha.latest()[0] != target.runtime:
        raise ValueError("Alpha has changed, rerun for the latest build")
    old = publish.get_release(target.tag)
    notes = [
        f"非官方 Apple Silicon 五模型加速组件 · {meta['official_version']} · 仅用于对应的官方 Alpha。",
        "Ubuntu 构建并独立复建。客户端在 Mac 上编译并验证模型。请通过 MaaMyGO 安装，切勿直接覆盖官方运行库。",
        f"[适配层源码](https://github.com/{publish.REPO}/tree/{meta['builder']['commit']}/coreml/r3) · "
        f"[上游源码](https://github.com/{publish.UPSTREAM}/tree/{target.commit}) · "
        f"[上游许可](https://github.com/{publish.UPSTREAM}/blob/{target.commit}/LICENSE)",
        f"SHA-256 `{meta['full']['digest'][7:]}`",
    ]
    if old and (old.get("target_commitish") != meta["builder"]["commit"] or
                old.get("body", "").replace("\r\n", "\n") != "\n\n".join(notes)):
        raise ValueError("draft from another build")
    publish.finish(target, old, meta, [archive], notes, folder, True)


if __name__ == "__main__":
    main()
