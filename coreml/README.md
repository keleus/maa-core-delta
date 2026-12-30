# Apple Silicon 五模型加速组件 r3

[调度工作流](../.github/workflows/coreml.yml)使用 [Alpha 选择规则](../alpha.py)核对上游仓库、工作流、分支、提交和附件。每份组件只对应一个官方 macOS 通用版 Alpha。标签为 `coreml-r3-alpha-<构建号>-<附件 ID>`。MaaMyGO 保留原安装，将加速副本记录为 `+mygo.coreml.3`。MaaCore 本身返回原版本。

## Ubuntu 构建和审核

1. [选择目标](r3/plan.py)直接查询上游最新成功的 dev-v2 推送，不依赖旧的原生包或增量镜像。已发布的目标会跳过。手动运行且关闭 publish 时可重新验证。
2. [打包](r3/package.py)优先通过 Actions API 下载官方 ZIP，备用地址为 nightly.link。检查外层大小和 SHA-256、内层版本、四个动态库的架构，记录通用库和原始权重的摘要。对技能、朝向、血条、文字检测、文字识别的原图和转换图做 CPU 推理，固定输入和输出形状。血条使用 FP16，朝向在适配层恢复 LogSoftmax。
3. Ubuntu 24.04 用锁定的 Zig 和 ONNX Runtime 头文件交叉编译 [arm64 适配层](r3/adapter.c)，从锁定的 macOS arm64 wheel 提取带 Core ML 的 ORT。组件 ZIP 只有两份动态库、五份 ONNX 图和四份许可及来源文件。没有 MaaCore 二进制、游戏资源底包、Python 或 Apple SDK。
4. [独立审核任务](../.github/workflows/coreml-build.yml)在另一台 Ubuntu 上从头构建，逐字节核对 ZIP 和清单。分支运行只保存七天测试附件。仅 main 的[发布任务](r3/publish_addon.py)有写权限，复核审核摘要、目标和最新上游，在草稿中核验两份附件后发布预发布版。已有公开版本不会被替换。
5. Ubuntu 无法执行 Core ML。用户端在安装时由独立进程执行五个图并缓存，全部成功才提交安装。升级依赖版本或图结构时应先在 Apple Silicon 上执行 MaaMyGO 的离线回放。当前 ORT 版本限定为 1.29.0，最低部署目标为 macOS 14。

## 客户端运行和回退

只通过匹配版本的 MaaMyGO 安装。加速副本里的官方 ORT 改名为 `stock-ort.dylib`，原名由适配层使用。所有对外 ORT 对象仍归官方库管理，私有运行库只共享 CPU 张量缓冲区。资源更新后按实际加载的权重 SHA-256 匹配。尺寸不支持、权重不符、单个模型运行失败或临界分类需复核时，交回原库处理。可设置 `MAA_MYGO_DISABLE_COREML=1` 暂停加速，或在客户端切回官方核心。

历史 r1、r2 原生构建脚本和回放记录保留供审查。r3 沿用官方 MaaCore 接口，不附加原生版内存 OCR 接口。若要为同一官方附件更换已发布的组件，需同步增加打包器和客户端修订号。
