# MaaCore macOS Alpha 增量补丁和 Apple Silicon 加速包

本仓库为 [MaaMyGO](https://github.com/keleus/maa-mygo) 提供非官方分发。**只自动跟随 [MaaAssistantArknights](https://github.com/MaaAssistantArknights/MaaAssistantArknights) 的 `dev-v2` Alpha 构建**。定时同步生成通用版增量补丁和清单，随后独立构建 Apple Silicon 加速包。历史稳定版和公测版保留下载，今后的稳定版和公测版请使用[上游发布页](https://github.com/MaaAssistantArknights/MaaAssistantArknights/releases)。

[全部发布](https://github.com/keleus/maa-core-delta/releases) · [Alpha 同步记录](https://github.com/keleus/maa-core-delta/actions/workflows/alpha.yml) · [加速包构建记录](https://github.com/keleus/maa-core-delta/actions/workflows/coreml.yml)

## 如何下载

- **Alpha 通用版**由客户端获取官方 Actions 附件。已有兼容版本时可以用 `alpha-<构建号>-<附件 ID>` 下的补丁还原官方 ZIP。请勿将补丁直接解压到运行目录。
- **Apple Silicon 加速包**使用独立预发布标签 `coreml-r3-alpha-<构建号>-<附件 ID>`，内含 arm64 组件 ZIP 和清单，须与对应官方 Alpha 配合使用。
- **历史稳定版、公测版**的通用 ZIP、直达补丁、加速包和清单保持原样。本站的 `releases/latest` 指向历史稳定版，不用于发现最新 Alpha 或上游稳定版。

## Apple Silicon 加速包

这是配合官方 MaaCore 的非官方加速组件，供明确选择它的 macOS 14+ arm64 客户端使用。版本以 `coreml-r3-` 开头，ZIP 以 `-macos-arm64.zip` 结尾。新的加速包均标为预发布。通用版更新器继续使用原有渠道。请勿把加速包当作官方完整包或增量补丁覆盖安装。

- 两台 Ubuntu 运行器独立交叉编译适配层并转换五个模型，逐字节比较结果。客户端保留官方核心，首次安装时在 Mac 上编译并验证五个图。
- 技能就绪、部署方向和干员血条使用 Core ML。计算单元由系统调度，首次加载有额外成本。适配尺寸的文字检测和识别使用 FP32 Core ML。保留原字典和后处理。用户无需安装 Python、Git 或 Xcode。
- 保留原始 ONNX。模型缺失、加载失败、资源层替换权重时，受影响的模型回退到 MaaCore 原有推理路径。运行前设置 `MAA_MYGO_DISABLE_COREML=1` 可全局关闭。还原通用版请切回同渠道原始运行库，保留其完整资源。
- 这是 ad-hoc 签名的开发构建，未经 Developer ID 签名和公证。独立清单记录原始附件、源码提交、包摘要、模型指纹及逐文件摘要。校验时请使用对应加速版 Release 上 ZIP 的 SHA-256。

[自动构建记录](https://github.com/keleus/maa-core-delta/actions/workflows/coreml.yml) · [兼容性、验证及维护说明](coreml/README.md)

## Alpha 内测版

[MaaMyGO v0.4.3](https://github.com/keleus/maa-mygo) 起可从本仓库获取 Alpha 直达补丁。[Alpha 工作流](.github/workflows/alpha.yml) 按计划每 20 分钟检查上游 `dev-v2` 分支最近成功的官方推送构建，为最新构建尝试从前两个有 macOS 附件的构建生成补丁。只发布能节省至少 10% 的补丁和清单，以 `alpha-<构建号>-<附件 ID>` 标记为预发布版，不改变最新稳定版。

Alpha 不在此镜像完整包。清单中的 `full` 描述通过 nightly.link 获取的官方 Actions 附件，`name` 是本地保存名。内层运行库 ZIP 以原样存储在外层 ZIP 中，补丁中的偏移针对整个外层附件。发布前和客户端安装前均按 GitHub 官方附件的大小和 SHA-256 验证还原结果。无匹配补丁、发布滞后或还原失败时，客户端直接下载官方附件。相同构建无需重复下载。

## 触发方式和历史版本

只有 [Alpha 工作流](.github/workflows/alpha.yml) 配置了定时检查。GitHub 可能延迟运行。已发布的 Alpha 在校验通过后跳过下载和构建。没有独立游戏资源热更新订阅。

稳定版和公测版的[通用镜像工作流](.github/workflows/runtime.yml)已改为仅手动运行，默认只验证。只有从 `main` 明确勾选 `publish` 才会执行通用镜像发布，不会触发加速包构建。历史加速包的脚本和补丁可从相应 ZIP 内的 `SOURCE.md` 或 [首次发布源码](https://github.com/keleus/maa-core-delta/tree/11ea42837200ff4dfaa7f7d76420bf54d0b87a23/coreml) 查询。

本地验证需要 Python 3.11+、Info-ZIP 3.0、curl 和已登录的 GitHub CLI。以下命令不会上传文件。

```sh
python3 -B -m unittest -bv test_alpha test_delta coreml.checks_test
python3 -Bu alpha.py
python3 -Bu -m coreml.targets
```

## 补丁格式 v1

补丁是包含三个条目的 ZIP。内部 `manifest.json` 绑定来源版本、目标版本、目标 ZIP 大小和摘要。每条 `files` 记录依次为已安装文件的相对路径、在目标 ZIP 中的压缩数据偏移、压缩长度、原始长度、要替换的 4 KiB 块序号列表。文件按目标偏移递增，块按序号递增，最后一块可能不足 4 KiB。

`blocks` 按清单顺序提供替换字节。安装器仅读取旧版核心目录里的普通文件，在临时目录合成副本，用 Info-ZIP 的 `-9 -X` 重压。每个压缩数据段之间的原始 ZIP 字节取自 `literals`，包括新增文件、无法复用的内容和中央目录。删除的文件不会进入新版。最终结果必须逐字节还原官方 ZIP，重压不兼容或本地文件损坏时应回退到完整包。

脚本采用 [AGPL-3.0-only](LICENSE)。官方运行库和资源沿用各自许可。发布说明提供对应版本的源码、许可和用户协议链接。使用前请阅读 [MAA 用户协议](https://github.com/MaaAssistantArknights/MaaAssistantArknights/blob/dev-v2/terms-of-service.md)。
