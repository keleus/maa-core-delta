# Apple Silicon Alpha 加速运行库

[版本选择](targets.py)与通用版补丁共用 [Alpha 选择规则](../alpha.py)。只接受上游仓库 `dev-v2` 的成功推送构建、对应的 `ci.yml` 和 macOS 附件，且本仓库必须已有匹配的 Alpha 增量清单。历史稳定版和公测版保留，[原构建脚本](https://github.com/keleus/maa-core-delta/tree/11ea42837200ff4dfaa7f7d76420bf54d0b87a23/coreml)可按提交查阅。

五模型包使用 `coreml-r2-alpha-<构建号>-<附件 ID>`，运行库版本追加 `+mygo.coreml.2`。历史三模型包保留原 r1 标签。上游内部版本可以包含 `beta`，渠道由官方 Actions 运行和附件 ID 确定。请用独立安装目录保留通用版。加速包提供完整 ZIP 和 `manifest.json`，不使用通用版差分文件。ZIP 包含 arm64 动态库、`resource/`、`LICENSE`、第三方声明和指向具体提交的 `SOURCE.md`。用户设备不需要安装 Python、Git、Xcode 或命令行工具。

## 触发和验证

- [调度工作流](../.github/workflows/coreml.yml)在本仓库的 Alpha 定时同步成功后检查最新目标。没有新版本时只核对元数据和清单，不启动模型预检或打包。手动运行的通用镜像任务不会触发此流程。
- 相关代码推送到 `ci/coreml-arm64` 只验证缺少的 Alpha。合入 `main` 时可发布缺少的 Alpha。任何路径都不会替换已公开文件。
- 在 [Actions](https://github.com/keleus/maa-core-delta/actions/workflows/coreml.yml) 选择 **Run workflow** 可重验当前 Alpha，包括已公开的版本。默认只验证，临时产物保留 3 天。若最新镜像仍在同步，手动验证会从最近五次成功的上游构建中选择最近一个已核验的镜像。自动任务与正式发布仍只跟随最新 Alpha。在 `main` 勾选 `publish` 时只发布缺少的版本。
- 使用 Python 3.11+ 和已登录的 GitHub CLI 可以在本地查看候选。下列命令都不会上传文件。

```sh
python3 -B -m unittest -bv test_alpha test_delta coreml.checks_test
python3 -Bu -m coreml.targets
```

## 仅使用 Ubuntu

定时同步、推送和手动运行都只使用 Ubuntu。工作流只复用已经通过原生回放的五模型 r2 包，无法生成首份原生包。找不到匹配的基线或原生输入变化时，任务摘要会说明已跳过打包和发布。通用版更新照常进行。

[复用逻辑](reuse.py)在最近 100 条发布中查找上一个 r2 包，核对 Actions 发布者、构建提交、附件大小与 SHA-256。通过 `replay_from` 直接定位实际在 Mac 上回放过的原始包。不会从另一个重打包版本逐次修改动态库。来源或摘要异常时停止发布。

- [输入摘要](baseline.py) `native_inputs` 包括上游 MaaCore 源码树、头文件、构建配置、第三方依赖、补丁和转换脚本、回放代码与样本、官方 arm64 依赖切片、ONNX、OCR 字典及配置和识别样本。独立的任务、关卡和活动资源可随官方包更新。
- 输入一致时，Ubuntu 从本次官方 ZIP 提取游戏资源及依赖切片，从原生包复用五份编译模型和两份动态库。只更新两个库中预留的定长版本字段，使用按 SHA-256 锁定的 `rcodesign` 重新做 ad-hoc 签名。独立 Ubuntu 任务从原生包重做签名，对比完整动态库字节，并执行发布前审核。
- 清单的 `checks` 是 `replay_from` 指定的 Mac 回放记录。资源更新包不会在 Ubuntu 执行 Core ML。客户端安装前仍会实际加载本次核心与资源并核对版本。

## 权重预检与发布审核

1. [Ubuntu 预检](preflight.py)读取同一提交的五个 ONNX 文件，检查 MaaUtils、MaaDeps 和补丁上下文。用[固定依赖](requirements-linux.txt)对原始图及变换后的图分别执行 CPU 推理，检查输入输出、有限值和分类器结果。方向模型去掉的 LogSoftmax 在比对时补回，血条模型执行 FP16 图变换。重打包前核对官方底包中五份原始文件的 SHA-256。
2. [Linux 校验](release.py)再次核对上游和当前运行身份，逐文件比较官方资源和依赖切片，核对模型文件及 ZIP 摘要。发布端不执行 Mac 产物。只有主分支的发布任务持有写权限。通过草稿 ID 上传并校验，预发布固定关闭 latest。中断时优先在原运行中单独重试失败任务，以便复用同一产物。遇到已公开版本、异源草稿或摘要不匹配时不会覆盖。

## 原生组件来源

保留[原生构建脚本](build.py)、[模型转换脚本](models.py)及[回放代码](check.py)供审查原生包来源。Ubuntu 工作流不执行这些脚本中的原生构建、模型转换或回放步骤。独立的[签名测试](../.github/workflows/coreml-signing-test.yml)在 Ubuntu 上只交叉编译版本字段测试库，产物不能作为运行库安装。

## 升级和回退

上游发布新 Alpha 时沿用当前构建修订号。需要为已发布的同一个上游版本更换补丁、模型转换或工具链时，增加 [targets.py](targets.py) 中的 `REVISION`，同时调整测试和示例。保留历史预发布及原始镜像。需要暂时停发时只禁用 **MaaCore Apple Silicon** 工作流。

权重更新进入新 Alpha 附件时会执行预检，未找到兼容原生包时跳过加速包。若只通过资源热更新覆盖，现有安装会对受影响的模型使用原版推理，直至匹配的新加速包就绪。若模型接口、补丁上下文或依赖不兼容，停止该次加速包发布，通用版补丁独立可用。需审查变动后更新对应的模型约束、依赖锁或补丁。

运行时可在启动 MaaCore 前设置 `MAA_MYGO_DISABLE_COREML=1`，也可将客户端切回官方通用版。每个模型首次加载时都检查实际生效的 ONNX 路径和编译文件。出现不匹配时仅停用该模型的 Core ML 路径。技能分数接近或未被抑制的血条分数接近阈值时，回到原模型复核。原有 C 接口保留，新增 `MaaMyGOFrameOcrV1` 为可选的空闲句柄内存识字接口。实验探针要求独立测试目录及标记。
