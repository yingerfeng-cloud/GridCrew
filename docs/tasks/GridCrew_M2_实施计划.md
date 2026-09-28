# GridCrew M2：Temporal 可靠执行内核实施计划

版本：V1.0  
状态：S0—S5 已完成阶段门禁；S6 尚未开始；未冻结候选，未进入 S8/M3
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
| S4 定时执行 | 已完成：`1094834` | `feat(m2): complete S4 Temporal schedules` | M2-08 及计划权限/UI；真实 Schedule/重叠/补跑全绿 |
| S5 故障与接管 | 已通过；本文件所在独立阶段提交 | `feat(m2): complete S5 failure compensation and recovery` | M2-03/07/09—12 故障部分；无未知副作用被误报 |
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

## 12. S5 开工记录与待验证事项

开工日期：2026-09-27。输入提交：`1094834`（S4 独立提交）；开工时工作区干净。S5 仅处理任务书已冻结的故障注入、取消/补偿、受控人工接管及投影对账，不前移 S6 历史发布/灾备或 M3 能力。

首个真实故障线索来自 S4 交接：复用测试库有 178 条旧的未关闭执行 Run，其中部分 Temporal 测试服务 History 已不可见；`open_executions(limit=50)` 固定从最早 `started_at` 取数，使 21 个新 S2/S3 回归用例的关闭事实拿不到对账机会。新空库同一代码 `25 passed`，说明 S4 没造成新执行链行为回归，但固定前 50 条的对账饥饿是真实可靠性缺陷。S5 首先设计持久、公平的对账认领/退避与不可见 History 的明确不确定结果，验证旧记录不会饿死新关闭事实；不得推断 NOT_FOUND 即完成或直接删旧行来制造绿色。随后才推进 Activity 超时/Heartbeat/重试、故障回执、副作用补偿和受控恢复命令。

开工时尚无 S5 代码或阶段验收结论；以下记录逐步更新。S5 门禁未通过前不提交、不进入 S6。

2026-09-27 第一轮实现：线性迁移 `0013_m2_reconcile_fairness` 为每条真实执行 Run 增加最近对账尝试时间和部分索引；`open_executions` 在 PostgreSQL 事务中按未尝试优先/最久未尝试轮转，使用 `FOR UPDATE SKIP LOCKED` 并在领取时原子更新时间。这样旧不可见 History 仍保留且会被重试，但不能永远霸占固定前 50 条；新 Run 获得对账机会。Temporal 精确 Run Describe/History 返回 NOT_FOUND 或空 History 时，客户端抛出专用 `WorkflowHistoryUnavailable`，应用继续处理同批其他 Run，SQL 只把该 Run 对应查询投影的 `sync_status` 标为 `unknown`，不写 `completed/failed` 或关闭事实；后续真实关闭回执仍可恢复 `current`。这是对账元数据与查询镜像，不给数据库决定业务步骤的权力。

验证：隔离 PostgreSQL 18.4 的新增测试 `test_m2_reconcile_fairness.py` 在 `0012→0013` 迁移后 `1 passed, 0 skipped`，三条旧/新 Run 中批量上限 2 仍轮转到第三条；缺失 History 仅将 `started/current` 变为 `started/unknown`，Run close_status 保持 NULL。应用层独立测试 `test_m2_close_reconciliation.py` 为 `1 passed`，证明一条缺失 History 不妨碍同批后续真实回执处理；`mypy .` 201 源文件无问题。测试中的合成 Run 仅用于数据库排序/未知投影反例，不被包装为真实 Temporal 执行成功。真实 Server 的丢回执/取消/补偿及全仓复验尚未进行，S5 未通过门禁、未提交。

2026-09-27 真实积压验证：`scripts/verify_m2_s5_reconcile_backlog.py --env-file /private/tmp/gridcrew-m2-s3-run.env --postgres-port 25433 --database-name gridcrew_test --temporal-address 127.0.0.1:7233` 为 `exit 0`。保留的旧隔离库原有 178 条未关闭 Run，在 5 轮、每轮上限 50 的对账内全部取得尝试；69 条获得真实 Temporal 关闭回执，104 条查询投影明确为 unknown。没有删行、重建旧库或从 NOT_FOUND 推断完成。随后全仓 `scripts/gridcrew.py check` 为 `exit 0`（199 项 Python 非集成、66 deselected；15 项 TS 测试；mypy 203 源文件）。该结果只证明对账增量，不构成 S5 门禁通过。

2026-09-28 错误分类增量：Artifact inspect/stage 的 InvalidMutation/ResourceConflict/ResourceNotFound 明确为 non-retryable；批准提交保留原授权错误语义，并补齐冲突/缺失事实分类。暂时依赖故障继续有界重试。Artifact Worker 单测 `7 passed`，含四项错误反例；全仓检查 `exit 0`（203 Python 非集成、66 deselected；15 TS 测试；mypy 203 源文件）。一次仅指定 Worker 路径的 mypy 因未加载同仓源码被当作无类型安装包而失败，仓库标准 `mypy .` 成功；一次全仓复验被自动审批服务额度错误拦截、未执行，重置时间后同命令通过，未绕过审批。

取消/补偿实现增量：新 `SqlTaskCompensationStore` 仅接受固定核验操作及当前 Task/Namespace/Workflow/Run 关系；稳定补偿 ID/摘要和原 operation 锁保证重复返回原回执，领取与提交共用该锁。已落地 Artifact 停用并追加 CompensationReceipt/Audit/Outbox，ArtifactVersion、Evidence、TaskDeliverable 和对象字节全部保留；未开始的操作通过固定 claim fence 阻止晚到交付，不虚构外部写入。现行权限撤销可以阻止新交付，但不能阻止对该员工已拥有的可逆交付清理；不启用失效身份，也不提供任意目标/脚本/直接改状态入口。Workflow 使用稳定 patch `m2-s5-cancellation-compensation-v1` 保留旧 History 分支，等待在途 Activity 与审批子流程取消完成后 shield 清理。SDK 的 `is_cancelled_exception` 同时识别直接取消及 Activity/子流程包装取消。清理重试耗尽时 Workflow 保持 `compensation_pending`；若待处理投影也写失败则 Query 显示 `compensation_pending_projection_unknown`，不关闭为 Cancelled。当前尚无受控 resume_compensation 命令，因此失败恢复路径仍是明确未完成项，不能通过 S5 门禁。

真实取消验证：`scripts/verify_m2_s5_existing_project.py --project gridcrew-m1-m2s3 --database-name gridcrew_test_s4_regression_20260927 tests/integration/test_m2_task_compensation.py` 为 `exit 0`、`1 passed, 0 skipped`（约 6.5 秒）。在真实 Server 1.31.2 上由正式 Workflow 实际读写 S3、落地 Artifact/Evidence 后，保持下一 Activity 可心跳等待并发原生取消；首次补偿已经提交后故意丢完成回执，第二次返回同一回执。断言仅一条补偿事实/专属审计/Outbox，Artifact 编辑版本只增一次，晚到领取与提交拒绝，成果字节/hash、不可变 Evidence 和历史交付仍在；终态来自真实 Canceled History 且该 History Replay 通过。它尚未证明普通业务取消 API、受控恢复、补偿失败后恢复或完整故障矩阵。

首次失败与环境变化：临时环境文件在接续时已消失，但只读核验现有 `gridcrew-m1-m2s3` 四个服务仍 healthy，未操作用户 `round3a`。新增复验入口只接受该明确项目、gridcrew_test 前缀库、现有集成文件和唯一回环绑定，从容器环境在内存提取凭据，不输出/落盘凭据。初次新入口漏用既有 NO_PROXY 合并函数，S3 写入被本机代理断开；复用 `merged_environment` 后解除。首个取消测试补偿调用为 0，证实仅捕获 asyncio.CancelledError 不够；按锁定 SDK 的包装取消判定修正。第二次补偿真实完成，但测试硬编码 Artifact 编辑版本 2，而实际已交付版本为 2、补偿后为 3；改为实测前值加 1 验证重复不增版本后通过，不修改业务事实制造绿色。

本增量修改清单：0013 迁移与 Run 元数据；application/persistence/dispatcher 对账；contracts 的内部清理结果；persistence Task operation fence/补偿适配器；Temporal Task 取消分支；Tool/Artifact Worker 与既有集成 Worker 注册；新增公平对账/取消补偿测试及秘密不落盘的既有项目复验入口；本计划与状态索引。未新增依赖、第二套执行内核或 M3 能力。S5 剩余：业务 cancel/recovery 命令及双重授权/并发前置条件，补偿失败与受控恢复，Worker/DB/S3 真实故障、原副作用回执丢失及晚到 attempt、重复/乱序和旧 Run 投影反例、完整回归与阶段单独提交。S6/S7/S8/M3 未进入。

同日取消增量回归：新的既有项目入口从健康 Keycloak 容器在内存恢复原有验收身份配置，运行 `test_m2_task_delivery.py test_m2_approval_delivery.py test_oidc_service_identity.py test_m2_task_compensation.py`，结果 `26 passed, 0 skipped, exit 0`（85.87 秒）。包含真实双用户 OIDC/浏览器、S2 唯一启动/回执丢失、S3 批准/补参/取消竞态及新 S5 落地补偿。仍出现 S3 两条 `TMPRL1102`（子审批决定与取消、输入 deadline 与命令竞争的 unfinished handler）及第三方 websocket 弃用警告；测试验证持久回执/零重复交付，不关闭警告或隐瞒竞态。完善消息收尾/兼容和完整故障矩阵仍须后续阶段证据，26 项回归不替代 S5/S7 全量门禁。README/PROJECT_STATUS 原先仍描述 M2 仅编制未开工，已按真实阶段提交与实施计划同步，未将增量自测写成独立验收。

增量全仓复验：代码/生成契约/前端门禁、Ruff、mypy 206 源文件、Python 非集成 `203 passed, 67 deselected`、安全/许可证通过；末尾严格基线首次拒绝两份仅更新执行状态的 M2 文档，因为源资料清单哈希尚未同步。按真实 SHA-256/字节数更新清单，不变更任务范围或验收标准；同步后的最终复验结果另行记录。S5 仍未通过阶段门禁或提交。

同步后全仓同命令最终 `exit 0`：生成契约、前端 15 项/lint/typecheck/build、Ruff、mypy 206 源文件、Python `203 passed, 67 deselected`、安全/许可证和严格文档/归档/原型基线全部通过。随后公平对账测试改为保留其他旧 Run、在实测 open 数量决定的有界 sweep 内验证三条新测试 Run 的顺序与未知投影，而非依赖库内恰好只有本例三条；在原非空隔离库与真实取消补偿用例共同复验为 `2 passed, 0 skipped, exit 0`（8.09 秒），Ruff/mypy 同时通过。`git diff --check` 无问题。以上是 S5 已实现增量证据，不是 S5 阶段完成；工作区按要求保留未提交修改，待业务取消/授权恢复与完整故障门禁通过后才形成 S5 单独提交。下一实施重点为 cancel/recovery 持久命令、补偿失败受控恢复及撤销交付在查询界面的明确标识。

2026-09-28 取消命令接入前的语义探针：锁定 Server 1.31.2 + SDK 1.30.0 上，从 Update 调 `get_external_workflow_handle(自身 Workflow ID, 精确 Run ID).cancel()` 被 Server 返回 `ExternalWorkflowExecutionNotFound`，首个假设用例真实失败，不能据此实现自取消。探针随后保留该否定断言并用 Client 原生取消确认回执/关闭事实，异常路径也仅清理本次唯一 probe。正式方案仍沿 S0 的 Update→授权 Activity→Temporal 执行边界：受信任控制 Activity 调用内部 Temporal Client 的精确 Run Cancel RPC；重试先核对 History 中与已接受 command_id 绑定的取消请求回执，无可核验回执时重新鉴权后补送；不把仅授权或 RPC 超时当成已取消。该实现不引入业务工具/外部客户系统、不增加服务或第二内核。补偿恢复只开放固定 `resume_compensation` 步骤，未知/任意状态、脚本或其他未实现动作拒绝；API/Activity 双重授权与投影并发版本仍须实证。本条是实现决策记录，不代表命令路径已完成。

2026-09-28 命令实现增量：`cancel-requests` 与 `recovery-commands` 使用真实 OIDC BFF/CSRF、服务端主体、非空原因和严格正整数投影版本，返回 202 持久命令，不改变任务终态。消息绑定服务端精确 Run；API 和授权 Activity 各查当前权限/范围，并核对 Task 编辑版本及执行投影版本。固定补送期限为 15 分钟，阻止陈旧命令无界发送，不作为业务定时。新建 member 基线含 `task:cancel`，不授予接管；既有不可变策略不被改写。恢复要求人类操作者及明确 `task:recover` 授权，只开放 `resume_compensation`；其他未实现动作、任意状态/脚本及客户端 actor/tenant/Run/队列字段拒绝。

取消证明细化：锁定 protobuf 的 CancelRequested History 没有 `reason` 字段，不能用 RPC reason 充当回执。受信任 SDK 服务接口用稳定 command_id 作 request_id/native identity；仅核验同精确 Run、同 identity、既有 accepted 命令的取消事件。无 History 证明时再鉴权后补送，有证明时仅修复已发生事实，不因随后撤权抹掉事实。dispatcher 可从精确 History 修复已接受取消命令的丢失回执。Workflow 等 handler、在途 Activity/审批子流程及真实补偿收尾后才原生取消关闭；取消 RPC ACK 不等于任务 cancelled，数据库不执行清理步骤。

补偿失败现在由 Temporal 保持 pending wait（Query 可显示投影未知）。live Update 与授权 Activity 接受允许动作后才重试固定补偿；恢复成功回执核对 completed CompensationReceipt 与 compensated operation，再等待 handler 收尾关闭。查询 API 增加 `delivery_status=abandoned` 与稳定 `compensation_operation_id`，由真实补偿事实派生，不以普通 Artifact 停用推断补偿；历史 TaskDeliverable/ArtifactVersion/Evidence/对象字节保留。

命令首次集成 `2 failed, 1 passed`：负向 HTTP 检查逐次建立/关闭观测 runtime，后置 record Activity 保持实际 20 秒 start / 2 分钟 schedule 上限；History 显示真实超时并 Failed，回执仍 persisted，未把 HTTP 202 写成取消成功。收窄取消前检查，将非法字段/同键异参检查移到已关闭执行（契约负向另单独覆盖），不放宽生产超时、不改数据库状态；三路径复验 `3 passed, 0 skipped, exit 0`（129.34 秒）。追加撤权和废弃标识后，同一保留项目/非空隔离库运行 `test_m2_task_compensation.py test_m2_cancel_update_probe.py test_m2_reconcile_fairness.py` 为 `6 passed, 0 skipped, exit 0`（217.89 秒）。四个补偿例覆盖原生取消、真实 member OIDC/API 命令、六次补偿失败后授权恢复、持久化后撤销角色；撤权例无该命令 CancelRequested，随后仅对本次测试执行清理取消。各真实关闭 History Replay 通过，核对唯一补偿/专属审计/Outbox、成果字节保留和晚到领取/提交拒绝。取消 RPC 已成功而最终 DB 回执故意丢失，重试核验原 History，断言一个 native 事件、两次回执核验。探针/公平对账各 1 项。它们不替代真实 Worker/DB/S3 停机故障矩阵。

同日全仓 `scripts/gridcrew.py check` 为 `exit 0`：OpenAPI/TS 可重生，前端 15 项/lint/typecheck/build，Ruff、mypy 210 源文件，Python 非集成 `223 passed, 71 deselected`，安全/许可证/严格资料基线全过。20 项新契约负向涵盖布尔/字符串/小数投影版本、执行权威字段及未实现恢复动作。71 deselected 是常规排除集成/e2e，不称全量验收；大包提示及 Starlette 弃用警告保留。新投影关闭/重复边界及真实回归结果继续追加，不预写通过。

当前 S5 未通过或提交。新增/扩展文件为 application lifecycle 用例与 cancel 动作、contracts/OpenAPI/TS、persistence 命令/lifecycle/补偿/废弃查询、Workflow/Tool/dispatcher/API 接入、探针/取消集成/契约反例及本计划。优先剩余：Worker/DB/S3 真正停机、原交付完成后回执丢失和实际晚到 attempt、重复/乱序及旧 Run 迟到审计/投影反例、超时重试表对齐、恢复失败/丢回执边界、完整 S5 回归和独立提交。未进入 S6/S7/S8/M3，不冻结候选。

真实既有路径首次回归 `1 failed, 24 passed`（89.48 秒），唯一失败是 S2 ack_loss 二次补送领取为 0。只读核对发现本例启动记录已经 acknowledged、attempt_count=1；原测试把第一次丢回执施加于批次中任意最先记录，非空库可能先命中旧请求，不能证明本例丢回执。单独复验该用例 `1 passed, 7 deselected`（2.78 秒）。随后把 ack_loss/http_timeout 注入限定到本例精确 dispatch_id，断言不放宽；SQL 公平选择的合成 fixture 从建立时明确拒绝其自身 start 请求，防止作为真实执行发送，保留三条非终态选择记录，不删除其他旧事实。完整 `test_m2_task_delivery.py test_m2_approval_delivery.py test_oidc_service_identity.py` 最终 `25 passed, 0 skipped, exit 0`（95.47 秒）。S3 两条 `TMPRL1102` 和 websocket 弃用警告仍真实保留，消息收尾待办未因回归绿色关闭。

新增投影防线：可信关闭必须匹配已确认链/Run；同 source_event 重复核对 Task、Run、状态、摘要和来源，同键异参拒绝；已关闭 Run 的晚到 Activity 不得覆盖。代际取真实 Run 行，不再硬编码 1；旧 Run 关闭只保存其自身关闭事实，不能覆盖当前投影或关闭新 Run 的输入/审批等待。完整低序列乱序与旧 Run 迟到审计仍未完成；上述防线在真实取消历史上的重复/异参/晚到反例继续复验，不预写结论。下一独立增量验证自己新建的 Artifact Worker 进程在真实 DB/S3 提交后退出、丢失回传，新 Worker 从原 operation 继续，绝不退出其他进程或用户容器。

真实 owned Worker 故障：`test_m2_worker_fault.py` 第一次已完成原 Task 接续和 History Replay，但最终计数查询误用不存在的 `evidence.workflow_run_id`，测试 `1 failed`；按现有 Evidence 的稳定 `request_id=operation_id` 和实际 `gridcrew.task.result_delivered.v1` 事件修正查询，不改任何业务事实。复验 `1 passed, 0 skipped`（14.51 秒）。随后 child 环境收窄至应用 DB/Temporal/S3 和必要非秘密运行环境，迁移/OIDC 凭据不传给 Worker，并断言 History 中实际第二次 Activity attempt 的 last_failure 是 Heartbeat Timeout；与公平选择 fixture 合跑为 `2 passed, 0 skipped, exit 0`（14.70 秒）。独立 SQL/S3 先核验实际成果才退出自己创建的进程，新 Worker 读取原 operation 回执继续；一条 TaskDeliverable/Evidence/交付审计/Outbox，成果字节/hash 不变，终态来自 Completed History，Replay 通过。没有退出其他进程或容器。

关闭投影反例的实际取消用例单独复验 `1 passed, 3 deselected, exit 0`（7.71 秒）：原精确取消关闭事件重复不增序列，同键异参拒绝，晚到 record Activity 无法覆盖 cancelled；废弃成果与补偿引用仍可查询。另三项仅按本次筛选排除，不称该轮全量复验。新增 DB/S3 14 秒暂停用例会再次核对项目标签、精确服务名/回环端口和健康状态，异常 finally/shield 恢复原服务；此时尚未得到结果，不预写通过。

DB/S3 暂停首次组合 `2 failed, 1 passed`（46.08 秒）：服务已恢复且原 Task 接续完成，但 14 秒未满足所要求的 native Heartbeat 重试证明，因此仍按门禁失败，不将接续成功冒充故障重试通过。考虑 SDK 心跳节流后，将同一已核验隔离服务的暂停改为 24 秒，保持远短于冻结 schedule-to-close 上限；History 明确三例均为第二次 native attempt、Heartbeat Timeout，未知/权限错误不被改作可重试成功。24 秒组合仍先 `1 failed, 2 passed`（68.64 秒）：PostgreSQL 例真实 History 重试已证实，但 DB claim 计数为 1，首尝试未提交领取事务，不能把 Temporal attempt 数等同于已持久化 claim 数。修正计数语义，保留真实 History 至少二次尝试、唯一交付/Evidence/审计/Outbox 和成果字节断言；最终复验结果另行追加，未预写通过。

资源收尾：只读列出最初失败取消探针后，核对唯一 `gc-s5-cancel-probe-a089fd83e93d418dbc8c92235e350524` / Run `01a0e59d-8b5c-71b6-86e1-1f9cccb23394` 及其独有 probe queue，再发原生取消；真实 Canceled History 保留并 Replay 通过。没有 Terminate、删除 History、修改业务 Task 或操作其他执行。

24 秒故障组合最终 `3 passed, 0 skipped, exit 0`（68.44 秒）：owned Worker 退出、PostgreSQL 暂停、S3 暂停三例 History 均核验 second native attempt / Heartbeat Timeout，真实重试后各只有一份交付/Evidence/交付审计/Outbox，原 Task Completed、History Replay 和成果字节核验通过。Worker 与 S3 例 DB operation 的领取计数至少 2；DB 例首尝试未提交领取，允许 DB claim 为 1，但 native History 必须至少 2，不混同两种计数。异常 finally/shield 恢复原服务；事后只读核对四个原服务均 running=true、paused=false、healthy。未删库/卷、未操作 round3a；这是隔离开发故障演练，不是生产容灾认证。

继续处理 S3 已知 unfinished handler：Task 与审批子 Workflow 增加独立稳定 handler-drain patch，旧 History 保留旧分支；运行成功/失败或原生取消时等待已接受 handler 收尾，关闭过程拒绝新补参/取消，但 pending 补偿仍可接受允许恢复。取消发生在正常收尾等待中仍由外层取消/补偿逻辑捕获，不让已落地成果漏补偿。当前正在复验两项真实竞态，不关闭警告、不预写通过。

当前尚未完成：冻结超时/重试策略全面对齐、旧 Run/低序列乱序及迟到审计、恢复失败与回执丢失边界、完整 S5 合取复验和阶段独立提交。已通过上述 fault 增量不等于 S5 完成；S6—S8/M3 仍未进入。

2026-09-28 接续复验：取消/审批与补参 deadline 两项真实竞态为 `2 passed, 14 deselected, exit 0`（5.30 秒），未出现此前两条 unfinished-handler 警告；审批时间跳跃单元 `1 passed`（0.79 秒）。首次筛选参数少了内部引号，测试入口报 `file not found: or`、未执行用例；正确引用后复验，未把首次错误计作通过。其余真实路径及旧 History 仍需回放/回归。

正在补齐冻结策略和排序：Workflow 各自记录稳定 budgets/order patch，授权 10s/30s/3、投影 15s/1m/5、Artifact 60s/5m/4，补偿仍 60s/10m/6；旧 History 保留原预算分支。投影序号改为内部 Workflow 分配的稳定正整数，不从到达顺序/墙钟/状态文本推断；相同来源异参拒绝，低序列/旧 Run 只记幂等迟到审计。查询/API 不接受该执行权威字段。已 applied 的操作在再次读取对象前核验原回执结构、digest 和主体，缺失/不明回执拒绝，不发新写入。上述增量正在测试，尚未作为 S5 门禁通过证据。

策略增量首次原生取消复验 `1 failed, 3 deselected`（17.33 秒）：缩短预算时移除了原 record Activity 的 Heartbeat 配置，取消无法经该观察窗及时送达，History 真实为 Activity timeout / Workflow Failed。恢复需要取消递送的授权/投影 Activity 的 5s Heartbeat，start/schedule/重试仍为冻结上限；无该用途的短 Activity 不增加心跳。该失败没有补造取消/已补偿事实，后续复验另记。

取消递送恢复后原生路径 `1 failed, 3 deselected`（6.63 秒），实际取消、补偿已完成，唯一失败为旧断言仅匹配 operation fenced，而新关闭防线更早以 closed Run 拒绝。按真实执行边界更新断言并额外核对幂等迟到审计，不删除业务记录。四路径首次组合 `4 failed`（217.42 秒）：重构遗漏了一处旧回执解析名称，实际补偿 Activity 有界失败并保持 pending；pending Query 原先在投影写入返回前可见，测试同到观察到旧镜像。补齐统一回执核验，Query 在 pending 写 Activity 返回后发布 pending，写失败则明确 projection_unknown；测试 API runtime 在有限 Activity 窗口之前启动并复用，不放宽执行上限。修正后四路径及升级前真实 History 合跑 `5 passed, 0 skipped, exit 0`（54.79 秒）。升级前无 budgets/order marker 的真实普通成功、审批成功父子及取消 History 在新代码 Replay 通过；四类脱敏归档/跨 build 等完整兼容门禁仍属 S6。

真实 SQL 排序增量：`test_m2_projection_order.py` 为 `1 passed, 0 skipped`（0.80 秒），真实 PostgreSQL 上核验同 Run 低序列、并发到达、同来源异参、同状态多轮、旧 Run 高序列/关闭只记迟到审计，投影和新 Run 不被覆盖、重复审计不增、迟到不发布成功投影 Outbox。两代 Run 是明确 SQL 边界 fixture，其 start 请求从建立时拒绝且队列不被 poll；不冒称真实 Continue-As-New（S6）。全仓类型检查 217 源文件、Ruff 通过；28 项策略/Temporal 时间跳跃/契约单元通过。最终总检查和其余集成尚待复验。

失败用例资源收尾：只读识别该失败轮次的四个精确 Task/Run，使用 `scripts/verify_m2_s5_owned_pending_cleanup.py` 的固定名单与原隔离项目/测试库防线。首次只读查错将全局 Principal 当租户行，命令失败且未授角色/未修改状态；改从该测试空间创建主体核验 fixture system。随后仅在四个测试空间授测试操作员、经 application + live Workflow/Activity 双重授权提交固定 resume_compensation；四个原 Task 均获得 compensation_resumed 回执，实际 Canceled History/Replay 和原字节校验通过，未新建替代任务、未直接改状态/Terminate/删数据。固定名单 Task/Run：`79413b94-42a3-49d2-84c5-fea3f13f61bf` / `01a0e5ea-3f61-799f-9f5e-8f88d1251c97`；`25a4656f-b6d3-4567-a72b-11a2bd53fc50` / `01a0e5eb-3122-7e31-9c62-4ba53fabaa5c`；`078fe14f-9c94-4b5c-81dd-1c84eadeae77` / `01a0e5ec-22b9-78ec-84f5-91bcd35da85f`；`b41cc8de-aad8-494b-8abe-9d89c779b10a` / `01a0e5ec-9b3b-71d5-92f7-5a050450e132`。该专项工具不是全新库默认门禁，也不访问其他 Task。

继续验证实际晚到 attempt 与恢复最终回执丢失。dispatcher 的恢复修复仅在精确 Run 原生 History 证明相同 Update、Workflow 选择的完成步骤及成功补偿 Activity，SQL 还须核验 accepted 命令与真实补偿 digest 后记已发生事实；不从投影/DB pending 放行新步骤。实现尚待相应反例实证，S5 未提交、S6—S8/M3 未进入。

2026-09-28 S5 合取证据：六条真实取消/恢复路径、四类 owned Worker/DB/S3/晚到 attempt 故障、公平对账、SQL 排序、原生取消否定探针、升级前真实 History 共 `14 passed, 0 skipped, exit 0`（252.30 秒）。实际晚到例先核验 DB/S3 真实提交，第二 native attempt 完成后，原 attempt 用原真实回执向 Server 回传，原生 NOT_FOUND 拒绝；唯一交付/证据/审计/Outbox 和原字节仍核验，Replay 通过。History 逐项核验实际授权/投影/Artifact/补偿预算与尝试上限，非仅断言 helper 配置。恢复再次六次失败仍 pending，经第二个新版本命令恢复；补偿完成后最终回执 Activity 五次失败，Update 为已知 handler failure（首次错误按 unknown 分类断言失败），修正为实际 retried 且零 ACK/拒绝，精确关闭 History 修复原 accepted 命令成功，未重做补偿。两个路径先 `1 failed, 1 passed`（103.94 秒），修正丢回执例单独 `1 passed`（49.70 秒）；最终合取含两者全通过。注入进一步绑定本例 task_id，不干扰其他保留请求。

既有阶段完整回归 `test_m2_task_delivery.py test_m2_approval_delivery.py test_oidc_service_identity.py test_m2_schedule_create.py test_m2_schedule_sdk_probe.py` 为 `36 passed, 0 skipped, exit 0`（212.68 秒），包含双用户真实 OIDC/浏览器、S3 审批/补参/时间跳跃/取消竞态与 S4 Schedule 创建/发生/控制/重叠/补跑及浏览器。无 unfinished-handler 警告；只保留第三方 websocket 弃用提示。策略/回执负向首次 5 项 fixture 漏必填 source artifact/version，均在构造时失败；补齐既有契约后 `5 passed`（0.32 秒），不修改业务事实。最终 `scripts/gridcrew.py check` 在该增量后 `exit 0`：前端 15 项/完整构建、生成契约、Ruff、mypy 218 源文件、Python `232 passed, 79 deselected`、安全/许可证/严格基线均过；79 deselected 为排除集成/e2e，不称跳过。另加本例真实 Outbox/Inbox 提交后 ACK 中断门禁，结果另记，不预写通过。

运行手册已新增并索引，明确 202/取消请求/真正终态、pending/unknown、允许恢复/双重授权、历史废弃字节保留、正常取消与 Terminate 风险；原有不可变权限不自动改写。当前 S5 待新增 publisher 提交后中断反例结果及最后仓库复验/阶段独立提交，不进入 S6。

S5 最终收尾：真实取消 Task 上的 Outbox/Inbox 提交后 ACK 中断与前述原生取消合跑 `1 passed, 5 deselected, exit 0`（9.62 秒）。实际 Inbox 事务先提交，Outbox 仍有租约，恢复后只重送同一 envelope、每事件只有一条 Inbox receipt，原执行投影的 Run/代际/序列/状态/关闭 source 全不变；只领取本例 Task 的事件，不操作其他测试记录。技术 publisher 的业务编辑版本 checkpoint 不作为执行排序或步骤权威。该反例补充已通过的 14 项合取，不替代 S6 Trace/灾备。

最后代码与运行手册的全仓复验 `scripts/gridcrew.py check` 为 `exit 0`：前端 15 项/lint/typecheck/build，Ruff 格式/检查，mypy 219 源文件，Python `232 passed, 79 deselected`，生成契约、安全扫描 403 文件、许可证、严格资料/归档/原型基线全部通过。四个原隔离服务最终均 running=true、paused=false、healthy；未删库/卷、未操作用户 round3a。S5 门禁阻断项：无。以本阶段独立提交保存全部改动及证据；S6 在提交形成后才能开工。

S5 修改文件归类：0013 对账公平迁移；application/contracts/API/OpenAPI/TS 取消与固定恢复契约；persistence 稳定 operation、真实补偿、命令回执/双重授权、废弃查询和排序/迟到审计；Workflow handler 收尾/patch/冻结 Activity 策略；Tool/Artifact/dispatcher 接入；真实故障、取消/恢复、对账/排序、旧 History 与回执负向测试/复验工具；运行手册、实施计划及状态/索引/源哈希。未新增或升级依赖，不引入第二执行内核，不进入 M3。

后续必做且未完成：S6 真实 Continue-As-New、跨 build 等待/审批续跑、四类脱敏归档 History、真实 Trace/低基数指标/告警和包含 Temporal 的协调备份空目标续跑；S7 全新克隆/空卷、完整 20 项合取、最小浏览器收口与候选冻结。S8 仍必须独立上下文验收，不能将本阶段自测当成独立验收。

## 13. 停止条件

- 需要完整 M3 发布/装配、Agent Runtime、模型/工具/客户系统能力或改变核心版本时停止。
- 需要生产凭据、客户网络、高风险真实副作用、破坏现有容器/卷或放宽服务端权限时停止。
- 任一阶段门禁失败先修复复验；证据缺失不得进入下一阶段。
- S7 候选冻结后停止；不执行 S8，不进入 M3。
