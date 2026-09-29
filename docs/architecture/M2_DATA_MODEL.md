# GridCrew M2 数据模型冻结

状态：S0 冻结  
日期：2026-09-22

本文是 M1 `0009_artifact_security_scope` 之后的增量模型。S1 以线性 Alembic revision 实现；不得修改 M1 已验收迁移。字段名可做不改变语义的统一，但删除对象、放宽租户复合约束或增加数据库驱动的执行状态机属于范围变化。

## 1. 通用约束

- 新租户对象 `tenant_id NOT NULL`，并用 `(tenant_id, id)` 唯一键支撑复合外键。
- Task、员工、组织、空间、输入 Artifact、审批人、Schedule 和输出引用必须同租户；组织/空间范围也必须匹配。
- 可变配置使用从 1 开始的 `version` 和 compare-and-swap；快照、revision、decision、timeline、receipt、Evidence、Audit 追加写。
- JSON 载荷包含 `schema_version`，经固定 schema 验证，不保存可执行表达式。
- 应用数据库身份不能原始 UPDATE/DELETE 不可变历史；受限技术字段由专用 repository 操作。
- Task 业务 `version` 不用于 Run 排序。执行排序只用 `run_generation/run_sequence/chain_sequence`。

## 2. 员工最小运行快照

### `employee_releases`

关键字段：`tenant_id, id, digital_employee_id, release_version, workflow_type, workflow_build_id, workflow_contract_version, input_schema, output_schema, policy_references, dependency_manifest, snapshot, checksum, source_kind, status, imported_by, imported_at, revoked_by, revoked_at, revoke_reason`。

约束：

- `(tenant_id, digital_employee_id, release_version)` 唯一；`(tenant_id, id)` 唯一。
- `workflow_type` 只能是服务端注册的 `DigitalEmployeeTaskWorkflow` 内置文件核验实现。
- M2 的 Skill/Model/Tool/Connector 依赖为空并显式 `not_applicable`；禁止假引用。
- snapshot、schema、依赖、workflow build 和 checksum 发布后不可修改。
- `status` 只允许 `executable/revoked`；撤销字段单向追加，撤销阻止新 Task，不改绑历史 Task。
- 受控导入不更新 `digital_employees.active_release_id`；M1 的该字段限制仅在建立真实复合 FK 所需范围内演进，M2 仍保持为空。

## 3. Task、执行链与启动传输

### `tasks`

关键字段：`tenant_id, id, business_key, organization_id, workspace_id, requester_principal_id, owner_principal_id, employee_release_id, goal, risk_level, input_manifest, input_digest, version, created_at`。

约束：稳定业务键租户内唯一；员工快照、workspace/organization、requester/owner、输入 ArtifactVersion 全部同租户且真实存在。没有可由 API 写入的 execution status。

### `workflow_execution_chains`

关键字段：`tenant_id, task_id, namespace, workflow_id, workflow_type, task_queue, first_run_id, current_run_id, current_generation, worker_build_id, created_at`。

约束：Task 一条主执行链；`workflow_id` 全局唯一；真实 Run ID 非空；类型/队列来自服务端注册表。`current_generation >= 1`，只允许受信任 Activity/reconciler 按真实 History 推进。

### `workflow_execution_runs`

关键字段：`tenant_id, task_id, run_id, parent_run_id, run_generation, worker_build_id, started_at, closed_at, close_status, close_event_id`。

约束：`(tenant_id, task_id, run_generation)` 和 `run_id` 唯一；parent 必须是同一链上一代；关闭字段只能由已核验 Temporal 事实追加。

### `temporal_dispatch_records`

关键字段：`tenant_id, id, kind, target_id, command_id, payload, payload_hash, actor_id, expires_at, status, attempt_count, available_at, lease_owner, lease_expires_at, temporal_request_id, acknowledged_run_id, last_error_code`。

约束：`kind` 为 `start/update/signal/schedule_control`；`(tenant_id, kind, target_id, command_id)` 唯一；payload/hash 固定。状态只表达技术传输，不触发业务步骤。

## 4. 命令和回执

### `task_commands`

关键字段：`tenant_id, command_id, task_id, command_type, target_input_round, target_approval_round, expected_task_version, actor_id, organization_id, workspace_id, payload, payload_hash, correlation_id, trace_id, expires_at, created_at`。

约束：`(tenant_id, command_id)` 唯一；同 ID 异 hash 冲突；actor 和作用域来自服务端 ActorContext，不信请求体。

### `command_receipts`

关键字段：`tenant_id, command_id, receipt_sequence, phase, result_code, result_summary, run_id, run_generation, accepted_at, completed_at, source_event_id`。

约束：追加写；`(tenant_id, command_id, receipt_sequence)` 唯一；同一 source event 幂等；最终 `completed/rejected` 只有一个。接收、处理与业务完成分开。

## 5. 补参与审批

### `input_requests`

关键字段：`tenant_id, id, task_id, round, schema, baseline_input_digest, assignee_principal_id, deadline_at, close_reason, closed_at, created_at`。

约束：`(tenant_id, task_id, round)` 唯一；schema/基线不可覆盖；关闭单向追加。

### `input_revisions`

关键字段：`tenant_id, id, task_id, request_id, round, revision, submitted_by, values, input_digest, artifact_references, created_at`。

约束：`(tenant_id, request_id, revision)` 唯一；append-only；Artifact 引用同租户/空间；旧轮次不能成为新轮次输入。

### `approvals`

关键字段：`tenant_id, id, task_id, approval_type, created_at`。稳定审批身份，与轮次分离。

### `approval_rounds`

关键字段：`tenant_id, approval_id, round, target_action, subject_digest, input_revision_id, artifact_version_reference, risk_level, approver_principal_id, escalation_principal_id, deadline_at, child_workflow_id, child_run_id, status_view, created_at`。

约束：`(tenant_id, approval_id, round)` 唯一；subject digest/目标不可覆盖；`status_view` 是投影，不作为授权布尔值。

### `approval_decisions`

关键字段：`tenant_id, id, approval_id, round, command_id, decision, conditions, decided_by, authorization_result, policy_versions, decided_at`。

约束：每轮至多一个获胜决定；决定为 `approved/rejected/changes_requested/conditionally_approved/timed_out`。conditions 只允许固定 schema；`authorization_result` 记录核验事实，不接受客户端布尔值。

## 6. Schedule

### `schedule_bindings`

关键字段：`tenant_id, id, business_key, organization_id, workspace_id, temporal_schedule_id, employee_release_id, service_principal_id, status, current_revision, version, created_by, created_at`。

约束：Temporal Schedule ID 全局唯一；binding 租户内业务键唯一；默认 `paused`；`enabled` 必须来自显式授权操作。

### `schedule_revisions`

关键字段：`tenant_id, schedule_id, revision, spec, time_zone, start_at, end_at, overlap_policy, catchup_window_seconds, max_backfill_occurrences, input_manifest, input_digest, created_by, created_at`。

约束：append-only；overlap 仅 `skip/buffer_one`；catch-up/backfill 有配置上限；更新只推进 binding.current_revision，不改历史 Task。

### `schedule_occurrences`

关键字段：`tenant_id, schedule_id, occurrence_key, scheduled_at, trigger_kind, task_id, workflow_id, run_id, result, created_at`。

约束：`(tenant_id, schedule_id, occurrence_key)` 唯一；同一 occurrence 重复触发只关联原 Task；手动新执行与原 occurrence 重试使用不同 trigger kind。

## 7. 执行投影与 Timeline

### `execution_projections`

关键字段：`tenant_id, task_id, state, detail_code, namespace, workflow_id, run_id, run_generation, run_sequence, chain_sequence, input_round, approval_round, progress, source, source_event_id, observed_at, synchronized_at, sync_status`。

约束：Task 一行 current view；更新必须满足更高 `(run_generation, run_sequence)`；同 source event 幂等；旧 Run/迟到 Activity 不覆盖。`state` 不作为唯一键。

### `execution_timeline_events`

关键字段：`tenant_id, task_id, chain_sequence, run_id, run_generation, run_sequence, event_type, summary, source, source_event_id, occurred_at, observed_at`。

约束：`(tenant_id, task_id, chain_sequence)` 和 source event 唯一；append-only；summary 脱敏。相同 event type 可跨轮次重复。

## 8. Activity、副作用与补偿

### `activity_operations`

关键字段：`tenant_id, operation_id, task_id, operation_type, target_type, target_id, request_hash, state, external_receipt, result_digest, first_run_id, completed_run_id, attempt_count, outcome_verified_at, created_at`。

约束：`(tenant_id, operation_id)` 唯一；同 ID 异 request hash 冲突；attempt/run 不是幂等键。状态只描述操作事实：`claimed/applied/outcome_unknown/failed/compensating/compensated/compensation_pending`。

### `compensation_receipts`

关键字段：`tenant_id, compensation_operation_id, original_operation_id, task_id, action, request_hash, result, result_digest, performed_by, performed_at, failure_code`。

约束：补偿 operation ID 唯一；append-only；重复补偿返回原回执；Artifact/Evidence 历史不物理删除。

## 9. 迁移切分与降级

S1 计划线性迁移：

1. `0010_m2_employee_releases_tasks`：最小快照、Task、执行链/Run、dispatch。
2. `0011_m2_commands_approvals`：命令回执、补参、审批。
3. `0012_m2_schedules_execution`：Schedule、occurrence、投影/timeline、Activity/补偿。
4. 必要的数据库角色授权和不可变触发器随对应 revision 建立，不另建旁路 migration。

空库→M2、M1→M2、隔离 M2→M1→M2 都必须通过；M1 既有表/数据摘要保持。downgrade 会删除 M2 新事实，必须先生成备份并确认没有活跃 M2 Workflow；生产优先前向修复。迁移脚本不得查询 Temporal 决定业务步骤。

## 10. S1 数据反例

- 不存在、撤销、checksum 错误、workflow 不兼容和异租户 EmployeeRelease 均拒绝。
- production 环境拒绝验收导入和使用验收快照启动。
- Task 跨租户 employee/input/owner/workspace 引用由应用和数据库共同拒绝。
- 快照、InputRevision、Decision、Timeline、Receipt、Evidence 不可覆盖/删除。
- 普通应用角色不能直接改 execution projection、run 关闭事实或 operation 结果。
- 同幂等键异参数、同 command ID 异摘要、旧 Run 高墙钟和 UUID 排序伪造均不能覆盖真实事实。

## 11. S6 实施补记：实际 Worker 构建证据

员工快照的 `workflow_build_id` 是不可变实现身份，不能用它冒称实际执行 Worker 的 SDK `build_id`。S1 首 Run 的旧 `worker_build_id` 曾保存快照身份；S6 不覆盖旧记录或补造历史，而以独立原生事实纠正观测口径。执行详情将该旧字段明确标为 deprecated；新增 `workflow_build_id` 从 Task 已绑定的 EmployeeRelease 读取，每个 Run 的 `worker_build_observations` 才是实际运行证据，空列表表示未观察到。

新增 `workflow_worker_build_observations`：`tenant_id, task_id, run_id, event_id, build_id, observed_at`。主键为精确租户/Task/Run/原生事件；同键异构建/时间冲突，不可 UPDATE/DELETE。组合外键指向同租户同 Task 的 Run，不能将另一 Task 的真实 Run 当作自己的构建证据。reconciler 只核验 Started 的 Task/类型/队列和原生 WorkflowTaskCompleted 构建事件后追加；不改变执行投影、审批、路由或 Workflow 步骤。

`0014` 承认 native continued_as_new 关闭，`0015` 追加构建观测，`0016` 强化组合 Run 外键；这三个 S6 revision 线性接续 S5，不重写既有迁移。空库允许往返；已有续 Run 关闭记录时 0014 的旧关闭约束拒绝降级，已有构建证据时 0015/0016 拒绝删除或削弱事实约束，事务回滚保留版本/记录。只在新建隔离临时库验证降级，既有任务库只前向升级。SQL 迁移 fixture 不作为真实执行或 Continue-As-New 证据。
