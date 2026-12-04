# M3 S6 审批原生观察有界恢复执行记录

日期：2026-10-22。输入提交 `fa4c2e30812e105a4ec4796651c3f767e35b6f2f`，分支 `codex/m3-limited-parallel-20261004`。本轮修复审批只读原生观察的错误分类，并记录一个实际捕获的测试时钟边界；这是可靠性增量，M3／S6 尚未整体通过。

## 问题与修改

原父 Query、父／子 Describe 的暂时超时被统一转为 `ModelExecutionProofRejected`，继而作为 `ValueError` 变成不可重试的 `GridCrewInvalidTaskFact`。人工决定的来源检查还会捕获该异常，写入永久的 `approval_subject_changed` 拒绝回执；后续同一命令无法因查询恢复而完成。

本轮修改四个生产文件：

- `packages/py/contracts/src/gridcrew_contracts/model_execution.py` 增加类型化 `NativeObservationUnavailable`，继承原拒绝类型；其他消费者继续按原拒绝行为处理，不从异常推断执行许可。
- `packages/py/temporal_workflows/src/gridcrew_temporal_workflows/agent_approval_execution.py` 仅将实际读取的 `UNAVAILABLE`、`DEADLINE_EXCEEDED`、`RESOURCE_EXHAUSTED` 和本地读取超时分为该类型；权限、格式、执行身份／状态、摘要和期限错误仍拒绝。
- `packages/py/persistence/src/gridcrew_persistence/approval_activities.py` 在人工决定的来源检查处单独向上传递该类型，令原事务回滚；永久错误仍记录原拒绝事实。
- `workers/tool/src/gridcrew_worker_tool/approval_activities.py` 将该类型交给原可重试依赖错误通道，保留固定公开错误与空详情。不是按异常文本决定是否重试。

`HumanApprovalWorkflow` 和 Activity 策略没有修改：仍由原 Temporal Activity 最多尝试五次，单次 15 秒、总计 60 秒、heartbeat 5 秒约束。每次尝试重查当前事实和原生执行；没有调用模型／外部 Tool 的新增路径，没有第二套重试循环或任务状态机，也没有修改依赖、锁、迁移、实际配置或 S0 冻结来源。本修复落实既有 [M2 错误分类与重试规则](../architecture/M2_ARCHITECTURE_DESIGN.md)第 7 节及 [ADR-001](../architecture/adr/ADR-001-temporal-system-of-execution.md)，没有新增架构决策。

四份测试文件覆盖 RPC 分类、永久拒绝／原命令恢复、真实尝试与严格 Replay。新增原生测试明确注入父 Query 故障，SQL／IAM／对象存储／模型来源均为声明的测试替身；它验证真实 Temporal 和实际生产存储算法，不是 PostgreSQL 或完整运行环境验收。最终八种故障模式各保留实际父子 History；恢复后命令／决定／回执数量和 Replay 前后读写计数保持预期。

## 实际失败与测试时钟

- 最初八个有限诊断样本均通过，未复现上一轮的偶发审批超时。没有把重跑通过写成修复证明。
- 生产修正前的原生故障复现为三失败／二通过：暂时查询故障立即终止，持续故障也只有一次尝试；权限拒绝和无效响应保持拒绝。原命令、日志和 History 留存。
- 首次修正后的八例为七通过／一失败，人工决定返回永久拒绝；据此修复上面所述存储层提前捕获问题，而非放宽成功断言。
- 接续八例为七通过／一失败。这次 `after_flush` 在注入前已由 `approval.round.deadline` 拒绝，故障注入次数为零。实际原件显示期限为 `2026-10-22T20:27:51.834045Z`，TimerFired 和超时 Activity 的 Scheduled 时间均为 `2026-10-22T20:27:51.834Z`，比期限早 45 微秒。
- 两份原生测试在准备不可变审批主题前，把合成输入期限设为整秒，消除本机时间跳跃服务的上述输入精度差异。生产期限判断逐字保持，另加提前一微秒也必须拒绝的反例。本轮没有给运行时增加时间容差。
- 类型检查发现测试继承的观察方法缺精确签名；补参数与返回类型后通过，没有屏蔽类型规则。

本轮证实了上述错误分类缺陷和一次具体测试时钟失败。上一轮偶发失败没有保存同等底层元数据，不能倒推其唯一原因，仍保留原记录。

## 验证结果

- 319 项相关软件／旧 History 兼容检查通过，零 failure／error／skip；包含四份 M2 原历史和两份 M3 原历史的严格 Replay。保留一条既有 Starlette／AnyIO 弃用提示。
- 14 项本机 Temporal 原生检查通过，零 failure／error／skip；八种新增恢复／停止模式、五个原审批来源场景和一个既有人工内核测试。未选择一个 Worker restart 场景，不计为已通过或跳过；完整重启／灾备门禁继续待验。
- 完整 mypy 1265 个源、Python lint／1622 文件格式检查、OpenAPI／TypeScript 再生成一致性和 S0 原 20 份来源冻结检查通过。

逐文件 SHA、命令退出码、JUnit、保留失败、原生 History 和时间差元数据见[机器证据](evidence/m3_s6_approval_observation_recovery_20261022.json)。资料基线、安全检查及最终证据一致性在该证据创建后复核；本轮私有日志目录为 `.tools/m3-approval-deadline-20261022/`。

## 遗留与下一步

完整 Worker CLI 装配、固定模型的完整消息计量、真实账户／价格来源、主备模型／账单、720 case-run、真实浏览器及 S6—S7 完整门禁仍待完成。[首轮校准提案](GridCrew_M3_S3_首轮模型校准与计量来源澄清提案.md)未获明确批准，本轮没有实现或开启例外。

本轮没有前端修改。当前前端已有员工八步装配、能力／配置、评测启动与查询、发布／空间治理、正式 Task／审批／Schedule 的 API 接线；上一轮 480 项前端与生产构建通过，不能代替真实浏览器验收。按用户要求预览继续关闭，待联调成熟再提供可登录预览。

真实模型、Docker、PostgreSQL／S3／OIDC、前端预览和远程 CI 本轮均未运行。原 500／100／30／1 元预算及 S8 另行授权保持。接着完成运行资产和真实模型计量，推进完整受控闭环。
