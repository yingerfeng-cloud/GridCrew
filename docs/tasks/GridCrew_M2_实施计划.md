# GridCrew M2：Temporal 可靠执行内核实施计划

版本：V1.0  
状态：S0—S3 已完成；S4 待开始；未进入 S8/M3
开工日期：2026-09-22  
输入提交：`a841bb79038a735da8e6e56d91679c23de220242`（M2 任务书与验收标准）  
M1 验收基线：实施候选 `18d74d2`，独立验收收口 `2e7e458`

权威执行范围仍是 [M2 正式任务书](GridCrew_M2_Temporal可靠执行内核正式任务书.md)；本计划记录 S0—S7 的阶段状态、决策、验证和交接，不缩减正式任务书。S8 必须在候选提交冻结后由独立上下文执行，本计划不把实施自测写成独立验收。

## 1. 开工与 S0 结论

- 用户于 2026-09-22 明确授权执行整个 M2，并要求严格按 S0→S7、每阶段通过门禁和单独提交；S7 后冻结并停止，不进入 M3。
- 开工时 `main` 位于 `a841bb7`，工作区干净；M1 已独立验收通过。S0 首次基线命令因受限沙箱不能启动官方 Temporal 测试服务，使用允许本机子进程的同一命令复验后全绿，不是代码失败或测试跳过。
- ADR-012 的 M2-D01 已关闭：只前置最小不可变运行快照和受控验收导入；不激活员工、不建完整发布平台、不创建假 Skill/模型/工具引用。
- 既有 Temporal Server `1.31.2`、Python SDK `1.30.0`、PostgreSQL `18.4` 能支撑 M2，无需新增/升级依赖。
- S0 未发现与任务书、架构基线或 ADR 冲突，不需要新增 ADR。

S0 输出提交为 `e4a9358`（`docs(m2): freeze S0 execution design`）。

## 2. 冻结设计索引

| 主题 | 决定 | 权威细节 |
|---|---|---|
| 执行权威 | Temporal History 决定步骤/等待/重试/取消/补偿；PostgreSQL 仅业务事实、传输事实和投影 | [M2 架构设计](../architecture/M2_ARCHITECTURE_DESIGN.md) |
| 最小快照 | 同一 EmployeeRelease 模型；真实 ID/checksum/workflow/schema；只允许 development/acceptance 导入 | [M2 数据模型](../architecture/M2_DATA_MODEL.md) |
| 唯一启动 | Task/dispatch/Audit/Outbox 同事务；稳定 workflow_id；超时 Describe 对账，同 ID 重送 | M2 架构设计第 3 节 |
| 命令 | command_id + 规范摘要；Update validator 确定性；授权/认领 Activity；跨 Run 持久回执去重 | M2 架构设计第 4 节 |
| 补参/审批 | 追加 revision/round；Workflow History 决定竞态；输入摘要变化使旧批准失效；副作用前再鉴权 | M2 架构设计第 5 节 |
| Schedule | Temporal Schedule；默认 paused；Skip/BufferOne；有限 catch-up/backfill；每次发生再鉴权 | M2 架构设计第 6.3 节 |
| 队列 | workflow/control/artifact 三条 M2 v1 队列，与 M0 Smoke 分离并复用三个 Worker 进程 | M2 架构设计第 2 节 |
| 投影排序 | `(run_generation, run_sequence)` + `chain_sequence`；不比较 UUID/墙钟/状态文本 | M2 架构设计第 8 节 |
| Worker 更新 | 兼容代码先行、稳定 patch ID、Replay 后停旧 Worker；build_id 可观测；S6 真实跨版本续跑 | M2 架构设计第 9 节 |
| 灾备 | 暂停写入/Schedule、协调 GridCrew/Keycloak/S3/Temporal 切点、只恢复至空隔离目标 | M2 架构设计第 11 节 |
| API/权限 | 真实 OIDC、server-derived ActorContext、命令回执、专属计划/审批/接管动作、管理面隔离 | [M2 API 与权限矩阵](../architecture/M2_API_PERMISSION_MATRIX.md) |

## 3. 阶段提交与串行门禁

| 阶段 | 状态 | 预期阶段提交主题 | 进入下一阶段的硬门禁 |
|---|---|---|---|
| S0 设计冻结 | 已完成：`e4a9358` | `docs(m2): freeze S0 execution design` | M1 check 全绿；SDK 探针全绿；M2-01 通过；19 项均有证据计划 |
| S1 领域与契约 | 已完成：`2ee3b56` | `feat(m2): complete S1 domain contracts and migrations` | M2-02、M2-13 数据/权限部分；迁移往返和反例全绿 |
| S2 正式任务闭环 | 已完成：`1f384f3` | `feat(m2): complete S2 reliable task delivery` | M2-03/04 及 09/12/14 基础；真实文件/History/输出一致 |
| S3 补参与审批 | 门禁通过；阶段提交见 Git 历史，确切 hash 由 S4 开工记录回填 | `feat(m2): complete S3 input and approval commands` | M2-05/06/07 及 11/16/18 对应部分；竞态/重启全绿 |
| S4 定时执行 | 未开始 | `feat(m2): complete S4 Temporal schedules` | M2-08 及计划权限/UI；真实 Schedule/重叠/补跑全绿 |
| S5 故障与接管 | 未开始 | `feat(m2): complete S5 failure compensation and recovery` | M2-03/07/09—12 故障部分；无未知副作用被误报 |
| S6 兼容与恢复 | 未开始 | `feat(m2): complete S6 replay observability and recovery` | M2-05/12/15—17；真实历史、跨 build、空目标恢复全绿 |
| S7 集成与候选 | 未开始 | `chore(m2): freeze S7 acceptance candidate` | M2-01—19、0 skip/0 unexpected、新克隆/空卷；候选冻结 |
| S8 独立验收 | 明确不执行 | 由独立验收产生 | 本轮在 S7 后停止；不得自称 M2 正式验收通过 |

每阶段先更新本文件的状态、输入/输出提交、修改清单、命令/退出码、证据 ID、决策、遗留和下一阶段前置，再提交。阶段提交后，下一阶段负责记录上一阶段确切 hash。

## 4. S1—S7 实施包

### S1：领域、事实与契约

- 扩展纯 Domain/Application DTO/ports，不引入 Temporal/ORM 依赖。
- 线性新增 `0010`—`0012`，实现快照、Task/执行引用、dispatch、命令、输入/审批、Schedule、投影、operation/补偿事实。
- 实现受控验收快照导入/解析、production fail-closed、固定 action 与 schema/OpenAPI/TS。
- 验证空库、M1 升级、隔离降级再升级、M1 数据摘要、数据库应用身份和跨租户/不可变反例。

### S2：正式任务纵向闭环

- 注册 `DigitalEmployeeTaskWorkflow` 和 M2 三队列；M0 Smoke 保持原名/队列。
- 实现 Task 创建事务、dispatcher 认领、稳定 Workflow ID、启动对账和真实执行引用。
- 真实读取 M1 ArtifactVersion 字节，校验 SHA-256/schema，计算摘要/统计，生成 JSON ArtifactVersion 与来源 Evidence。
- 将可信执行事实、Audit/Outbox/Artifact/Evidence 在可解释事务边界落库；注入提交前后和回执丢失故障。

### S3：补参、审批与受控命令

- 实现 InputRequest/Revision、`HumanApprovalWorkflow`、Query/Signal/Update 和持久回执。
- 覆盖批准、驳回、退回、条件批准、超时升级、多轮输入、旧轮次、并发相反决定和父子取消。
- 增量 API/生成契约/验收 UI；真实多用户 OIDC 和 Worker 停启后原任务续跑。
- 时间跳跃只验证长 timer/竞态；仍保留真实服务重启验证。

### S4：Temporal Schedule

- 实现 `ScheduledEmployeeWorkflow`、Schedule create/update/pause/resume/delete/trigger/backfill 和 occurrence 去重。
- 使用真实 Server 1.31.2 验证 SDK 时间跳跃服务不支持的 Schedule RPC、Skip/BufferOne、时区/有效期、有限 catch-up/backfill 和触发竞争。
- 计划默认 paused，enable 独立授权；撤销员工/服务身份后新发生 fail closed；数据库无定时扫描。

### S5：故障、取消、补偿与接管

- 固化 Activity timeout/retry/heartbeat/error 分类；有副作用先查 stable operation receipt。
- 注入 Worker、DB/S3、回执丢失、迟到 attempt、乱序/重复投影、审批/计划竞争。
- 真实补偿一个已落地 Artifact 操作，验证重复补偿和补偿失败后的预定义恢复命令。
- cancel 与 terminal、Terminate 风险、outcome unknown 和 terminal reconciliation 分开。

### S6：历史、发布兼容、可观测与灾备

- 建立 Continue-As-New 阈值、有界状态/去重、四类真实 History 样本和 Replay 门禁。
- 旧等待/审批任务跨 Worker build 继续；不关闭确定性检查。
- 打通实际 Trace/低基数指标、优雅退出和积压/失败/投影落后告警证据。
- 协调备份 GridCrew/Keycloak/S3/Temporal，在空隔离环境恢复完成、等待、审批和待补偿任务，并保持 Schedule 不双跑。

### S7：集成收口与候选冻结

- 完成最小真实浏览器闭环和 `python scripts/gridcrew.py verify-m2`，缺依赖/skip/意外 xpass 失败。
- 全新克隆、锁定安装、独立 Compose/Namespace/空卷执行 M0/M1/M2、集成、浏览器、安全/许可证/契约/架构/恢复全门禁。
- 生成 `GridCrew_M2_执行与验收报告.md` 和 20 项证据索引；记录远程 CI 实际状态。
- 清理只属于本轮的资源，固定候选提交，Git 干净并停止实施。S8 之前不再加功能。

## 5. M2-01—20 证据追踪计划

| 编号 | 阶段 | 自动化/运行证据 | S0 状态 |
|---|---|---|---|
| M2-01 | S0/S7 | 基线/导入边界、三 Workflow/队列注册、依赖锁、范围扫描 | S0 通过：D01/设计/SDK 探针；S7 待总核 |
| M2-02 | S1 | 迁移往返、model drift、快照解析/不可变/撤销/跨租户/production 反例 | S1 通过：真实 PostgreSQL 18.4 往返、零漂移、不可变/单向撤销、受控导入与 production fail-closed |
| M2-03 | S2/S5 | 提交前后、start 成功丢回执、HTTP timeout、补送竞态、同键异参 | 已规划 |
| M2-04 | S2 | 真实输入字节/hash → 计算 → 输出字节/hash → Evidence → History close | 已规划 |
| M2-05 | S3/S6 | Query 只读、Signal/Update 回执、重复/并发/续 Run 命令 | S3 消息/回执/幂等与并发通过；跨 Run 续接归 S6 |
| M2-06 | S3 | 多轮补参、旧轮次/权限撤销/超时竞态、Worker 重启 | S3 通过：真实多轮、新摘要、过期/并发、Worker 停启 |
| M2-07 | S3/S5 | 五类审批结果、自审批/越权/重审/再鉴权/父子取消 | S3 五类结果、权限与取消竞态通过；故障补偿归 S5 |
| M2-08 | S4 | 真实 Schedule、Skip/BufferOne、时区/有效期/catch-up/backfill/竞态 | 已规划 |
| M2-09 | S2/S5 | retry/heartbeat/timeout/cancel/late attempt、已落地丢回执 | 已规划 |
| M2-10 | S5 | 等待/执行/副作用后取消，真实补偿、补偿失败恢复 | 已规划 |
| M2-11 | S3/S5 | 预定义接管动作 + reason/auth/receipt；任意改状态/脚本拒绝 | S3 仅补参/审批受控命令通过；故障恢复动作归 S5 |
| M2-12 | S2/S5/S6 | 重复/乱序/多轮同状态/旧 Run/publisher/DB 中断/终态对账 | 已规划 |
| M2-13 | S1—S7 | 双租户多主体全路由、Worker/管理面反例 | S1 数据/权限部分通过：复合租户外键、应用角色 append-only 权限；全路由/Worker/管理面待后续 |
| M2-14 | S2—S7 | Artifact/Evidence/Audit/Outbox/hash/审批/回执关联与不可覆盖 | 已规划 |
| M2-15 | S6 | 实际 Trace/指标/日志脱敏/健康/优雅退出/积压发现 | 已规划 |
| M2-16 | S3/S6 | Replay、时间跳跃、Continue-As-New、跨 Run 去重、跨 build 续跑 | S3 当前 History Replay/时间跳跃通过；旧构建续跑和历史样本归 S6 |
| M2-17 | S6/S7 | 含 Temporal 协调备份、空目标恢复、等待续跑/成果/补偿/Schedule | 已规划 |
| M2-18 | S3/S4/S7 | OpenAPI/TS、真实 OIDC 多用户浏览器、刷新/重登 | S3 契约与双用户审批浏览器通过；补参/取消/计划完整浏览器总门禁归 S7 |
| M2-19 | S7/S8 | M0/M1 回归、新克隆/空卷、全门禁 0 skip/0 unexpected | S0 M1 非集成回归通过；最终待 S7 |
| M2-20 | S8 | 独立审查/复验/清理/哈希/干净 Git | 本轮不执行；仅准备输入 |

## 6. S0 实际验证证据

执行日期：2026-09-22。验证对象：输入提交 `a841bb7` 加 S0 文档/能力探针工作树。

| 命令 | 退出码 | 结果 |
|---|---:|---|
| 锁定 SDK 本地 API 探针（Temporal Python 1.30.0） | 0 | Signal/Update/Query/Continue-As-New/Schedule Client/Replayer/time-skipping/Worker build/versioning API 均存在 |
| `.venv/bin/python -m pytest packages/py/temporal_workflows/tests/test_m2_sdk_capabilities.py -q` | 0 | `2 passed`；真实 Update validator/handler、Query、Signal、Continue-As-New、History Replay、build_id |
| `python scripts/gridcrew.py check`（固定 Node/pnpm/uv cache；允许本机 Temporal test service） | 0 | 前端/TS `8 passed`；Python `146 passed, 27 deselected, 0 skipped`；Ruff/mypy/contracts/build/security/license/严格基线通过 |
| `git diff --check` | 待 S0 提交前复验 | 不允许空白错误 |

Schedule 真实 RPC 在官方时间跳跃测试服务返回 `UNIMPLEMENTED`，这是该测试服务的能力限制；SDK `Client.create_schedule` 与 policy 类型存在。S4 必须在真实 Server 1.31.2 上通过，S0 未宣称 Schedule 运行验收已完成。

基线 `check` 的 27 项 deselected 是显式 integration/e2e 标记，不是 skip；S7 的 `verify-m2` 必须在真实环境执行并要求 0 skip。现有 Vite 888.07 kB chunk 建议和 Starlette 上游弃用警告延续自 M1，不阻断 S0，也不在 M2 擅自升级依赖。

## 7. S0 修改、决策、遗留和交接

修改：新增本计划、M2 架构设计、数据模型、API/权限矩阵和锁定 SDK 能力探针；同步文档索引/当前状态。没有迁移、业务表、正式 Workflow、路由或部署变更。

决策：

1. 使用三条 M2 v1 队列并复用三个 Worker 进程；M0 Smoke 完全分离。
2. 使用 PostgreSQL 固定 dispatch + 技术 publisher 做跨系统可靠传输，但 publisher 不解释流程。
3. Workflow 命令用 Update + 持久回执 Activity 跨 Run 去重；不在 History 携带无界集合。
4. Worker 更新采用兼容代码/patch/Replay 先行；S6 真实验证前不依赖自动版本路由。
5. 完整 Schedule 实证延至 S4 真实 Server；不因测试服务缺 RPC 升级依赖。

剩余问题：无阻断项。非阻断技术风险是后续表/接口较多，S1 必须按 `0010`—`0012` 分组并通过真实 PostgreSQL 约束/迁移门禁，不允许用 SQLite/Mock 缩减。

S1 前置条件已满足并完成。S1 没有注册正式 Workflow、没有启动业务任务，也没有把数据库表或验收导入接口冒充任务闭环。

## 8. S1 实际交付与验证证据

执行日期：2026-09-22。输入提交：`e4a9358`。输出提交：`2ee3b56`（`feat(m2): complete S1 domain contracts and migrations`）。

交付：

- 新增纯 Domain 执行事实和值对象；Domain 未引用 Temporal SDK、SQLAlchemy 或 FastAPI。
- 新增 Application 受控验收导入用例及固定工作流身份、schema、依赖清单、快照摘要、production fail-closed；新增 `employee_release:*`、`task:*`、`approval:*`、`schedule:*`、`execution:*` 固定 action，普通 member 只增加发布读取权。
- 线性新增 `0010_m2_employee_releases_tasks`、`0011_m2_commands_approvals`、`0012_m2_schedules_execution`，覆盖 Release/Task/执行链/dispatch/命令回执/补参/审批/Schedule/投影/operation/补偿事实；没有重写 M1 迁移。
- 新增 PostgreSQL store 和 EmployeeRelease 列表/详情/受控导入 API；生成 OpenAPI 与 TypeScript 契约。公共接口不接收执行状态、namespace、task queue 或任意 Workflow 类型。
- 新增领域、应用、迁移、租户约束、不可变/单向撤销、应用身份权限与幂等受控导入测试。

| 命令/门禁 | 退出码 | 结果 |
|---|---:|---|
| M2 S1 单元/API 定向测试 | 0 | `29 passed`；包含组织范围列表先裁剪再计数反例 |
| Python 非 integration/e2e 全量回归（允许本机 Temporal test service） | 0 | `153 passed, 30 deselected, 0 skipped` |
| M1+M2 迁移与数据库约束联跑 | 0 | `10 passed`；包含空库→M2、M1→M2、M2→M1→M2、M1 数据保留、跨租户/不可变/权限/导入反例 |
| `alembic check` 对 PostgreSQL 18.4 | 0 | `No new upgrade operations detected` |
| `pnpm check` | 0 | 生成契约可复现；TypeScript/前端 `8 passed`；lint/typecheck/build 通过 |
| `ruff format --check .`、`ruff check .`、`mypy .` | 0 | `157 source files` 类型检查通过 |
| `python scripts/gridcrew.py check`（允许本机 Temporal test service） | 0 | TS/前端 `8 passed`；Python `153 passed, 30 deselected, 0 skipped`；Ruff/mypy/contracts/build/security/license/严格基线通过 |

S1 数据库实证使用已有隔离 `gridcrew_test`（PostgreSQL `18.4`）及独立 migrator/application 身份。初次 drift 检查发现 `workflow_execution_runs` 复合主键与同列唯一约束重复；在 S1 内移除冗余约束后复查为零漂移。降级至 M1 会删除全部 M2 表及其中数据，因此正式降级前必须先备份 M2 数据；迁移测试只使用可清理隔离库。

决策：

1. `EmployeeRelease` 保存完整不可变快照和规范 SHA-256；policy references 使用真实 `(tenant_id, policy_id, version)` 外键，不创建占位依赖。
2. 验收导入只在 `development`/`test` 开放，服务端固定唯一 M2 文件核验工作流身份；生产环境在授权和写库前拒绝。
3. Release 只允许从 executable 单向撤销，撤销后整行不可再改写；S1 不增加激活员工或完整发布 API。
4. 执行、命令、审批、计划和 operation 表当前只是事实/约束；业务推进仍等待 S2—S5 的 Temporal Workflow/Activity，不在数据库中实现状态机。
5. 三段迁移按依赖域拆分且保持线性；M1 的 `active_release_id IS NULL` 约束不在 S1 偷改，正式 Task 直接冻结 `employee_release_id`。

遗留：无 S1 阻断项。Vite chunk 建议和 Starlette 上游弃用警告延续自 M1；未升级依赖。受控导入尚未用于正式执行，三类正式 Workflow、队列消费者、Task API/投影/Artifact 闭环属于 S2 及后续。

S2 前置已满足：S1 阶段提交完成且工作区干净；已回填 S1 确切 hash。S2 复用固定的 Release、Task、dispatch 和执行链事实，未新增第二套执行权威，也未提前实现 S3 补参/审批。

## 9. S2 实际交付、决策与验证证据

执行日期：2026-09-23。输入提交：`2ee3b56`。输出提交：`1f384f3`（`feat(m2): complete S2 reliable task delivery`）。

交付：

- 新增 Task 创建/列表/详情/执行详情 API、OpenAPI/TypeScript 生成契约、tenant/workspace 授权和生产环境验收导入拒绝。Task、输入引用、唯一启动 dispatch、Audit/Outbox 在同一 PostgreSQL 事务提交；响应在派发前明确为 pending。
- 独立 Dispatcher 进程认领、重验授权/运行快照、使用稳定 Workflow ID 启动或查找 Temporal、核对身份/Run，并从真实 History 关闭事实更新投影。M1 事件 publisher 保持独立；Agent/Tool/Artifact Worker 分别消费冻结的 workflow/control/artifact 队列，M0 Smoke 保留原队列。
- `DigitalEmployeeTaskWorkflow` 从可信输入事实读取真实 S3 文件字节，校验大小与 SHA-256，按固定 schema 生成确定性 JSON，核验写回字节，再提交 ArtifactVersion、Evidence、关联、ActivityOperation 和 TaskDeliverable。结果审计与 Outbox 同事务；History close 是终态事实来源。
- 对派发时的权限撤销、生产环境验收导入、无效引用 fail-closed 并留下拒绝审计；Temporal 引用暂时不可见时不擅自宣布成功。

| S2 门禁/证据 | 退出码 | 结果 |
|---|---:|---|
| 隔离 PostgreSQL 18.4 + SeaweedFS 4.47 + 真实 Keycloak 26.7.4 + Temporal SDK 测试服务：`pytest tests/integration/test_m2_task_delivery.py -q` | 0 | `8 passed, 0 skipped`；真实 OIDC Authorization Code/PKCE、浏览器会话、Task→文件字节→History/Run→输出 hash/Evidence、跨租户拒绝、同键重试/异参冲突、提交前冲突、启动后丢回执、HTTP 超时、双派发竞态、撤权和 production 拒绝 |
| S1 快照/租户/权限集成回归：`pytest tests/integration/test_m2_execution_facts.py -q` | 0 | `2 passed` |
| `alembic -c migrations/alembic.ini check`（隔离 PostgreSQL） | 0 | `No new upgrade operations detected` |
| `.venv/bin/python scripts/gridcrew.py check`（本地 Temporal 测试服务可启动） | 0 | OpenAPI/TS 可复现；前端/TS `8 passed`；Python `153 passed, 38 deselected, 0 skipped`；Ruff/mypy/安全/许可证/严格基线通过 |
| `git diff --check` | 0 | 无空白错误 |

以上 `38 deselected` 是常规 check 明确不运行的 integration/e2e 标记，不是跳过；S2 的 8 项隔离集成用例另行执行且 0 skip。测试凭据均为临时假值，仅在本机回环测试容器使用，未写入仓库。S2 没有增加或升级运行依赖；新增 Dispatcher 是冻结架构要求的独立技术进程，已纳入工作区与 Compose 检查。架构检查曾发现控制 Activity 被放入 Agent Worker、派发误与 M1 publisher 合并，均在本阶段改为 Tool Worker 与独立 Dispatcher 后复验通过，没有更改架构基线。

决策：

1. 对同一个任务只使用稳定 Workflow ID；未知启动结果通过同 ID 再查/再送和 memo 身份核对恢复，不以数据库推演执行状态。
2. ActivityOperation 使用确定性 ID 与持久回执，成果提交和 Audit/Outbox 同事务；输出对象键只对应当前任务的版本化成果。
3. S2 仅交付固定的无需补参/审批文件核验；请求审批的 Task 明确拒绝，待 S3 正式命令与等待机制落地。
4. 查询不到已记录的 Temporal Run 时保持未知，不把 `NOT_FOUND` 当作终态；History 保留与投影滞后告警留给 S6。

遗留：无 S2 阶段阻断项。Activity 晚到/取消、重复乱序投影和真实补偿由 S5 验证；长等待、跨 build Replay、真实 Server 持久恢复及运行监控由 S3/S6 验证；最小真实浏览器 UI 与全新空卷总门禁由 S7 验证。S2 的基础投影和幂等证据不等于 M2-03/09/12/14 的最终合取验收。S3 前置：本阶段独立提交完成且工作区干净，回填 S2 确切 hash 后再开始补参与审批；不得把当前低风险文件核验扩展成通用 M3 发布能力。

## 10. S3 实施、门禁与交接记录

开工日期：2026-09-23。输入提交：`1f384f3`，开工时工作区干净。S3 仅实施冻结的补参/审批/命令与最小验收界面；S4 Schedule、S5 补偿、S6 灾备和 M3 发布能力均未进入。

关键实现约束：S2 无审批路径在 Workflow History 中已有固定 Activity 顺序，S3 的等待分支必须保持旧 History 可重放；有审批路径须在成果正式提交前由 Temporal 子 Workflow 作出决定，并在实际交付前重新核验权限与结构化条件。命令的数据库记录只承担事实/可靠传输，不能成为决定下一步骤的状态机。

2026-09-24 门禁结论：S3 实现和阶段检查通过；本节随 S3 单独提交。S4 只能在该提交形成、工作区干净并回填确切 hash 后开工。

- 修改清单：`packages/py/contracts` 的命令/审批/输入契约；`packages/py/application` 的授权命令、持久传输与 Task 创建边界；`packages/py/persistence` 的审批/补参 Activity、命令/回执、取消投影与交付再鉴权；`packages/py/temporal_workflows` 的父子 Workflow/Query/Signal/Update；`workers/{agent,tool,artifact,dispatcher}` 的正式队列与 Activity/Update 发送；`apps/api` 的服务端会话接口；`apps/web` 和 `packages/ts/contracts` 的最小待办/回执界面与生成契约；`tests`、`scripts/verify_m2_s3_integration.py` 及本阶段文档。未触碰 S4 Schedule、S5 补偿或 M3 能力。
- 实现与决定：InputRequest/Revision 和审批轮次只追加；审批对象摘要绑定输入和核验结果，退回后新轮次必须重新批准。命令先以 `command_id`/摘要和租户作用域持久化，Temporal Update 决定胜者；Query 严格只读，Signal 只通知、不代替业务决定。审计/Outbox 随已接受的审批/补参事实同事务写入。批准后、实际交付前重新核验当前权限和固定条件；普通 API 不暴露任意状态修改、脚本或 Temporal 管理调用。
- 竞态取舍：不可变事实表不用 `FOR UPDATE`，同一命令以事务级 advisory lock 串行，轮次行作当前关闭保护；移除 Task 冗余行锁解决迟到命令与交付的真实死锁。父流程取消以 Temporal close 为权威，投影关闭待办；与 Update 同到时允许命令发送结果暂时未知，由后续 Dispatcher 依据终态轮次/已接受事实形成完成或拒绝回执，不把“发送成功”等同“执行完成”。Temporal 对被取消 Update handler 发出 `TMPRL1102` 警告，测试明确核验最终回执和零重复交付，不隐藏该警告。浏览器在 HTTP 结果不确定时保留原 `command_id`、查询回执并使用同一 ID/请求正文重试。
- 真实集成证据：隔离 Compose 项目 `gridcrew-m1-m2s3` 上的 PostgreSQL 18.4、SeaweedFS 4.47、Temporal 1.31.2、Keycloak 26.7.4 和真实 Chrome；`scripts/verify_m2_s3_integration.py` 对 S2/S3 文件运行 24 项、0 skip 全通过。覆盖批准、驳回、退回补参后第二轮、结构化条件、一天超时升级、补参超时/迟到与 timer 同到、Worker 全部停启、父子取消和决定竞态、相反决定、自审批/异租户/撤权、成功后丢 Update 回执、同 ID 重复与异参冲突。逐项核对真实对象字节、Temporal 父子 History/Replay、SQL 决定/回执/Artifact/Evidence、审计和 Outbox；双 OIDC 用户的 HTTP/CSRF/刷新，以及真实浏览器审批/退出重登/权限隔离均通过。
- 时间跳跃证据：最终代码在 Temporal 时间跳跃测试服务运行基础批准、退回补参、超时升级、输入超时 4 项均通过；补参与 deadline 并发的独立第 5 项通过，没有真实睡眠一天。当前 S2 无审批 Activity 顺序与 `1f384f3` 相同，新增 Prepare 返回字段有默认值，S2 无审批真实 History 在当前 Worker 回放通过；跨旧 build 的归档真实 History/等待任务续跑仍是 S6 门禁，不在 S3 冒称完成。
- 代码/仓库检查：`ruff check`、`ruff format --check`、mypy 184 个源文件、Python 非集成 172 项/0 skip、Web 单元 8 项、OpenAPI/TS 重生成、Prettier/ESLint/typecheck/build、安全扫描、许可证门禁通过；`scripts/gridcrew.py check` 最终命令与退出码在本阶段提交前复验。Vite 大 chunk 和第三方 websocket/anyio 弃用提示为非阻断警告；隔离测试未启动 OTEL 收集器，采集器连接警告不作为观测能力验收（S6 负责）。

S3 阶段剩余阻断项：无。后续未完成项不在本阶段偷换：S4 真实 Schedule；S5 故障补偿/恢复命令；S6 跨 build/Continue-As-New、四类归档 History、观测/灾备；S7 完整新克隆空卷、浏览器和 20 项合取总门禁。S8 仍须独立上下文验收，S7 后冻结并停止，不进入 M3。

## 11. 停止条件

- 需要完整 M3 发布/装配、Agent Runtime、模型/工具/客户系统能力或改变核心版本时停止。
- 需要生产凭据、客户网络、高风险真实副作用、破坏现有容器/卷或放宽服务端权限时停止。
- 任一阶段门禁失败先修复复验；证据缺失不得进入下一阶段。
- S7 候选冻结后停止；不执行 S8，不进入 M3。
