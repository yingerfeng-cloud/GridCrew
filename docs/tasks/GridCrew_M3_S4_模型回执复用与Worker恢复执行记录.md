# M3 S4 模型回执复用与 Worker 恢复执行记录

日期：2026-10-15；输入提交 `4e4d4e9`。原计划继续实际 Task 分支，先处理上一轮明确遗留的“重建凭据 inventory 后，已有模型响应无法复用”问题。本轮修复恢复读路径并验证原生 Worker 替换；没有修改 Task Workflow 或声称 M3 闭环完成。前端、预览后台与 Docker 仍暂缓。

## 修改行为

`SqlModelCallAuthority` 新增内部 `reuse` 阶段：继续重验真实操作、当前 Task/Release、执行主体与范围、固定模型策略/Token/输出契约、原生当前运行和逐原件读取/外发权限；只对原请求完全一致且已经 sending/unknown/received 的持久调用返回读权限。该权限的 verified_targets 为空，不代表任何新发送授权，也不能给注册/领取中的未发送请求使用。

原 Journal 注册已有调用、Invocation 检查已有结果时选择这一恢复读入口；新注册、claim、send 和 retry 仍走原来的实际目标/凭据/报价门禁。sending/unknown 只保留对账状态，不重新发送。received 继续回读原观察字节、回执、摘要与矛盾检查；决策继续核对原输入、原响应和当前权限，没有信任存储中的“成功”布尔值。

原请求准备器对已发送调用，重新核对当前 Task/原生执行/身份/输入、固定消息 SHA、原准备文档及实际已发送资金链后，返回原 reservation。它不替换原报价、不重写准备、不按新凭据重计数或重复预留；允许读取仍 held/pending 或已经 settled 的原资金事实。已释放、未发送、缺失、改绑或改金额的资金不能使用这一路径。未发送请求仍需要启用的受控配置与原精确目标/报价证明。

这解决同一当前运行/输入/步骤/原截止时间内的响应恢复。截止后、已取消、输入改变或代际变化不能借此执行旧决策；长期停机对账与完整任务续办仍需后续整体验证。

## 软件及原生验证

新增 **28 项软件测试**：恢复读授权 9、准备/资金恢复 16、实际 Gateway/图组合 3。最终后端软件 **1993 passed / 269 deselected**，33.94 秒，0 skip；一个 Starlette 既有弃用提示保持。269 个排除项中的新增原生专项另跑通过，其余 268 个完整环境用例未在本轮运行。

新增原生专项 **1 passed / 3 deselected**，11.04 秒。实际启动 Temporal Server **1.31.2**，在独立命名空间、SDK 选择的本机端口与本次临时目录内的 Temporal SQLite 上注册真实 Workflow/CognitiveActivities/StateGraph：

1. 第一个 Activity 已保存响应后注入基础设施失败，随后实际关闭原两个 SDK Worker。
2. 新建 Workflow/Activity Worker 和 Gateway/Journal/Authority 服务实例。新的 inventory 不含模型 Key，调用开关关闭，绑定 ID 与原发送不同。
3. 原生 attempt 2 通过原有严格 Query/Describe、当前权限和原件核验，复用原响应并产生决策证据。原生尝试为 1、2；模型 HTTP 替身 POST 总数 1，持久发送尝试总数 1，新 Gateway 的发送端口 0 次调用。
4. 严格 Replay 不增加 HTTP、回执或证据。SDK 上下文结束后关闭本轮完整服务；精确工具进程前缀盘点无遗留 PID。首次沙箱盘点因不能访问 sysmon 失败，随后仅提升只读精确前缀查询通过，未清理任何共享资源。

真实的是本地 Temporal 服务/API、SDK Worker 关闭/替换、图、Journal、协议和证据组合；业务 SQL、IAM 资格、资金、分词、部分服务及 HTTP 提供方仍是明确替身。它不是 PostgreSQL、真实提供方、真实费用、实际 GridCrew Task 或进程/灾备恢复验收。

mypy **592** 源文件、Ruff 和 **594** 文件格式通过；持久化包离线构建成功，五个生产模块与 wheel 字节一致。`uv.lock`、依赖声明、OpenAPI/TypeScript、M2 Task Workflow 和所有已发布迁移均未改动，head 仍为 0034。严格基线、S0 冻结、安全及差异检查通过。

## 失败定位与固定验证工具

最初在现有 Java SDK 简化测试服务中替换 Worker 后，原生 Query 超时；仅缩短 sticky 等待和增加只读查询等待/重读没有解决。进一步诊断证明该服务返回 `ResetStickyTaskQueue is unimplemented`。此前把这一表现判断为生产时序问题不准确。

转用完整的 1.31.2 服务后，Worker 替换与原有两秒 Query/Describe、五秒整体证明预算直接通过，原生队列恢复无需产品补丁。试验中的 routing reset、额外读取、放长超时及 Worker sticky 配置已全部撤回；当前生产原生证明模块与输入提交字节一致。原失败日志保留，不能当作已经修复了生产 Temporal 缺陷。

本机验证工具固定 **Temporal CLI 1.8.3 / 内嵌 Server 1.31.2**，服务版本与正式 Compose 基线一致。来源为[上游固定发布](https://github.com/temporalio/cli/releases/tag/v1.8.3)，许可证为 [MIT](https://github.com/temporalio/cli/blob/v1.8.3/LICENSE)；归档 SHA/大小、提取二进制 SHA、用途及限制见[工具固定记录](evidence/m3_s4_temporal_cli_1_8_3_20261015.json)。仅下载到 Git 忽略的 `.tools` 目录，没有全局安装、客户分发、UI 或正式运行拓扑变更。

复验先运行 `scripts/prepare_m3_temporal_cli.py` 校验缓存；全新本机须显式加 `--download`，验证固定 HTTPS 来源、尺寸、归档和二进制 SHA 后才保存。脚本不启动服务；现有错误二进制拒绝覆盖。当前仅固定 macOS ARM64，其他平台验证资产仍待补齐。原生专项位于 `workers/agent/tests/test_cognition_native.py` 的 replacement 用例，标记 integration，因为其需要显式准备完整服务，不能由简化服务替代。

最终日志在 `.tools/m3-model-reuse-20261015/`；此前定位日志在 `.tools/m3-model-reuse-native-*-20261015.log`。源码及修改文件摘要见[机器记录](evidence/m3_s4_model_reuse_20261015.json)。未读取、复制、摘要、输出或修改 `.env.m3` 和真实 Key；真实模型调用及费用为 0。

## 遗留与下一步

实际 Task 的 M3 认知分支、Task 输入/上下文生产者和 CLI 服务工厂尚未接入；本轮没有把已知 M2 文件核验流程伪装为 Agent 执行。下一步连接这一实际分支，再把校验后的决策交由 Temporal 调度真实 Skill/Tool、补参、审批及交付。

真实账户/价格证明、精确计数资产、轮次/费用写入、主备与修复、AgentRun/SkillRun、三轮评测、真实数据库/对象服务/浏览器、S7 候选和 S8 独立验收仍待完成。24 项最终标准、500/100/30/1 元预算、Docker/前端暂缓及 S8 另行授权保持。M3 目标继续执行。
