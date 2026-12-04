# M3 独立只读步骤的有界并发执行契约

日期：2026-11-09。承接已批准的 M3 最小验收修复范围；这是既有 Temporal Task 内的实现增量，S0 冻结的 [运行契约](M3_RUNTIME_CONTRACTS.md) 原文及原始校验值保留。

## 协议与执行边界

本节承接已批准的最小验收修复范围。真实 `source_cite-N07` 三个无依赖的只读步骤串行耗时约66秒，整条任务110.550秒，原90秒门槛失败；原失败保留。新增调度仍完全位于同一 Temporal Task，不改变模型、工具网关、权限、审批、重试、资金或生命周期权威。

- 新执行通过 Temporal patch `m3-task-agent-parallel-read-capabilities-v1` 选择内部 `gridcrew.task.parallel-reads.v1` 协议。旧历史缺省字段保持省略，继续原串行分支和 `task_agent_step_admission_v1`，不得重写旧载荷或校验值。
- 服务端从当前已核验的部署契约计算计划提示：仅完整、无审批的 execute 计划且全部步骤的 effect 为 read 时提供提示，模型不能自行声明。调度器只同时启动依赖已完成的步骤，最多4个；全局要求审批、实际审批执行和写入保持串行。提示不构成执行许可。
- 新协议每个具体 Activity 均有独立的请求校验值、代际、期限、构建和队列证明。`task_agent_step_admission_v2(activity_id)` 仅返回该 Task 当前待执行集合中的精确成员；服务器仍核对实际 pending Activity、attempt、取消状态及每次当前权限、原件和来源。不得借用其他步骤的证明。
- 分支失败或取消时取消其余分支，并按 WAIT_CANCELLATION_COMPLETED 等待关闭，再清除执行证明；不能让迟到结果进入交付。依赖回执保持精确，交付仍按原串行拓扑顺序排列。

软件和原生 SDK 探针只证明协议与调度行为。真实 N07 性能、完整三轮／720项评分、剩余恢复与独立验收仍需各自证据；不据此宣告M3完成。


## 2026-11-10 本机进程容量与来源

同一 Tool Activity 队列可由最多四个原 Tool Worker 进程消费，每进程 `worker_max_activities=1`，总能力并发仍不超过四。仅扩展本机执行容量，不改变 Workflow、队列、网关、逐次权限、审批、账本、重试或历史协议。写入和审批计划仍由原 Workflow 串行调度。

各进程具有独立健康端口和原生锁；来源采集必须逐一保留 PID／原始 argv、producer／epoch、健康、OTLP receiver 及最终退出。缺少任一实际副本、冒充其他角色、复用父进程能力／producer／epoch／目录或漏掉 exporter 关闭均拒绝。原单 Tool 进程的七项来源保持兼容；额外副本有界为 tool-2 至 tool-4，不能靠进程别名隐藏执行。

无模型只读对照与软件验证见[容量证据](../tasks/evidence/m3_tool_worker_capacity_20261110.json)；90 秒及完整真实评测标准保持，尚未证明新配置的端到端通过。

恢复准备同样核对完整七至十个应用父进程：Tool 数量一至四，其余角色数量固定；七项基础服务数量不变。完整父进程 roster 校验值仍进入同一不可序列化恢复能力，任何额外／缺失角色拒绝。
