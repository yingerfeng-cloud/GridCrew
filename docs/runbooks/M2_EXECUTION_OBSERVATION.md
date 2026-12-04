# M2 执行指标与本地诊断告警

状态：S6 已单独提交 `614c130`，阶段证据见[最终S6引用](../tasks/evidence/m2_s6_final_gate_references.json)；S7完整实施合取已通过并随阶段提交冻结候选，见[执行报告](../tasks/GridCrew_M2_执行与验收报告.md)。S8尚未执行。指标/告警单一子路径不单独证明灾备或S8验收；下文阶段未完记录为当时历史。
实现只读取既有事实和 Temporal；告警不发命令，不执行恢复、取消或审批。

## 来源与边界

dispatcher 拥有独立观察协程。PostgreSQL 在 `REPEATABLE READ`、`READ ONLY`、单语句 2 秒上限内读取传输聚合、原 Run 引用和 Schedule 绑定；不建立新执行状态表或迁移。Run 的 namespace、tenant/Task memo、类型、队列和精确 Run ID 必须与原事实匹配。Schedule 同时核验 memo、类型、队列、action ID 和解码后的 tenant/schedule 输入。

Run 范围为尚未关闭的 SQL Run 与最近一小时关闭的 Run；这是有界诊断窗口，不是全历史成功率。默认最多 512 Run、64 Schedule，硬上限 2048/256；超限整个对应组件未知，不用部分样本代表总体。8 个并发槽，每个 Describe/Query 2 秒；SQL/native/Schedule 总观察期限分别 3/12/8 秒。失败、超时或取消由 TaskGroup 取消并等待同批读取，不留下脱离进程生命周期的请求。

Task Query 的 `projection_sequence` 是最高已发起的投影序号，不是 PostgreSQL 持久化回执，也不决定下一步。旧 Worker 若缺少这个只读字段，仍可提供已核验的原生状态/等待阶段；投影组件标未知，不能据此重启原任务。

## 有限指标

以下统一以 `gridcrew_m2_` 前缀导出，全部是 Gauge；重复快照不累加。

| 后缀                                                                        | 真实事实                                                     | 有限业务标签               |
| --------------------------------------------------------------------------- | ------------------------------------------------------------ | -------------------------- |
| `dispatch_count` / `dispatch_oldest_age_seconds`                            | 既有递送记录数量 / 最早记录距 SQL 当前时间的年龄             | `transport_kind`, `status` |
| `workflow_runs`                                                             | 原生 Describe 的 Run 状态，在上述窗口内计数                  | `status`                   |
| `workflow_phase`                                                            | 当前原 Run 的 Query 阶段，含补参/审批等待                    | `phase`                    |
| `activity_retrying`                                                         | Describe 中当前 pending Activity 的 attempt > 1 数量         | 无                         |
| `compensation_pending`                                                      | 原生待补偿/待补偿且投影未知阶段的任务数                      | 无                         |
| `projection_lag_runs` / `projection_lag_sequence`                           | 原生关闭未对账、代际不一致或已发起序号领先                   | 无                         |
| `projection_lag_close_age_seconds`                                          | 已核验原生关闭但 SQL 未反映关闭的实际年龄                    | 无                         |
| `schedule_actions` / `schedule_overlap_skipped` / `schedule_catchup_missed` | 原生 ScheduleInfo 的实际累计事实，作为快照而非本进程 Counter | 无                         |
| `schedule_recent_delay_seconds`                                             | 原生最近最多十次 action 的 started_at − scheduled_at 最大值  | 无                         |
| `observation_available` / `observation_age_seconds`                         | 对应组件是否新鲜可读 / 距最近成功观察的单调时钟年龄          | `component`                |
| `alert_active`                                                              | 本地诊断规则当前是否触发                                     | `alert_code`               |

已有 Activity 尝试、重试 Counter 与耗时 Histogram 继续由实际 Activity 上报；`activity_retrying` 不是历史重试总次数。没有积压、关闭落后或 Schedule action 时，不创造“最早年龄”“关闭年龄”或“延迟零值”。代际/序号落后计数与关闭年龄分离，不以人为的 0.001 秒伪装测量。

组件为 transport/native/projection/schedule。默认观察间隔 10 秒，可配置 1—60 秒；新鲜期限为间隔加 30 秒（上限 240）。失败、超过样本上限、身份不符或过期：`available=0`，相应新 Gauge 数据缺席；从未成功时没有 age。Collector 可能保留上次样本，必须先看同一来源组件的 available 与 age，不能把保留值当新的成功观察。

任务、租户、Run、命令、文件名和正文不成为 instrument 标签。锁定 SDK/Collector 自动附加的 resource/scope 元数据不是业务标签：查询适配器严格验证固定服务、scope、空版本/schema 和实例 UUID 格式，只公开有限 `service_name`，不公开 instance UUID。未知字段/枚举、重复标签、非有限或负值整点拒绝，不剥掉非法 Task 标识后把它改称聚合。真实测试按当前 SDK 进程的实际 resource UUID 查采集结果，避免另一保留进程的零值误作告警清除。

## 本地规则，不是生产 SLA

- pending/leased 最早创建年龄 > 60 秒：`dispatch_pending_age`。
- 存在 outcome_unknown/quarantined：`dispatch_unknown` / `dispatch_quarantined`。
- 窗口内原生 Failed/TimedOut/Terminated、正在重试 Activity、待补偿、投影落后：对应有限告警。
- 最近 action 的原生名义时间迟发 > 30 秒、实际 overlap skip/missed catchup 非零：对应 Schedule 告警。
- 任何组件未知或过期：`observation_unavailable`，不据此宣称业务失败。

规则仅用于 S0 有界本地演练诊断。Schedule 延迟按原生名义时刻测量，不是客户端网络延迟；累计 skip 仍非零时告警保持激活，没有自动重置原生计数。仅告警集合变化记录固定事件、有限 code 和布尔 active；原异常仍由统一隐私出口处理。运行中 observer 程序错误不能被同时发生的 stop 隐藏。dispatcher 正常 SIGTERM/SIGINT 停止接收下一批、等待当前批返回，取消并等待自有观察读取，撤销可用性，关闭 DB/OTLP，再自然退出。

## 当前实证与剩余

软件反例覆盖有限标签/值、完整空快照与未知区分、旧 Query、跨身份拒绝、同批 RPC 清理、取消传播、新鲜度、Gauge 非累加、固定告警日志及启动资源关闭。

2026-09-29 五条真实追踪/交付路径 `5 passed, 0 skipped`（108.62 秒）：pending 实际年龄 60.825752 秒；停止该唯一 namespace 的 Agent 后读取 2.153481 秒为未知，原 Task/Run 恢复继续；真实审批等待；一条 Schedule 原生名义迟发 40.456298 秒，第二次触发 overlap skip，仍只有原一个 Task/action；实际 native close 到 SQL 对账之间的投影落后与对账后清除。四个交付继续核验成果字节/hash、Audit/Outbox、逐 Run 严格 Replay；撤权拒绝保留 Failed 原任务、零成果。两条上游 websocket 弃用提示保留。

独立 dispatcher `1 passed, 0 skipped`（31.71 秒）：唯一 namespace、专属空库，服务端真实 `transaction_read_only=on`；四组件的空范围实际观察可用，Collector 实际产品进程指标；正常 SIGTERM 自然 exit 0，同一进程的 available 全部撤为 0，Task/dispatch 仍零。首次 fixture 错设不使用的健康端口 0，被 Settings 拒绝（1.37 秒），只修正为有效但不绑定的 9101，未放宽设置。软件93项通过（0.67秒）、严格类型265源通过。

Agent 未知的 2.153481 秒包括读取及实际 Collector 断言总窗，不是单独 RPC 或生产 SLA。当前完整 check：396 Python、15前端、类型/安全/许可证/严格资料基线通过；常规109 integration/e2e 排除不能当全量实际门禁。

最新 [前轮运行引用](../tasks/evidence/m2_s6_execution_observation_references.json) 保留上述测量和首次失败。[补偿观测接续引用](../tasks/evidence/m2_s6_compensation_observation_references.json) 另记真实waiting_input、原Failed告警、Activity retry/待补偿/Update未知告警和授权原任务恢复后的清除；六种补偿完整复验零skip（160.68秒）。其中compensation_calls=3包含两次原Activity存储调用和一次关闭后的显式重复检查，不是三次副作用，receipt/audit/abandoned outbox各为1。最早年龄取递送记录创建时刻，不是状态进入时长。

实际身份冲突子门禁零skip（17.09秒）：另一类型/队列的自有原生probe遇到正式start身份核验，按原退避5次后quarantined，实际Collector告警0→1、最早创建年龄15.692600秒。关闭probe不解除隔离或启动Task；Task仍无执行链/operation/成果。首个fixture查询字段错误留下的原Task/pending记录与终止probe均保留，不作为交付完成。当前新12项组合和最终资源审计结果待补记，不能据子结果称S6通过。

运行中 native fatal、publisher/dispatcher完整保障和协调备份/空目标恢复仍未完成；阶段进度以 [M2 实施计划](../tasks/GridCrew_M2_实施计划.md) 第 13 节为准。S6 全部门禁后单独提交，再进入 S7；S7 冻结即停止，交独立 S8，不进入 M3。

本接续完整组合最终12 passed/0 failed/0 skipped/0 deselected（291.35秒），两条上游websocket提示保留；未知Update最早创建年龄20.053235秒由真实SQL计算并在同一实际Collector来源精确比对。26个精确自有库只读审计25业务Run全部关闭、SQL一致，4个Schedule暂停且各1 action/1 skip。3个已终止冲突probe不计业务Run；两条隔离Task与首次fixture失败的pending Task仍无执行链，保留事实而不自动恢复。6服务健康、无本轮验证进程遗留。新引用已记录源SHA/所有原执行/首次失败；以上仍不是S6合取或协调灾备通过。
