# MaaCore macOS 完整包与增量补丁

为 [MaaMyGO](https://github.com/keleus/maa-mygo) 提供的非官方分发仓库。通用镜像和增量补丁对应 [MaaAssistantArknights](https://github.com/MaaAssistantArknights/MaaAssistantArknights) 的原始构建。另有独立发布的 [Apple Silicon 加速包](#apple-silicon-加速包)。本仓库不发布 MaaMyGO 应用或独立的游戏资源热更新。

[最新稳定版](https://github.com/keleus/maa-core-delta/releases/latest) · [全部版本与公测版](https://github.com/keleus/maa-core-delta/releases)

## 如何下载

- **稳定版或公测版首次安装或缺少核心**时使用 `MAA-<版本>-macos-runtime-universal.zip`。文件名、文件大小和 SHA-256 都与官方 GitHub Release 一致。
- **已有旧版**时，由支持增量的 MaaMyGO 选择 `MaaCore-<旧版>-to-<新版>-macos-universal.delta.zip`。仅支持列出的直达路径。请勿将补丁解压到运行目录。
- 每个版本的 `manifest.json` 列出完整包、来源、补丁基线和 SHA-256。安装前应独立核对[官方发布](https://github.com/MaaAssistantArknights/MaaAssistantArknights/releases)的完整包大小和 SHA-256。

## Apple Silicon 加速包

这是独立的非官方 MaaCore 运行库，供明确选择它的 macOS 14+ arm64 客户端使用。版本以 `coreml-r1-` 开头，ZIP 以 `-macos-arm64.zip` 结尾。上游即使是稳定版，加速包也标为预发布，不会更改 `releases/latest`。通用版更新器继续使用原有渠道。请勿把加速包当作官方完整包或增量补丁覆盖安装。

- 技能就绪、部署方向和干员血条使用 Core ML。计算单元由系统调度，首次加载有额外成本。文字识别沿用原版模型，支持客户端在内存中直接提交图片。
- 保留原始 ONNX。模型缺失、加载失败、资源层替换权重时，受影响的模型回退到 MaaCore 原有推理路径。运行前设置 `MAA_MYGO_DISABLE_COREML=1` 可全局关闭。还原通用版请切回同渠道原始运行库，保留其完整资源。
- 这是 ad-hoc 签名的开发构建，未经 Developer ID 签名和公证。独立清单记录原始附件、源码提交、包摘要、模型指纹及验证结果。校验时请使用对应加速版 Release 上 ZIP 的 SHA-256。

[自动构建记录](https://github.com/keleus/maa-core-delta/actions/workflows/coreml.yml) · [兼容性、验证及维护说明](coreml/README.md)

## Alpha 内测版

[MaaMyGO v0.4.3](https://github.com/keleus/maa-mygo) 起可从本仓库获取 Alpha 直达补丁。[Alpha 工作流](.github/workflows/alpha.yml) 每 20 分钟检查上游 `dev-v2` 分支最近成功的官方推送构建，为最新构建尝试从前两个有 macOS 附件的构建生成补丁。只发布能节省至少 10% 的补丁和清单，以 `alpha-<构建号>-<附件 ID>` 标记为预发布版，不改变最新稳定版。

Alpha 不在此镜像完整包。清单中的 `full` 描述通过 nightly.link 获取的官方 Actions 附件，`name` 是本地保存名。内层运行库 ZIP 以原样存储在外层 ZIP 中，补丁中的偏移针对整个外层附件。发布前和客户端安装前均按 GitHub 官方附件的大小和 SHA-256 验证还原结果。无匹配补丁、发布滞后或还原失败时，客户端直接下载官方附件。相同构建无需重复下载。

## 稳定版与公测版发布流程

[GitHub Actions](.github/workflows/runtime.yml) 每 3 小时检查一次上游。稳定版取官方 latest，公测版取最近 30 个 Release 中版本号高于稳定版的最新 beta 或 rc。内测构建由独立工作流处理。已发布的版本仅核对元数据，跳过归档下载。上游同名 ZIP 摘要变化会停止发布，留给维护者检查。

稳定版支持从前两个稳定版和同版本最后一个预览版升级。公测版支持从当前稳定版和同版本上一轮预览版升级。节省不足 10% 的补丁不发布。工作流校验上游下载，逐个还原补丁并核对官方文件摘要，再上传草稿。GitHub 返回的大小和摘要全部一致后才公开。中断的草稿可重试，已有公开文件不会被覆盖。

计划时间为北京时间每天 02:17、05:17、08:17、11:17、14:17、17:17、20:17、23:17。GitHub 可能延迟运行。公开仓库连续 60 天没有活动时，计划可能被停用。可在 [Actions 页面](https://github.com/keleus/maa-core-delta/actions/workflows/runtime.yml)检查并重新启用。详见 [GitHub 的定时触发说明](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)。

可以在 Actions 中手动运行。默认只验证，勾选 `publish` 才会发布。仓库内置的 `GITHUB_TOKEN` 只需本仓库的 `contents: write`。本地验证需要 Python 3.11+、Info-ZIP 3.0、curl 和已登录的 GitHub CLI。

```sh
python3 -B -m unittest -bv
python3 -Bu publish.py
python3 -Bu alpha.py
```

## 补丁格式 v1

补丁是包含三个条目的 ZIP。内部 `manifest.json` 绑定来源版本、目标版本、目标 ZIP 大小和摘要。每条 `files` 记录依次为已安装文件的相对路径、在目标 ZIP 中的压缩数据偏移、压缩长度、原始长度、要替换的 4 KiB 块序号列表。文件按目标偏移递增，块按序号递增，最后一块可能不足 4 KiB。

`blocks` 按清单顺序提供替换字节。安装器仅读取旧版核心目录里的普通文件，在临时目录合成副本，用 Info-ZIP 的 `-9 -X` 重压。每个压缩数据段之间的原始 ZIP 字节取自 `literals`，包括新增文件、无法复用的内容和中央目录。删除的文件不会进入新版。最终结果必须逐字节还原官方 ZIP，重压不兼容或本地文件损坏时应回退到完整包。

脚本采用 [AGPL-3.0-only](LICENSE)。官方运行库和资源沿用各自许可。发布说明提供对应版本的源码、许可和用户协议链接。使用前请阅读 [MAA 用户协议](https://github.com/MaaAssistantArknights/MaaAssistantArknights/blob/dev-v2/terms-of-service.md)。
