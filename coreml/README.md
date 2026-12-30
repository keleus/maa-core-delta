# Apple Silicon 加速运行库

[版本选择](targets.py)跟随已有的稳定、公测和 Alpha 渠道。原始镜像继续独立运行。上游版本先有对应镜像，加速包才会进入构建。稳定版和公测版以官方 Release 的标签、提交和官方通用包摘要为准。Alpha 要求同一官方仓库的 `dev-v2` 推送、成功的 `ci.yml` 运行和对应的 macOS 附件。下载的外层 ZIP 也要与官方 Actions 摘要一致。

| 上游渠道 | 加速包标签示例 |
| --- | --- |
| 稳定 | `coreml-r1-v6.23.5` |
| 公测 | `coreml-r1-v6.24.0-beta.1` |
| Alpha | `coreml-r1-alpha-19806-18060138559` |

运行库按上游版本加构建元数据，例如 `v6.23.5+mygo.coreml.1`。请通过自己的安装清单和独立版本目录选择它，保留原有通用版以便切回。加速版本使用独立的完整 ZIP 和 `manifest.json`，不使用通用版差分文件。ZIP 的顶层目录包含 arm64 动态库、`resource/`、`LICENSE`、第三方声明和指向具体提交的 `SOURCE.md`。不需要在用户设备安装 Python。

## 自动同步和手动验证

- [调度工作流](../.github/workflows/coreml.yml)在仓库内的既有定时镜像工作流成功后检查对应渠道。上游未变时只查元数据，已有加速版须与原始附件、源码和公开 ZIP 的大小及摘要一致。无需额外的定时器。
- 改动加速代码时，推送至 `ci/coreml-arm64` 可以只验证新目标。合入 `main` 会检查全部渠道并发布缺少的加速版。每个目标在独立的[构建与核验工作流](../.github/workflows/coreml-build.yml)中运行。一个渠道失败时，其余渠道仍可完成。
- 在 [Actions](https://github.com/keleus/maa-core-delta/actions/workflows/coreml.yml) 选择 **Run workflow** 可指定渠道。默认重验当前版本，包括已发布版本。临时产物保留 3 天。在 `main` 勾选 `publish` 时只发布新版本。
- 通过 GitHub CLI 在本地查看候选，需 Python 3.11+ 和已登录的 `gh`。下面的命令都不会上传文件。

```sh
python3 -B -m unittest -bv coreml.checks_test
COREML_CHANNEL=all python3 -Bu -m coreml.targets
```

## 构建与验收

1. Mac 任务只有读取权限，按确切 SHA 取 MaaCore 源码，核对 MaaUtils 子模块提交、MaaDeps 版本和两个下载文件的 SHA-256。补丁禁用模糊匹配。上游依赖或接口变化导致检查失败时，先审查变动，再更新 [build.py](build.py) 和相应补丁。原始镜像仍可用。
2. [转换脚本](models.py)仅在构建期使用固定版本的 Python 工具。技能和朝向采用 NeuralNetwork，朝向末尾的 LogSoftmax 在原生代码中还原。血条用 MLProgram 和半精度内部张量。每个模型按 ONNX 权重、转换代码、依赖锁、架构、系统和 SDK 版本单独缓存。命中时重新校验缓存文件，构建时把原始权重及编译后文件的指纹写入动态库。
3. 只重编 MaaCore 和 MaaUtils，其他依赖取原版 arm64 部分。对打包再解压的库核对架构、签名、依赖和实际版本。上游 v6.23.5 的可选 MaaFramework ADB 插件依赖外部 `libMaaControlUnit.dylib`，与原版一样不会额外打包该组件。
4. [离线回放](check.py)使用 [6 张带摘要的公开战斗样本](samples.json)和合成宿舍时钟，不连接设备。独立进程验证原生 ONNX、Core ML、单模型资源覆盖和全部模型缺失。检查分类结果、血条框重合度、三种内存图像格式和异常输入。计数器可发现静默回退。实际运行使用 CPU 和 Neural Engine 组合，CI 通过只说明 Core ML 接口确实被调用，不能证明特定硬件上的神经网络引擎占用率或整局加速幅度。
5. [Linux 校验](release.py)再次核对上游和当前运行身份，逐文件比较官方资源和依赖切片，核对模型文件及 ZIP 摘要。发布端不执行 Mac 产物。只有主分支的发布任务持有写权限。通过草稿 ID 上传并校验，预发布固定关闭 latest。中断时优先在原运行中单独重试失败任务，以便复用同一产物。遇到已公开版本、异源草稿或摘要不匹配时不会覆盖。

## 升级和回退

上游发新版本时沿用当前构建修订号。需要为已发布的同一个上游版本更换补丁、模型转换或工具链时，增加 [targets.py](targets.py) 中的 `REVISION`，同时调整测试和示例。保留历史预发布及原始镜像。需要暂时停发时只禁用 **MaaCore Apple Silicon** 工作流。

运行时可在启动 MaaCore 前设置 `MAA_MYGO_DISABLE_COREML=1`，也可将客户端切回官方通用版。每个模型首次加载时都检查实际生效的 ONNX 路径和编译文件。出现不匹配时仅停用该模型的 Core ML 路径。技能分数接近或未被抑制的血条分数接近阈值时，回到原模型复核。原有 C 接口保留，新增 `MaaMyGOFrameOcrV1` 为可选的空闲句柄内存识字接口。实验探针要求独立测试目录及标记。
