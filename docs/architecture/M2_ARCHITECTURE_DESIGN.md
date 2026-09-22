# GridCrew M2 Temporal 可靠执行内核架构设计

状态：S0 冻结  
日期：2026-09-22  
依据：[M2 正式任务书](../tasks/GridCrew_M2_Temporal可靠执行内核正式任务书.md)、ADR-001、ADR-011、ADR-012

本文只细化已批准架构，不新增第二套执行内核，不前移 M3 员工装配/发布能力。若实现需要让 PostgreSQL、Outbox publisher 或 Agent Runtime 决定正式任务下一步，必须停止并报告。

## 1. 权威边界

| 事实 | 唯一权威 | PostgreSQL 中的角色 |
|---|---|---|
| 正式任务当前执行步骤、等待、重试、取消、补偿 | Temporal Workflow History | 业务事实、命令传输事实和只读投影 |
| 审批等待与批准—超时竞争结果 | `HumanApprovalWorkflow` History | 审批对象、轮次、决定和回执镜像 |
| 定时触发 | Temporal Schedule | 配置镜像、版本、审计和 occurrence 关联 |
| 员工执行依赖 | 不可变 `EmployeeRelease` 快照 | 真实快照、checksum、撤销事实 |
| Artifact/Evidence | PostgreSQL 元数据 + SeaweedFS 字节 | 不可变版本、关联和校验值 |
| 身份与授权 | GridCrew IAM 事实 | 每次命令/Activity 的实时授权依据 |

数据库中的 `Task` 不保存可由 API 任意推进的状态机字段。`ExecutionProjection` 明确标注来源、Run 代际、序列和观察时间；它可以落后或对账，但不能触发下一业务步骤。

## 2. 运行拓扑、Namespace 与 Task Queue

沿用模块化单体 API、技术 publisher 和三个独立 Worker，不新增业务微服务或消息中间件。

```text
Browser / service caller
  -> API: authentication, authorization, immutable command persistence
  -> PostgreSQL temporal_dispatch_records
  -> technical publisher: fixed command delivery only
  -> Temporal Client
  -> gridcrew.execution.workflow.v1 (Agent Worker: three Workflows)
       -> gridcrew.execution.control.v1 (Tool Worker: DB/auth/projection Activities)
       -> gridcrew.execution.artifact.v1 (Artifact Worker: S3/bytes Activities)
  -> PostgreSQL facts/projections/outbox + SeaweedFS Artifact bytes
```

冻结名称：

| 用途 | 名称 | Worker / 约束 |
|---|---|---|
| M0 Smoke | `gridcrew.platform.smoke` | 保留，不注册正式 Workflow |
| M2 Workflow | `gridcrew.execution.workflow.v1` | Agent Worker；只执行确定性 Workflow 代码 |
| M2 控制 Activity | `gridcrew.execution.control.v1` | Tool Worker 进程；只运行已注册的内部控制 Activity，不调用客户工具 |
| M2 Artifact Activity | `gridcrew.execution.artifact.v1` | Artifact Worker；读取/核验/提交授权对象字节 |

Namespace 沿用环境配置；开发默认 `default`，验收使用隔离 Namespace/Compose 项目。Namespace 和队列都不是租户边界。客户端不能提交 Workflow 类型、Namespace 或 Task Queue；API 使用服务端注册表选择。

API、dispatcher/publisher、Agent Worker、Tool Worker、Artifact Worker、迁移和运维身份分离。生产若没有 TLS、受控网络入口和独立服务凭据，Temporal UI、CLI、管理 RPC 与业务 API 均拒绝对外开放；本地回环不宣称生产 mTLS/ACL 已完成。

## 3. 正式任务与唯一启动

### 3.1 稳定标识

- `task_id` 在 PostgreSQL 业务事务中生成一次。
- `workflow_id = gc-task-v1-{tenant_uuid_hex}-{task_uuid_hex}`，只含小写 ASCII、连字符和 UUID hex，长度小于 128。
- `run_id` 只接受 Temporal 返回或查询得到的真实值。
- 相同 `(tenant_id, idempotency_key)` 与相同规范化请求摘要返回原 Task/dispatch；同键异参返回冲突。
- Start 使用拒绝并行重复的 ID 冲突/复用策略。调用超时后先 Describe/取 handle 对账，不换 Workflow ID 重做。

### 3.2 跨 PostgreSQL/Temporal 传输

创建事务一次提交：Task、固定 EmployeeRelease/Input 引用、`temporal_dispatch_record(kind=start)`、Audit 和 Outbox。提交前不调用 Temporal。技术 publisher 只认领已固定的 dispatch，不解释任务步骤。

发送前由控制用例重查：Task/快照仍可执行、调用主体或服务主体仍有效、作用域仍包含资源、命令未过期。随后按稳定 Workflow ID 发送：

1. 启动成功：持久化真实 namespace/workflow_id/run_id，并把 dispatch 标为 `acknowledged`。
2. `WorkflowAlreadyStarted`：Describe 同一 Workflow ID，核验类型、任务引用和首个 Run；一致则补写真实引用，不一致则安全冲突。
3. RPC 超时/连接中断：dispatch 为 `outcome_unknown`；不得标记 running/completed。后续 reconcile 先 Describe，再决定补回执或以同一 ID 重发。
4. 当前授权失效或过期：标记 `rejected` 并追加安全审计，不启动。
5. 数据库回执提交失败：Temporal 中的执行保留；下一次对账补写同一 Run，不生成第二任务。

dispatch 状态仅表达传输：`pending/leased/acknowledged/rejected/outcome_unknown/quarantined`。它不表达 Workflow 业务状态。

## 4. 命令、消息和幂等

所有命令包括 `schema_version`、`command_id`、tenant/task、目标轮次或 expected version、actor reference、规范化 payload hash、correlation/trace 和期限。Token、Cookie、完整文件正文不进入 History。

| 通道 | 用途 | 语义 |
|---|---|---|
| Query | 读取当前 Workflow 视图 | 严格只读；不可写数据库或改变 Workflow 状态 |
| Signal | 无业务返回值的提示型输入 | “服务已接收”不等于“业务已处理” |
| Update | 补参、审批、取消、恢复等需要接受/拒绝/结果的命令 | validator 只做确定性 schema/轮次形状检查；handler 调授权/认领 Activity 后处理 |

`task_commands` 以 `(tenant_id, command_id)` 唯一。规范化摘要覆盖命令类型、task、轮次、actor、scope 和 payload；同 ID 异摘要永久冲突。dispatcher 重试同一 Update ID，不生成新 command ID。

Workflow 不保留无界 command ID 集合。Update handler 先调用幂等控制 Activity：数据库原子认领首次命令并返回授权快照；已完成的相同命令返回原业务回执；同键异参拒绝。正在处理的命令及有界最近回执随 Continue-As-New 传递，其余通过持久回执 Activity 复核，因此跨 Run 重投不重复副作用。

命令回执阶段为：`persisted`、`delivery_unknown`、`accepted`、`processing`、`completed`、`rejected`。HTTP 202 只表示 `persisted`；Update 接收也不自动代表业务完成。

## 5. 补参和审批竞争规则

### 5.1 补参

- `InputRequest` 固定 schema、责任人、轮次、截止时间和输入基线摘要。
- 每次提交创建新的 `InputRevision`；旧 revision 不覆盖。
- 目标轮次不匹配、请求已关闭、异租户、越权、过期或超限载荷拒绝。
- 输入摘要改变后，既有审批授权失效，创建新审批轮次。
- 补参与超时的胜者由同一 Workflow History 的事件处理顺序决定；获胜后以确定性关闭标记拒绝迟到命令。

### 5.2 审批

`HumanApprovalWorkflow` 是子 Workflow。审批对象绑定 Task、输入/成果摘要、风险、目标动作和轮次。支持 `approved/rejected/changes_requested/conditionally_approved/timed_out`；条件只能来自固定条件目录，不 eval 自由表达式。

决策规则：

- 发起人与审批人默认分离；无显式授权的自审批、同级提权、跨租户决定拒绝。
- validator 只拒绝结构/目标轮次显然错误的请求；实时权限、成员、版本、条件和期限由 Activity 检查。
- 多个相反决定按 Temporal 事件顺序只有首个合法决定获胜；迟到决定返回原终局回执。
- `changes_requested` 关闭当前轮次并触发新输入轮次；旧批准不能授权新摘要。
- 条件批准保存结构化条件；父 Workflow 在副作用前再次执行授权/条件 Activity。
- 超时默认不批准。只有明确、仍有权限的升级责任人可接手；没有接手人时保持阻断。
- 父取消先请求取消子 Workflow，等待子关闭或核验，再进入父取消/补偿；父终态后子流程不能放行副作用。

## 6. 三类 Workflow

### 6.1 `DigitalEmployeeTaskWorkflow`

```text
加载并核验固定快照/输入引用
-> 必要时等待 InputRequest
-> 读取授权 ArtifactVersion 字节并校验 SHA-256/schema
-> 计算确定性摘要与统计
-> 生成 JSON ArtifactVersion（稳定 operation_id）
-> 必要时启动 HumanApprovalWorkflow
-> 再鉴权并提交 Artifact/Evidence/链接
-> 写可信投影
-> 正常关闭；关闭事实由独立对账确认
```

Workflow 只保存引用、有界摘要、轮次和控制状态。文件字节、数据库、对象存储、权限和当前时间外部事实全部在 Activity 中处理。内置文件核验流程是版本化 Workflow 依赖，不伪装 Skill、模型或客户业务能力。

### 6.2 `HumanApprovalWorkflow`

持久等待 Update/Signal 和 Temporal timer；不以长 Activity 占住线程。Query 只暴露脱敏轮次/等待视图。完成前确保所有 Update handler 已结束。

### 6.3 `ScheduledEmployeeWorkflow`

由 Temporal Schedule 触发，生成稳定 occurrence key 后走与人工任务相同的创建/执行边界。Schedule 默认 paused；显式 enable 才运行。默认 overlap=`SKIP`，可选有界 `BUFFER_ONE`；禁止 `ALLOW_ALL/BUFFER_ALL`。catch-up window 和 backfill 数量都有上限。

更新只影响未来 occurrence；暂停/删除不取消已启动任务。每次发生重新验证快照、员工、租户和服务主体。数据库不按 `next_run_at` 扫描。

## 7. Activity 超时、重试、取消和补偿

| Activity 类别 | 默认超时/Heartbeat | 重试 | 非重试错误 | 取消与补偿 |
|---|---|---|---|---|
| 授权/引用核验 | start 10s，schedule 30s | 最多 3 次、指数退避 | 禁止、跨租户、版本/摘要错误、已撤销 | 立即失败，无副作用 |
| 投影/回执 | start 15s，schedule 1m | 最多 5 次 | 序列冲突、旧 Run、schema 错误 | 幂等 operation；可对账 |
| Artifact 读取/分析 | start 60s，schedule 5m，heartbeat 10s | 最多 4 次 | checksum/schema/大小错误 | heartbeat 记录读取进度；无外部写补偿 |
| Artifact 提交 | start 60s，schedule 5m，heartbeat 10s | 最多 4 次 | 同键异参、不可变冲突 | 稳定 operation_id；已落地先查回执；补偿追加废弃事实 |
| 补偿 | start 60s，schedule 10m，heartbeat 10s | 最多 6 次 | 非法目标/已不可逆 | 稳定 compensation_operation_id；失败进入人工待处理 |

错误分为 `validation/authorization/conflict/permanent_dependency/transient_dependency/outcome_unknown/cancelled`。权限和摘要错误不重试；临时网络/数据库/S3 有界重试；未知结果先核验真实回执。

取消请求只是命令事实。Workflow 等待在途 Activity 取消或核验结果，再按相反顺序补偿已声明的可逆副作用。Evidence/已发布版本不物理删除，追加 revoked/abandoned 事实。Terminate/Reset 仅在受控运维面使用，不能包装为正常取消。

## 8. 执行链、投影与终态对账

Task 业务 `version` 与执行排序完全分离：

- `chain_sequence`：单个 Task 执行链上的单调事件序号，从 1 开始。
- `run_generation`：首 Run 为 1，每次 Continue-As-New 加 1。
- `run_sequence`：当前 Run 内从 1 开始的投影事件序号。
- 接受新事实的排序键为 `(run_generation, run_sequence)`；UUID 大小、状态文本和墙钟都不参与胜负。

投影写 Activity 在一个事务中写 timeline、current projection、Audit 和 Outbox。相同 source event 重复返回原结果；低代际或同代际低序列只记迟到审计，不覆盖。相同状态可跨轮次多次出现。

最后 Activity 成功不是终态。reconciler 只读取 Temporal Describe/History 的可核验关闭事实并补写镜像：Completed/Failed/TimedOut/Cancelled/Terminated 分开。它不能重启业务步骤或创建新任务。API 返回 `source`、`observed_at`、`sync_status` 和执行链引用；实时不可用时明确返回陈旧投影。

## 9. Continue-As-New、Replay 与 Worker 更新

- 当 History event 数、History size、处理命令数或等待轮次达到冻结阈值时，在 handler 全部完成后 Continue-As-New。
- 传递 task/release/input 引用、`run_generation + 1`、当前轮次、稳定 operation keys、在途命令和有界最近回执；大载荷留在 Artifact/DB。
- workflow_id 保持不变，run_id 必须来自 Temporal，执行链追加新 Run。
- 保留成功、等待补参、等待审批、取消/补偿四类脱敏 History 样本并在门禁中 Replay。

M2 采用“兼容代码先行”的 Worker 发布策略：Workflow 变更只做可重放的追加式修改，行为分叉使用稳定 `workflow.patched` 标识；新 Worker 必须能处理旧 History 后才停旧 Worker。Worker 设置可观测 `build_id`，但 S0 不启用未经真实服务验证的自动路由。S6 在真实 Server 1.31.2 上验证旧等待任务跨 Worker build 继续，再决定是否启用 SDK 已提供的 deployment-based versioning；启用属于既定部署实现，不改变任务权威。

## 10. 可观测性

Trace 关联 browser/API → dispatch/command → Workflow/Run → Activity operation → Artifact/Evidence/Audit/Outbox。Continue-As-New 使用 span link/执行链引用，不伪造单个永不关闭 Span。

低基数指标：dispatch oldest age、pending/unknown count、Workflow success/failure/retry、waiting input/approval、Schedule delay/overlap skip、compensation pending、projection lag、Worker poll/health。tenant/task/command/run ID 只进入脱敏日志字段或 Trace attribute，不作为指标标签。

日志不含 Token、Cookie、原文件正文、完整 History payload 或密钥。命令/审批拒绝记录安全原因码，不能回显被保护对象存在性。

## 11. 一致性备份和隔离恢复

备份清单：GridCrew PostgreSQL、Keycloak PostgreSQL、SeaweedFS 对象与元数据、Temporal 主存储和 Visibility schema、Namespace/Schedule 描述、Worker build/镜像/配置清单。

切点顺序：

1. 显式置维护模式，拒绝新写命令；暂停所有 M2 Schedule。
2. 停止 dispatcher/publisher；让在途 Activity 达到已回执或 `outcome_unknown` 的可解释点。
3. 优雅停止 Worker，记录 Temporal outstanding execution 与 Schedule 描述。
4. 在同一切点窗口备份 GridCrew/Keycloak/Temporal PostgreSQL 和 SeaweedFS，生成无密钥 SHA-256 manifest。
5. 恢复源环境时按 Temporal → Worker → dispatcher/API → Schedule 的顺序恢复。

恢复只允许空、隔离、版本兼容的显式目标。恢复环境先保持 Schedule paused 且网络与源隔离，验证任务/History/对象一致后才允许人工选择启用；源和恢复环境不得同时运行同一 Schedule。目标非空或项目归属不明时拒绝。既有 `round3a` 与用户卷不在操作范围。

## 12. 锁定 SDK 能力与边界

Temporal Server `1.31.2`、Python SDK `1.30.0`、PostgreSQL `18.4` 保持不变，不新增运行依赖。S0 对已安装锁定 SDK 运行了能力探针：Signal、Update validator/handler、Query、Continue-As-New、History Replay、时间跳跃测试和 Worker `build_id` 均真实通过；Schedule create API、Skip/BufferOne policy、catch-up 参数和 Worker deployment/versioning API 存在。

官方时间跳跃测试服务不实现 Schedule RPC，因此 Schedule 的真实创建/触发、重叠和补跑只在 S4 使用锁定 Server 1.31.2 验收，S0 不把 SDK 表面检查冒充实际 Schedule 通过。该限制不要求升级依赖，也不形成架构冲突。

## 13. 生产与验收边界

- ADR-012 导入器只在显式 `development`/`test` 环境（验收运行使用 `test`）、受控身份和固定内置 Workflow 下开放；`production` fail closed。
- M2 不激活 `DigitalEmployee.active_release_id`，不新增发布中心、Skill/Tool/Connector Registry 或模型调用。
- 验收 UI 只覆盖真实任务、补参/审批、取消、Schedule 和结果/Evidence，不扩展为 M4 完整任务中心。
- 任何需要客户网络、生产凭证、高风险真实外部写入、破坏现有环境或放宽权限的验证都停止请求授权。
