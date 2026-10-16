# GridCrew M2 API 与权限矩阵

状态：S0 冻结  
日期：2026-09-22

M2 沿用 `/api/v1`、OIDC BFF Session、service bearer、CSRF、Origin、统一 ErrorEnvelope、范围裁剪、cursor 和 Idempotency-Key 规则。浏览器不能直连 Temporal，不能提交可信 actor、tenant、Namespace、Workflow type、Task Queue、run_id 或业务 status。

## 1. 权限动作

| 动作 | 典型主体 | 额外约束 |
|---|---|---|
| `employee_release:import_acceptance` | tenant_admin / 受控验收服务 | 仅 `development`/`test`（验收运行使用 `test`）；`production` 拒绝；不激活员工 |
| `employee_release:read` | tenant_admin、范围内 member/service | 同 tenant、员工可见、不可读取快照敏感正文 |
| `task:create/read/cancel` | 范围内 member/service | workspace/organization scope；cancel 只是请求 |
| `task:provide_input` | 明确责任人或受控代理 | 当前轮次、schema、期限、再鉴权 |
| `approval:read/decide` | 指定审批人/升级责任人 | 禁止未授权自审批、跨租户和旧轮次 |
| `task:recover` | 受控 operator | 预定义动作、非空原因、不能改状态/绕审批 |
| `schedule:read/manage/enable/trigger/backfill` | 专属计划管理员/服务 | manage 与 enable 分离；backfill 有上限 |
| `execution:read` | task 可见主体 / audit_reader | 投影、链、timeline 同一范围裁剪 |
| `execution:operate` | 受控运维身份 | 无普通 HTTP Terminate/Reset；单独审计和手册 |

M1 基线角色新增权限时仍执行 grant-subset 和 scope 检查。`member` 不自动获得审批、计划管理或接管；`tenant_admin` 也不能跨租户、绕过审批或调用 Temporal 管理 RPC。

## 2. EmployeeRelease 与 Task

| 方法与路径 | 动作 | 成功语义 / 防护 |
|---|---|---|
| `POST /employee-releases/acceptance-imports` | `employee_release:import_acceptance` | 201；固定内置 Workflow、真实依赖/checksum；环境守卫；Idempotency-Key |
| `GET /employee-releases`、`/{id}` | `employee_release:read` | 只列范围内快照；撤销状态可见；不返回对象凭据 |
| `POST /tasks` | `task:create` | 202；Task 与 start dispatch 已提交，不声称 Workflow 已开始 |
| `GET /tasks`、`/{id}` | `task:read` | 列表/详情范围一致；返回投影来源、同步状态和真实执行链 |
| `GET /tasks/{id}/timeline` | `task:read` + `execution:read` | 按 chain_sequence；脱敏、分页；旧 Run 可追溯 |
| `GET /tasks/{id}/execution` | `execution:read` | 真实 namespace/workflow/run/build 引用；不暴露管理凭据 |
| `GET /tasks/{id}/commands/{command_id}/receipt` | 命令对应动作或 `task:read` | persisted/accepted/processing/completed/rejected/unknown 分开 |

`POST /tasks` 请求只包含 employee release、goal、输入 ArtifactVersion 引用、风险和业务幂等键；actor/tenant/scope 由服务端会话构建。异租户或不可见引用按 M1 防枚举规则返回 404/403，不泄露存在性。

S6 构建维度补记：`GET /tasks/{id}/execution` 的 `workflow_build_id` 来自已绑定的不可变 EmployeeRelease；各 Run 的 `worker_build_observations` 返回实际 native WorkflowTaskCompleted 的 event_id/build_id/observed_at。空列表表示尚未观察到，不回填快照版本或当前配置。旧 `worker_build_id` 为兼容保留并标记 deprecated，不能作为 runtime build 证据；新字段沿用 execution:read 与原 Task 范围授权，不提供任意 Run/构建写入入口。

S7 查询显示补正：上述实现路由一直为单数 `/execution`，此处修正文档路径笔误，不增加或改名 HTTP 入口。沿用 Task/read 与 execution:read 范围检查后，API 只读 Query 精确 current_run_id；命名空间、Workflow 类型/队列、Run 代际或响应不匹配时返回 `query_status=unavailable`。新增兼容字段 `query_status/live_phase/query_observed_at` 与原持久化投影分开；已记录关闭的 Run 为 `closed`、不查询。失败保留带时间的原投影，不假装实时成功，不回写状态，不把 Query 的 issued sequence 当命令并发版本。生产连接复用已有配置身份，浏览器仍不直连 Temporal。

S8 整改补记（2026-10-06）：独立审查发现上述既定 timeline 路由此前缺失；经用户批准补齐原范围，只读现有真实 `ExecutionTimelineEvent`，不创建第二套执行状态。两项读权限及任务实际范围全部通过后才查询；`limit` 为 1—100（默认 50），游标绑定任务和已存在的链序号，按 `chain_sequence` 升序，返回 `items/total/next_cursor`。公开字段仅含事件/任务 ID、链序号、Run ID/代际/序号、事件类型、来源和发生/观测时间，不返回任意 summary、原始 History payload 或对象凭据。Web 从此入口加载真实时间线及下一页。命令回执路径同时按既有实现补记 `/receipt` 后缀，不更改该入口。

## 3. 补参、审批、取消和恢复

| 方法与路径 | 动作 | 必填并发/审计信息 |
|---|---|---|
| `POST /tasks/{id}/input-requests/{round}/revisions` | `task:provide_input` | command_id、expected round、schema values、原因；202 receipt |
| `GET /tasks/{id}/input-requests` | `task:read` | 只读当前/历史轮次和责任人；不修改等待 |
| `GET /approvals`、`/{id}` | `approval:read` | 只列本人/授权范围；subject digest、轮次、期限 |
| `POST /approvals/{id}/rounds/{round}/decisions` | `approval:decide` | command_id、decision、固定 conditions、reason；202 receipt |
| `POST /tasks/{id}/cancel-requests` | `task:cancel` | command_id、expected projection version、reason；不直接返回 cancelled |
| `POST /tasks/{id}/recovery-commands` | `task:recover` | 仅 `reassign/confirm_receipt/retry_allowed_step/resume_compensation`；reason |

请求体中的 `execution_authorized`、任意 status、脚本、Workflow 方法名、Task Queue、actor_id 均拒绝。审批 HTTP 2xx 只表示命令持久化/被服务接收；业务决定以 receipt 和 Workflow 投影为准。

## 4. Schedule

| 方法与路径 | 动作 | 语义 |
|---|---|---|
| `POST /schedules` | `schedule:manage` | 创建 paused binding/revision；201，不自动启用 |
| `GET /schedules`、`/{id}`、`/{id}/runs` | `schedule:read` | 配置镜像、Temporal 同步状态、occurrence/Task 关联 |
| `GET /schedules/{id}/sync` | `schedule:read` | 授权后按需对照真实 Temporal 与配置镜像，返回观测时间和差异，不驱动执行 |
| `POST /schedules/{id}/revisions` | `schedule:manage` | If-Match/expected version；只影响未来发生 |
| `POST /schedules/{id}/enable` | `schedule:enable` | 显式授权、再鉴权和 Audit；202 receipt |
| `POST /schedules/{id}/pause`、`/resume` | `schedule:manage` / `schedule:enable` | 不取消已运行 Task；竞争结果可查询 |
| `POST /schedules/{id}/trigger` | `schedule:trigger` | 新手动 occurrence；与重试旧 occurrence 区分 |
| `POST /schedules/{id}/backfills` | `schedule:backfill` | 明确起止、数量/窗口上限；禁止无界 |
| `DELETE /schedules/{id}` | `schedule:manage` | 停止未来触发；不删除历史、不声称取消运行中 Task |

客户端只能选择 `skip/buffer_one`。未知时区、结束早于开始、超 catch-up/backfill 上限、`allow_all/buffer_all` 和未授权 enable 均拒绝。

## 5. Artifact/Evidence 与执行结果

M2 复用 M1：

- `GET /artifacts/{id}/versions/{version}/content` 每次重新执行 `artifact:download` 与 workspace scope 授权，返回 checksum、`attachment`、`nosniff`、`no-store`。
- Evidence 读取独立要求 `evidence:read`；ArtifactEvidenceLink 不传播权限。
- Task 详情只给受控引用，不返回 object key、S3 凭据或原始 History payload。
- 补偿不会物理删除输出/Evidence；追加 revoked/abandoned 事实。

## 6. 状态码与错误码

| 场景 | HTTP | error code |
|---|---:|---|
| 未认证/会话失效 | 401 | `GC-AUTH-*` |
| 无动作或范围权限 | 403 / 防枚举 404 | `GC-AUTHZ-*` |
| schema、轮次、时区、载荷非法 | 422 | `GC-M2-VALIDATION-*` |
| expected version/轮次/同键异参冲突 | 409 | `GC-M2-CONFLICT-*` |
| Temporal/S3/DB 暂不可用 | 503 | `GC-DEPENDENCY-*` |
| 调用结果不确定 | 202 + receipt 或 503（创建前失败） | `GC-M2-OUTCOME-UNKNOWN` |
| 命令已持久化 | 202 | receipt phase=`persisted` |
| 业务命令被 Workflow 拒绝 | 200 receipt 或查询结果 | phase=`rejected` + 安全原因码 |

超时不能推断未执行。调用方必须用同一 command/idempotency key 查询；换 ID 重做由同键/目标冲突规则拒绝。

## 7. 安全反例矩阵

- 双租户：Task/detail/list/count/timeline/command/approval/schedule/run/download 全路径防枚举。
- 双主体：发起人不能默认自审批；审批人失去成员/assignment 后 Update 被拒绝。
- scope：组织管理员不能访问不在子树的 workspace Task；workspace 成员不能越过 workspace。
- session：Cookie 写请求缺 CSRF/Origin 拒绝；service bearer 不接受浏览器 cookie 权限。
- immutable refs：撤销快照阻止新 Task，不改变历史 Task；运行前再鉴权仍可能阻断副作用。
- management plane：普通 API 不暴露 Terminate/Reset/任意 Signal/Workflow ID；Temporal UI/CLI 不是业务授权旁路。
- acceptance import：production、未知 Workflow、假依赖、checksum 不匹配和自动 active release 均拒绝。

## 8. 最小界面边界

Web 只增加 M2 验收所需页面：真实快照/文件选择与任务发起、任务投影/timeline/receipt、补参、另一用户审批、取消、Schedule 管理/运行、结果下载和 Evidence 摘要。刷新与重登必须从 API 读取真实事实；不使用 Mock Service Worker、静态结果或浏览器直连 Temporal/数据库。
