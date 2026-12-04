# GridCrew M3 S4 Agent 审批主题登记执行记录

日期：2026-10-17；输入 `1affe36b68de81f8abd42107c794d1a29425ce26`；分支 `codex/m3-limited-parallel-20261004`。上一轮跨 Run 续办已提交，属于进展；本轮继续审批接入所需的主题来源和原生生产端，目标保持活动。

## 修改与行为

新增受保护审批主题/参数文档与引用、当前治理投影、原生控制准入、事务准备器和默认 Worker 组合。原计划从实际 ModelCall/receipt/input/response/decision Evidence 重建；执行和指派权限先于来源读取，再核对实际参数、完整能力依赖治理、当前输入与 Workflow/build。主题、Audit、Outbox 原子提交，重试保持原文档时间和摘要。Task 清单可选指派引用缺省不序列化，旧摘要不改。

部署名称/预算、字段和事件见[架构增量](../architecture/M3_Agent审批主题登记增量_20261017.md)。没有修改 M2 审批内核、Task 生命周期、迁移、依赖锁或公开 API。拟定 approval_id 只是原审批内核的后续身份，当前没有 ApprovalRound/decision；没有真实预览的 write、未确定的依赖参数及未经请求的普通执行计划保持拒绝。

## 实际验证与失败

当前定向 **213 passed / 5.07s**，包括真实存储模型/计划的重验、参数/清单契约、治理聚合、原生反例和工厂组合。新增依赖风险案例使用实际合法版本重新构成完整 Release/模型/证据：根 Skill 只读且 Task 风险 low，依赖 Tool 风险 critical，主题保持 critical；没有用模型风险提示冒充治理事实。前置权限拒绝不会触发新的 Registry 来源读取。

本地 SDK 准入独立探针合法帧、篡改帧和取消 **3 passed / 4.49s**，逐个严格 Replay 没有重复登记、审计或调用。生产 Query/helper/verifier、Activity 包装与 writer 实际运行；计划来源、SQL/IAM/blob 为明示替身。该探针不等于正式 Task 的人工等待/批准后恢复，也不等于真实数据库、模型或工具验收。

最终完整软件回归 **3,590 passed / 371 deselected / 0 skipped / 337.03s**，比输入提交增加 62 个软件案例。含既有正式 Task SDK、M2/旧 M3 History 及六份跨 Run 固定 History Replay；已有 Starlette/AnyIO 弃用警告 1 条。371 项 integration/e2e 未计为软件通过，其中两个本轮另行复验的 CLI 跨 Run/旧命令/取消场景 **2 passed / 5 deselected / 20.20s**；其余 369 项未运行。

Mypy **816** 源文件、Ruff/格式、全库 Prettier、公开 OpenAPI/TypeScript 字节复现通过；S0 冻结 20 源、严格文档/Word/原型/归档检查通过，锁不变。五个 Python wheel 离线构建，11 个修改生产模块与安装包逐字节相同。最终文档/密钥检查、逐文件 SHA 和日志索引见[机器记录](evidence/m3_s4_approval_subject_20261017.json)。

首轮主题测试 **23 passed / 1 failed**：测试把账户 held_amount 当作预留字段，实际预留字段是 amount；修正断言，生产预算行为未改。参数投影初轮 **2 passed / 1 failed**：测试构造了不存在的依赖 producer，触发 KeyError；补成有真实 producer/依赖关系但尚未返回结果的情形后，按预期拒绝未知参数，应用与工厂 26 项通过。随后补充关键风险/前置权限案例，主题存储定向 26 项通过。

类型首轮发现两个测试同名、classmethod 属性标注、覆写了原 fixture 的 receipt verify 签名、JSON 类型收窄与测试 import 约束；分别更名、显式字段、独立 native proof 端口和类型处理后通过。格式/导入失败保留。测试替身的变化没有放宽生产准入或风险校验。

## 遗留与下一步

正式 Task 尚未调度主题准备，原审批路径继续拒绝执行。下一步扩展原 HumanApprovalWorkflow 的 typed 主题与轮次消费、受保护资料当前权限、批准后剩余时限恢复，再完成接管和真实预览/隔离写入。S4、M3-12/M3-15/M3-22 及 24 项最终验收未整项通过。

Docker/PostgreSQL 复验、前端及预览后台继续暂缓。本轮未访问模型凭据、供应商或客户系统，真实模型生成 0；累计真实生成仍 0。500/100/30/1 元预算和 S8 另行授权保持。
