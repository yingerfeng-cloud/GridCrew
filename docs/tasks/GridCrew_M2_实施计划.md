# GridCrew M2：Temporal 可靠执行内核实施计划

版本：V1.0  
状态：S0—S4 已完成；S5 未开始；未进入 S8/M3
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
| S3 补参与审批 | 已完成：`822dbff` | `feat(m2): complete S3 input and approval commands` | M2-05/06/07 及 11/16/18 对应部分；竞态/重启全绿 |
| S4 定时执行 | 已完成（本阶段独立提交） | `feat(m2): complete S4 Temporal schedules` | M2-08 及计划权限/UI；真实 Schedule/重叠/补跑全绿 |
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

S3 阶段剩余阻断项：无。S3 独立提交 `822dbff` 已形成，提交后工作区干净。后续未完成项不在本阶段偷换：S4 真实 Schedule；S5 故障补偿/恢复命令；S6 跨 build/Continue-As-New、四类归档 History、观测/灾备；S7 完整新克隆空卷、浏览器和 20 项合取总门禁。S8 仍须独立上下文验收，S7 后冻结并停止，不进入 M3。

## 11. S4 开工记录与待验证事项

开工日期：2026-09-24。输入提交：`822dbff`，开工时工作区干净。S4 只实现已冻结的 Temporal Schedule 定时任务、配置管理、权限/回执及最小界面；S5 补偿、S6 灾备和 M3 完整发布均未进入。

前置核对：已按 AGENTS.md 顺序复读任务书、M2 架构/数据/API 权限矩阵及 ADR-001/011/012。锁定的 Server 1.31.2 与 SDK 1.30.0 不升级；现有 `schedule_bindings`、`schedule_revisions`、`schedule_occurrences` 和专属 `schedule:*` 动作可复用。Temporal Schedule 是触发权威，数据库只能保存配置镜像、去重事实与查询投影，不能扫描 `next_run_at` 或成为第二个调度器。

当前待验证：先核实锁定 SDK/真实 Server 的触发标识、更新/暂停/补跑语义和测试入口；再实施默认 paused 的配置与显式 enable、每次发生再鉴权及稳定 occurrence→唯一 Task 绑定。必须用真实 Server 验证 Skip/BufferOne、catch-up 上限、手动触发/补跑、回执丢失与管理竞争，并补 API/浏览器权限反例和阶段总门禁。全部通过后才可单独提交 S4、进入 S5。

2026-09-24 S4 真实 Server 探针（`tests/integration/test_m2_schedule_sdk_probe.py`）：使用现有隔离 Compose 的 Temporal Server 1.31.2、锁定 Python SDK 1.30.0，`pytest -p scripts.pytest_no_skip` 结果 `8 passed, 0 skipped`。默认暂停的 Schedule 接受两次独立手动触发而仍保持暂停；两次发生有不同的 first-run ID 与带微秒的 `ScheduleInfo.recent_actions[].scheduled_at`，但可能在同一秒共用 Workflow ID。Workflow 的 `TemporalScheduledStartTime` 搜索属性被截成整秒，因此不能单靠 Workflow ID 或该属性认定发生唯一性。SDK 便捷 `trigger()` 每次会生成新请求 ID；以固定 `PatchScheduleRequest.request_id` 对同一触发命令重送两次，真实 Server 只产生一次 action。重复补跑同一时间窗会产生不同 first-run ID，却保留相同的整秒名义发生时间；正常周期动作的名义发生时间亦为整秒。故固定请求 ID 用于控制命令去重，`schedule_id + nominal_time` 用于周期/补跑逻辑发生去重，而手动新执行必须单独标识；不能把所有 Run ID 当成逻辑发生键。连续 11 次触发后 `num_actions=11` 而 `recent_actions` 仅留最近 10 条，证明它不能单独作为长期可靠的发生映射。真实阻塞 Workflow 上第二次触发按 `SKIP` 跳过，按 `BUFFER_ONE` 在首个完成后仅启动一个缓冲动作。每日 09:30 `America/New_York` 的真实匹配时间在 2026-11-01 DST 切换前后从 13:30Z 变为 14:30Z，本地时刻保持不变。溢出时的安全解析及同窗并发仍待设计/实证。探针不是 S4 门禁通过；尚无 Schedule 业务实现或 S4 提交。

已增加 S4 严格边界契约（`packages/py/contracts/src/gridcrew_contracts/schedules.py`），最小节奏为有界 interval 或指定 IANA 时区的 daily calendar，允许的 overlap 仅 `skip/buffer_one`，默认 paused 与显式 enable 仍须由后续服务端逻辑保证。契约拒绝未知时区、无时区有效期、逆序窗口、无界 catch-up/backfill 及不经审批的高风险任务；`13 passed`。这只是输入防线，不等于授权、真实 Schedule 持久化或执行闭环。S4 剩余：应用/持久化与 Temporal 控制传输、包装 Workflow、发生映射/再鉴权、API/界面、真实端到端和阶段总门禁。

已加入 `workers/dispatcher/src/gridcrew_dispatcher/schedule_spec.py` 的锁定 SDK 映射：有界 interval 或按本地时区的 daily calendar，显式 `SKIP/BUFFER_ONE` 与有界 catch-up，未加入 cron/抖动/无限并发。契约及映射合计 `15 passed`；全仓 mypy 增至 189 源文件通过。该映射尚未接上持久控制命令，因此不代表真实 Schedule 已由业务 API 管理。

阶段中途检查（当时的快照，后续结果见本节末）：S4 探针 `8 passed, 0 skipped`；Python 非集成 `187 passed, 62 deselected, 0 skipped`；全仓 Ruff 格式/检查、mypy 189 源文件、安全扫描、许可证门禁、严格源基线、`git diff --check` 均通过，OpenAPI/TypeScript 生成契约检查可复现且无漂移。初次非集成运行受沙盒限制，Temporal 时间跳跃服务启动报 `Operation not permitted`，按本机回环权限复验全绿；这是环境权限，不是掩盖测试失败。当时完整 `scripts/gridcrew.py check` 因默认 PATH 选中 Node 24.19.0/pnpm 11.19.0 而拒绝；随后已找到仓库内锁定工具链并完成全量检查，见后续记录。

实现约束补记：Schedule overlap 是对本次员工业务运行而不只是“创建 Task”这几毫秒生效；包装 `ScheduledEmployeeWorkflow` 若创建 Task 后立即结束，`SKIP/BUFFER_ONE` 虽在探针上成立，却会允许实际 Task 并行，不能作为 S4 完成。拟复用 S2 已授权、幂等的 Task 创建/独立启动路径：包装 Workflow 在 Activity 建立 Task 后，通过 Temporal timer + 短 Activity 查询该 Task 的 Temporal Workflow 终态，直到完成/失败/取消才结束自身；不读取数据库投影来驱动任务生命周期，也不持有长时间 Activity。这样既保持 Schedule 的 overlap 占用期覆盖真实业务运行，又不在数据库新增调度器或改变 S2 启动权威。此方案尚需真实 Server 故障/重叠验收；目前没有擅自修改 S2 启动路径或宣称重叠门禁已通过。

服务身份撤销边界修正：`SqlAuthorizationReader` 原先对 service actor 只检查 `Principal`/`TenantMembership`，未检查 `ServiceIdentity.status`，内部定时 Activity 可能在服务身份停用后仍得到授权快照。已补同租户 active ServiceIdentity 检查；隔离 PostgreSQL 18.4 + 真实 Keycloak 26.7.4 的 `test_oidc_service_identity.py` 实证 active 可加载、disabled 拒绝，`1 passed, 0 skipped`。首次运行因该旧测试把应用 DB URL 当迁移身份，Alembic 读取 `alembic_version` 遭拒；测试改为优先使用独立 migrator URL 后复验通过，未提升应用数据库权限。后续 S4 occurrence Activity 仍须复用此实时授权，并补服务权限/员工撤销反例。

2026-09-24 创建与投递增量：应用层 `ScheduleService` 已按 `schedule:manage` 核验管理者、按 `task:create` 核验独立 active 服务身份，固定 Release/Artifact 版本与 checksum；SQL 原子写入默认 `paused` 的绑定、不可变 revision、稳定命令 ID/请求摘要、审计和 outbox，幂等重放只返回同一对象。API 已接入创建/单项/列表查询并重新生成 OpenAPI/TS 契约。独立 dispatcher 从命令表领取有租约的创建命令，核对命令内容与不可变 revision，再检查引用和服务授权，在真实 Temporal 中创建 paused Schedule；若请求结果不确定则按 Schedule ID + memo/action 指纹核验既有对象，异物身份隔离，回执落库。命令表仅传输控制变更，不扫描 `next_run_at`、不驱动业务发生。隔离 PostgreSQL 18.4 + Temporal Server 1.31.2 的 `test_m2_schedule_create.py`：`1 passed, 0 skipped`，覆盖暂停创建、幂等、审计/outbox、真实投递、创建成功后模拟回执丢失的重送核验，以及服务身份在创建后/投递前撤销。真实 Schedule 探针增至 `9 passed, 0 skipped`，新增创建重试与身份冲突反例。上述只证明创建控制链，尚未提供启用或周期 Task，不能当作 S4 门禁通过。

工具链纠正与阶段中途全量检查：仓库 `.tools/node/node-v24.18.0-darwin-arm64/bin`、`.tools/corepack`、`.tools/bin` 与 `.tools/uv-cache` 可提供锁定 Node/pnpm/uv。以这些路径运行 `scripts/gridcrew.py check`，在允许本机 Temporal 测试服务的环境中 `exit 0`：TS 合约/格式/lint/typecheck/test/build 全绿，Ruff 格式/检查全绿，mypy 194 源文件无问题，Python 非集成 `187 passed, 64 deselected`，安全/许可证/严格源基线全绿。此前默认 uv 缓存访问受沙盒限制、Temporal 本地测试服务启动受沙盒限制均通过仓库内缓存和受控本机权限解决；未变更依赖版本。TS 构建有既存 500 KB chunk 警告，非失败。现用 SDK 的严格类型检查要求两个既有集成测试改为按 ID 获取并显式指定 `result_type`；第一次未指定结果类型的真实回归产生 dict 而非契约对象，已修正，并以锁定前端工具链重跑 S2/S3 真实任务、审批及浏览器回归 `24 passed, 0 skipped`。未掩盖首次失败；S4 后续改动仍须重跑总门禁。

当前决策及剩余风险：Schedule 创建后必须显式 enable；在 `ScheduledEmployeeWorkflow` 与 occurrence→Task 稳定绑定、实时再鉴权、终态等待及 Skip/BufferOne 业务占用期验证完成之前不暴露启用动作。还缺 update/pause/resume/delete/trigger/backfill 的版本化控制与竞争回执、发生分类/重复补跑映射、Schedule 状态漂移查询、前端多用户实证。S4 未提交，S5/S8/M3 均未进入。

2026-09-24 发生链路增量：`ScheduledEmployeeWorkflow` 已注册到正式 Workflow 队列；受控 Activity 用真实 Temporal `ScheduleInfo.recent_actions` 的 first-run ID 核对本次动作，从服务端固定 revision 读取 Task 模板，按 `schedule_id + scheduled_at` 构造稳定业务发生键与 Task 幂等键，再走 S2 已实现的正式任务创建/独立启动链。包装 Workflow 用 Temporal timer 和短 Activity 核对真实 Task Workflow 关闭事实，直至 Task 完成/失败/取消才释放重叠占用；不靠数据库 `next_run_at` 驱动，也不把 Task 查询投影当作执行终态。若 Temporal 动作尚未索引则有界重试；超过最近动作窗口无法可信匹配时失败关闭，不臆造发生标识。Activity 若在 Task 事务提交后丢回执，先按稳定业务键核对固定范围、员工、输入和发起身份，再补 occurrence 关联；不因重试或重叠补跑创建第二任务。

真实隔离 PostgreSQL 18.4 + Temporal 1.31.2 + SeaweedFS 的 `test_m2_schedule_create.py` 再验 `1 passed, 0 skipped`：计划触发→包装 Workflow→固定版本 Task→真实文件核验与交付→Temporal Task 关闭→包装 Workflow 关闭；同一名义时间窗两次 backfill 对应不同 Temporal Run 却只有一个 occurrence/Task；服务身份停用后的新触发以 Workflow 失败结束，没有第二 occurrence；创建成功但回执不确定的重送仍恢复同一 Schedule；身份在创建后、投递前停用仍拒绝创建。上述测试含真实服务器和字节，不是 Mock。当前测试用 SDK 在暂停计划上直接 trigger/backfill 来隔离发生链路；正式版本化管理 API 尚未接通，因此不是完整 S4 验收。既有 Schedule SDK 探针 `9 passed, 0 skipped`。以仓库锁定工具链复跑 `scripts/gridcrew.py check` 为 `exit 0`：TS 全检查/构建、Ruff、mypy 196 源文件、Python 非集成 `187 passed, 64 deselected`、安全/许可证/严格源基线全绿。S4 真实集成单独运行，不把默认排除集成用例的 `check` 冒充阶段全验收。

未解风险：Temporal `recent_actions` 仅留最近 10 条，队列长期积压时当前实现会明确失败关闭，尚未证明丢失发生可安全恢复；backfill 动作在固定 Schedule action payload 中没有独立类别标记，当前 occurrence 暂记 `scheduled`，不能称“手动/补跑类别已完成”。显式 enable、配置更新/暂停/恢复/删除、手动命令稳定 request ID、有界补跑授权/数量、重叠策略覆盖真实业务运行的完整竞态、停用员工反例、状态漂移/运行列表和浏览器仍待完成；这些问题解决并全门禁通过前不提交 S4、不进入 S5。

2026-09-24 S4 控制命令增量：已加入版本化 `enable/pause/resume/delete`，API 返回 202 命令回执并提供受 `schedule:read` 控制的回执查询；服务在请求时核验管理动作、固定 Release/Artifact 与独立服务身份，dispatcher 在实际调用 Temporal 前再次检查发起人及启用/恢复所需服务权限。SQL 仅持久化配置事实、不可变请求、审计、Outbox、租约及回执，不自行触发业务时钟；绑定状态/版本只在 Temporal 已验证目标状态后原子推进。并发命令在前一条未获确认时返回冲突；同一幂等键/内容重放返回同一命令，不同内容拒绝；Temporal 修改先成功但 SQL 回执丢失时，固定命令 ID 与真实状态核验可恢复。`DELETE` 只停止未来触发，保留绑定、revision、occurrence 和已有 Task 历史。该传输未改变 Temporal 为唯一执行权威的冻结架构，也没有进入 S5。

验证证据：隔离 PostgreSQL 18.4 + Temporal Server 1.31.2 + SeaweedFS 的 `tests/integration/test_m2_schedule_create.py` 为 `1 passed, 0 skipped`，覆盖默认暂停、显式启用、暂停、恢复、删除、待处理命令竞争、回执丢失后的状态重送、服务身份撤销前的待处理恢复拒绝及既有真实 Task/文件与补跑去重链。API 四种状态路由/回执/必需幂等键的单元测试 `4 passed`；OpenAPI/TS 生成已更新并由合同漂移检查确认一致；`mypy .` 为 196 个源文件无错误，`git diff --check` 通过。真实测试第一次揭示 SDK 的 Schedule 描述中的 action 参数是编码 `Payload` 而非 dict，已改用锁定 data converter 解码并同时核对租户、Schedule 与 revision；第二次因隔离测试库保留前次失败的待处理命令，批量领取数量不是本用例独占，测试改为核对本命令回执而非假定全局队列空。阶段中途 `scripts/gridcrew.py check` 的 TypeScript、生成合同、构建均通过，Python 格式门禁曾因新代码换行不一致失败；已格式化并以单独 Ruff/mypy 复查，完整检查仍须重新执行，不能把中途结果写成全绿。

当前剩余：`revisions` 更新和 Temporal 竞争、版本化手动 `trigger` 与有界 `backfills`（含可审计的手动/补跑 occurrence 分类）、Schedule 运行记录/漂移查询、真实重叠与停用员工反例、最小计划管理界面及多用户浏览器、完整全仓/隔离门禁。S4 当前仍未提交；全部通过且书面证据齐备之后才允许单独提交并转入 S5。

随后修复格式与类型问题并使用仓库锁定工具链重新运行完整 `scripts/gridcrew.py check`：`exit 0`。生成合同、TypeScript lint/typecheck/test/build、Ruff、mypy 196 源文件、Python 非集成 `191 passed, 64 deselected, 0 skipped`、安全扫描、许可证和严格源基线均通过。`64 deselected` 是该入口按设计排除的 integration/e2e；上段真实集成另行执行。前端构建保留既存 500 KB chunk 警告，非失败。后续 S4 改动仍须重跑全部门禁。

2026-09-24 S4 配置修订增量：`POST /schedules/{id}/revisions` 已按 `schedule:manage`、`expected_version`、独立服务身份 `task:create`、真实 Release/Artifact 与范围核验受理不可变 revision，先记审计/Outbox/固定控制命令，不立即推进 `current_revision`。dispatcher 在执行前再次核验发起人和服务身份，以 Temporal `UpdateScheduleRequest` 的固定 request ID、Describe 冲突令牌及保留原 paused/enabled 状态实施；仅在核验新的 action revision、Schedule spec/policy 和状态后原子推进绑定版本。被拒绝且未触达 Temporal 的命令不会永久阻止后续安全控制；结果未知或身份漂移仍阻止后续命令，不能盲目覆写。已有运行仍携带旧 action revision，从各自不可变模板创建 Task。

锁定 Server 1.31.2 的真实修订试验首次返回 `memo updates are not supported on workflow-backed schedules`；未升级 SDK/Server，也未改架构。保留创建时的租户/Schedule/固定创建摘要 memo 作为所有权指纹，修订结果改由完整 action 输入与真实 spec/policy/状态等价核验；Temporal 会把日历范围由 list 规范化为 tuple，因此以协议值比较而非 Python 容器类型比较。隔离 PostgreSQL 18.4 + Temporal 1.31.2 + SeaweedFS 实测 `test_m2_schedule_create.py` 为 `1 passed, 0 skipped`：修订前已启动、但稍后才领取 Worker 的旧 occurrence 使用 revision 1 模板；修订成功后新 occurrence 使用 revision 2 模板和目标；模拟 Temporal 更新后 SQL 回执丢失，重送仍确认同一 revision；待处理修订阻止竞争控制，服务身份撤销拒绝待处理恢复，而被拒绝的恢复不妨碍获权删除并保留 Task 历史。API 修订路由和前述状态控制合计 `5 passed`；OpenAPI/TS 已重新生成；`mypy .` 为 196 源文件无错误。上述不替代待办的手动/补跑命令、重叠与多用户门禁，S4 未提交。

配置修订增量后的完整 `scripts/gridcrew.py check` 再验 `exit 0`：生成合同、TypeScript lint/typecheck/test/build、Ruff、mypy 196 源文件、Python 非集成 `192 passed, 64 deselected, 0 skipped`、安全扫描、许可证及严格源基线均通过；隔离真实集成另行 `1 passed, 0 skipped`。阶段尚未满足 S4 所有门禁，不据此提交或进入 S5。

S4 运行关联查询增量：`GET /schedules/{id}/runs` 先按 `schedule:read` 验证绑定可见性，再按租户和 Schedule ID 查询真实 `schedule_occurrences`，用数据库排序与有界游标分页返回 occurrence、Task、Workflow/Run 与结果；异租户即使知道 Schedule ID 也不能查到运行。API 单元测试中的 Schedule 路由为 `6 passed`，真实 PostgreSQL + Temporal + SeaweedFS 集成为 `1 passed, 0 skipped`，其中两条修订前/后的真实 Task 均能通过两页运行记录找回，异租户查询被拒绝。OpenAPI/TS 已再次生成，`mypy .` 196 源文件、Ruff 和 `git diff --check` 通过。尚未验证本次改动后的完整 `check`，也未完成手动触发/有界补跑的命令归属与类别区分；不能把 SDK 直接调用的探针当作管理 API 门禁。

S4 手动触发和有界补跑增量：`POST /schedules/{id}/trigger` 采用 `schedule:trigger` 专属权限、稳定控制命令 ID 和 Temporal `PatchScheduleRequest.request_id`；每条新命令固定一个带微秒的名义时间，Activity 依据真实 Schedule action 的 first-run ID/名义时间与已持久命令对应，使用 `manual:<command_id>` 作为独立发生键，同一幂等请求只返回旧回执。锁定 Server 1.31.2 的真实探针证明固定名义时间保留微秒，隔离真实端到端证明两条不同手动命令形成两条独立 Task、同一命令重放不形成第三条。`POST /schedules/{id}/backfills` 采用 `schedule:backfill` 专属权限、明确历史起止、最多 31 天的窗口和修订内 `max_backfill_occurrences`（1—100），发送前由真实 Temporal `ListScheduleMatchingTimes` 计算精确发生数；0 个或超限拒绝，不调用 Patch。补跑使用固定 request ID、仅 `Skip/BufferOne` 的冻结策略；历史名义时间仍以 `schedule_id + scheduled_at` 去重，查询投影把新补跑标为 `backfill`，与手动新执行分离。隔离 PostgreSQL 18.4 + Temporal + SeaweedFS 的同一集成文件 `1 passed, 0 skipped`：两个不同补跑命令覆盖同一历史时间，仅一个 occurrence/Task 且文件交付真实完成；超出配置上限的六次匹配返回拒绝回执，后续删除不受其阻塞。Schedule API 路由单测 `8 passed`、Ruff 与 `mypy .` 196 源文件通过；修正一次新增导入顺序后复验。控制投递在实际执行前再次核验管理者、服务身份、Release/Artifact，并核对 Temporal 中的动作 revision、spec、policy 和启停状态，不接受漂移后触发。OpenAPI/TS 和完整阶段门禁仍需本次变更后重跑；S4 未提交。

当前剩余：真实周期触发对业务运行时长的 Skip/BufferOne、catch-up/有效期与管理命令竞态、停用员工反例、`recent_actions` 仅十条的积压恢复策略、计划状态漂移查询、最小管理界面及多用户浏览器、完整隔离/全仓门禁；完成前不提交 S4、不进入 S5。

手动/补跑增量后的全仓 `scripts/gridcrew.py check`（锁定 Node/pnpm/uv）再次 `exit 0`：OpenAPI/TS 可重生无漂移，前端 lint/typecheck/test/build，Ruff，mypy 196 源文件，Python 非集成 `195 passed, 64 deselected, 0 skipped`，安全/许可证及严格源基线均通过。上述 `64 deselected` 不代表真实集成；Schedule 集成另行运行。第一次误用 `gridcrew.py contracts-generate` 被参数解析拒绝，随后使用仓库实际 `pnpm contracts:generate` 正确生成并经全仓检查确认；未把误用记为代码通过。

真实业务生命周期重叠门禁增量：在隔离 PostgreSQL + Temporal + SeaweedFS 的 `test_m2_schedule_create.py`，先让 Schedule 包装 Workflow 建立真实 Task，但故意暂缓 Task 启动投递；此时包装 Workflow 仍处于 Temporal running。`SKIP` 下第二条管理手动命令得到“Temporal 已接收”的回执，但 Server 的 `num_actions_skipped_overlap` 增加、`num_actions` 不增加，也不新增 occurrence；首个 Task 真正完成后包装 Workflow 才释放重叠槽。随后将同一计划修订为 `BUFFER_ONE`，在首个 Task 待投递期间连续再发两条控制命令，Server 仅在首个任务完成后启动一个缓冲 action，最终只新增两个而非三个 Task。该端到端用例在新增断言后 `1 passed, 0 skipped`，说明回执“已接收”与“已实际运行”必须由运行关联区分；不能把 ACK 误报成任务成功。此证据覆盖管理触发下的真实 Task 占用期，自动周期、catch-up 和停用员工仍须独立验收。

真实时钟驱动补验：又在同一隔离集成中创建一个仅在未来一个 UTC 分钟有效的 daily Schedule，默认 paused 后由显式 enable 命令开启，不调用手动触发或 backfill；等待真实 Server 到点启动包装 Workflow，验证 `scheduled_at` 等于目标分钟、`trigger_kind=scheduled`，再经正式 Task 投递和对象存储完成文件交付，随后删除 Schedule 而不删除已完成任务。增量集成 `1 passed, 0 skipped`，耗时约 123 秒，是真正的时钟发生，不用静态 Mock 冒充。catch-up 停机恢复和员工停用反例仍未覆盖。

发生标识可靠性修正：真实 SDK 探针第一次新增“原始 Workflow 历史保留手动触发微秒”的断言失败（`1 failed, 8 passed`）：`TemporalScheduledStartTime` 原始搜索属性确实只保存整秒，尽管 Schedule `recent_actions` 保存微秒；不能靠历史恢复旧设计的手动命令。随后在同一原始历史中确认 `TemporalScheduledById`、首运行 ID 和秒级名义时间都由 Server 保留，探针修正为实测事实后 `9 passed`。因此尚未提交的 S4 方案已改为：SQL 序列化分配每条手动命令唯一整秒，避开冻结 interval/daily 的自然发生槽，超过 5 分钟前瞻容量则拒绝；Workflow Activity 从不可变的 Temporal 启动历史验证 Schedule ID、Workflow/队列、首运行 ID 与发生秒，再和持久手动命令或补跑窗口对应，不再依赖最多十条的 `recent_actions`。锁定 Server 的 61 秒 interval 真实槽位探针及纯函数检查分别 `10 passed`、`3 passed`；修改后的完整 Schedule 业务集成 `1 passed, 0 skipped`，覆盖两条手动新执行、重复补跑、Skip/BufferOne 与时钟自动发生。该改动允许 Schedule 已删除时从历史还原原有发生，但“删除发生后、Worker 首次领取前”的竞态尚需专门实证；当前仍不可宣称 S4 门禁完成。

删除竞态随后实证通过：创建默认暂停的计划，使用版本化管理命令触发并等待 Temporal 已启动包装 Workflow，但在 Activity Worker 启动前删除 Temporal Schedule；Worker 后续仅从不可变 Workflow 启动历史恢复计划 ID、首 Run ID 和整秒名义时间，与持久手动命令精确对应，产生一个真实 Task，完成文件交付，原运行不因删除而取消。该用例并入隔离集成后 `1 passed, 0 skipped`（约 78 秒）；`mypy .` 196 源文件、Ruff 同时通过。此证据解除旧 `recent_actions` 十条窗口和删除后无法 Describe 的发生归属依赖；不能推论其他未测的 catch-up/权限撤销/前端门禁已通过。

状态漂移查询增量：将此前纯 SQL 的 `temporal_sync_status` 明确视为“最近控制回执投影”，修正被拒绝的超限补跑/撤销恢复不应误标为漂移；新增 `GET /schedules/{id}/sync`，必须先经过 `schedule:read` 的租户/范围授权，之后才用同一冻结 Schedule 映射按需读取真实 Temporal，对比创建所有权 memo、动作 Workflow/队列/输入 revision、spec、policy 和暂停状态，报告 `current/pending/unknown/drifted`、观测时间及差异码。SDK 映射移入现有共享 Temporal 包，dispatcher 保留兼容导入，未增加第二套执行内核或依赖版本。API 路由单测中的计划用例 `9 passed`，`mypy .` 198 源文件、Ruff 通过；隔离真实集成 `1 passed, 0 skipped`（约 69 秒）：外部直接把历史窗口已结束的暂停 Schedule 置为 enabled，按需查询确实报 `drifted/state`，恢复暂停后重新报 `current`，原补跑/任务链仍完成。OpenAPI/TypeScript 已生成，本轮完整全仓 `check` 尚需复跑。同步接口只做可信只读诊断，不用 PostgreSQL 状态驱动 Temporal 运行。

2026-09-27 继续 S4：新增员工停用后的真实发生反例。保持服务主体 active，仅把绑定的 `digital_employees.status` 暂置 `disabled`，在锁定 Server 上直接触发原暂停计划；Schedule action 和包装 Workflow 实际出现并以失败关闭，但该计划 occurrence 数和租户 Task 数均不增加。恢复员工后原 Task/计划测试继续，最终 `test_m2_schedule_create.py` 复验 `1 passed, 0 skipped`。此反例与原服务身份撤销反例独立，证明每次发生进入 Activity 时会重新核验员工和服务主体，不能把控制命令的 ACK 当作新 Task。

同日完成最小计划界面的真实浏览器门禁：现有 React 页可读真实配置、运行和 Temporal 同步状态，管理员用真实 Keycloak OIDC 登录，通过浏览器手动触发计划、观察 `acknowledged` 与实际 `completed` 分离、刷新后重读历史；另一名仅有 member 权限的用户登录后无计划管理区，直接请求同一计划 API 返回 403/404；管理员删除计划后原完成运行仍可见。浏览器与 PostgreSQL/Temporal/S3 Worker 同跑的隔离测试 `1 passed, 0 skipped`（约 131 秒）。首次浏览器验证发现本机 API 误继承容器内 Temporal 地址，`/sync` 报 `unknown`；验收设置改为明确回环地址后重新验证。随后页面删除暴露 API CORS 预检缺少 `DELETE`，实际浏览器 OPTIONS 400；在保留服务端 CSRF/Origin 检查的前提下仅增加已定义的 DELETE 方法，独立预检回归 `1 passed` 后端到端复验全绿。第一次失败和修复均保留在此，不冒充一次通过。

同日新增 `scripts/verify_m2_s4_catchup.py`，只接受明确的隔离 Compose 项目、环境文件和匹配的 Temporal 容器名，异常路径也恢复同一服务并删除探针 Schedule。首次执行在停机前因探针 Workflow 模块顶层 `Path.resolve` 被 Temporal 沙箱拒绝，移除该顶层 I/O 后正式停机探针 `exit 0`：Server 1.31.2 在 `2026-09-27T14:41:58Z` 停止、`14:42:21Z` 恢复；2 秒 interval、10 秒 catch-up window 的计划动作由 2 增至 3，`num_actions_missed_catchup_window` 由 0 增至 6，说明超窗漏发被计数而未无界重跑。该探针只验证 Server 有界 catch-up 语义；业务契约仍限定 60—86400 秒并映射到同一 Temporal policy，人工补跑另受 31 天及 1—100 次限制。探针完成后 Temporal 容器为 `healthy`，原锁定 Server 的 SDK 探针 `10 passed, 0 skipped`。

S4 阶段门禁收口（2026-09-27）：锁定工具链的 `scripts/gridcrew.py check` 为 `exit 0`，OpenAPI/TS 可重生、前端 lint/typecheck/test/build（2+1+12 项）、Ruff、mypy 199 源文件、Python 非集成 `198 passed, 65 deselected, 0 skipped`、安全/许可证/严格源基线全绿；`65 deselected` 是常规检查按设计排除的 integration/e2e，不冒充全量验收。S4 真实集成 `test_m2_schedule_create.py` 为 `1 passed, 0 skipped`，SDK 探针 `10 passed, 0 skipped`，真实浏览器测试包含在前者且本身 `1 expected, 0 skipped, 0 unexpected`。S2/S3/OIDC 在新建空隔离库 `gridcrew_test_s4_regression_20260927` 复验 `25 passed, 0 skipped`。保留的旧 `gridcrew_test` 曾在复跑这 25 项时 `21 failed, 4 passed`：只读核对发现其中累计 178 条未关闭执行投影，S2 对账默认取最早 50 条，被历史不可见的旧测试执行占住。新空库同一代码全过，故并非 S4 修改导致的 S2/S3 回归；但对账饥饿是真实的 S5 故障/投影对账待办，不删除旧库或隐瞒首次失败。`gridcrew-m1-m2s3` 项目、原有库/卷未清理或重建；新增空库只用于本次隔离复验，列入后续资源清单。

S4 修改交接：`packages/py/contracts/application/persistence/temporal_workflows` 加入版本化 Schedule 契约、授权用例、控制传输/occurrence 事实和包装 Workflow；`workers/dispatcher/tool/agent` 接入正式队列及实时再鉴权；`apps/api` 增加计划/运行/同步/回执路由和 DELETE 浏览器预检；`apps/web` 增加最小管理页，`packages/ts/contracts` 同步生成契约；`tests/integration`、`tests/e2e`、`scripts/verify_m2_s4_catchup.py` 提供真实反例/恢复证据，原 S3 集成脚本仅增加受限的独立测试库参数，文档/索引同步。没有新持久化迁移、外部依赖版本升级或第二套定时执行内核。M2-08 的 S4 部分通过，M2-13/M2-18 的计划部分通过；完整多租户/浏览器/全量回归仍须 S7 合取复验。S4 无本阶段阻断项；S5 开工先复核本阶段提交哈希与干净工作区，重点处理投影陈旧执行饥饿、故障注入、取消/补偿/接管，不提前进入 S6/S8/M3。

## 12. 停止条件

- 需要完整 M3 发布/装配、Agent Runtime、模型/工具/客户系统能力或改变核心版本时停止。
- 需要生产凭据、客户网络、高风险真实副作用、破坏现有容器/卷或放宽服务端权限时停止。
- 任一阶段门禁失败先修复复验；证据缺失不得进入下一阶段。
- S7 候选冻结后停止；不执行 S8，不进入 M3。
