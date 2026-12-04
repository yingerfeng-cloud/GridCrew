# GridCrew M2：Temporal 可靠执行内核实施计划

版本：V1.0  
状态：2026-10-09 正式收口：M2-01—20 已由原独立验收代理全部核验通过。受验产品候选 `fd7bd4e8bc42fb8b2f63b99bdbd3c43a10cf49c2`；docs-only 收口提交 `15c3df75a4223525bc4a0dacff168b0fbc0ffa86`，由 `refs/tags/codex/m2-s8-accepted-20261008` 定位。完整结论及最终独立签署见[独立验收报告](GridCrew_M2_独立验收报告.md#9-m2-s8-正式独立验收与收口2026-10-09)。本次只收口 M2，不进入 M3；主工作区既有 M3 改动保留，未自动合入已验收 M2 代码。无 Git remote，远程 CI 未运行。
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

| 主题        | 决定                                                                                            | 权威细节                                                         |
| ----------- | ----------------------------------------------------------------------------------------------- | ---------------------------------------------------------------- |
| 执行权威    | Temporal History 决定步骤/等待/重试/取消/补偿；PostgreSQL 仅业务事实、传输事实和投影            | [M2 架构设计](../architecture/M2_ARCHITECTURE_DESIGN.md)         |
| 最小快照    | 同一 EmployeeRelease 模型；真实 ID/checksum/workflow/schema；只允许 development/acceptance 导入 | [M2 数据模型](../architecture/M2_DATA_MODEL.md)                  |
| 唯一启动    | Task/dispatch/Audit/Outbox 同事务；稳定 workflow_id；超时 Describe 对账，同 ID 重送             | M2 架构设计第 3 节                                               |
| 命令        | command_id + 规范摘要；Update validator 确定性；授权/认领 Activity；跨 Run 持久回执去重         | M2 架构设计第 4 节                                               |
| 补参/审批   | 追加 revision/round；Workflow History 决定竞态；输入摘要变化使旧批准失效；副作用前再鉴权        | M2 架构设计第 5 节                                               |
| Schedule    | Temporal Schedule；默认 paused；Skip/BufferOne；有限 catch-up/backfill；每次发生再鉴权          | M2 架构设计第 6.3 节                                             |
| 队列        | workflow/control/artifact 三条 M2 v1 队列，与 M0 Smoke 分离并复用三个 Worker 进程               | M2 架构设计第 2 节                                               |
| 投影排序    | `(run_generation, run_sequence)` + `chain_sequence`；不比较 UUID/墙钟/状态文本                  | M2 架构设计第 8 节                                               |
| Worker 更新 | 兼容代码先行、稳定 patch ID、Replay 后停旧 Worker；build_id 可观测；S6 真实跨版本续跑           | M2 架构设计第 9 节                                               |
| 灾备        | 暂停写入/Schedule、协调 GridCrew/Keycloak/S3/Temporal 切点、只恢复至空隔离目标                  | M2 架构设计第 11 节                                              |
| API/权限    | 真实 OIDC、server-derived ActorContext、命令回执、专属计划/审批/接管动作、管理面隔离            | [M2 API 与权限矩阵](../architecture/M2_API_PERMISSION_MATRIX.md) |

## 3. 阶段提交与串行门禁

| 阶段            | 状态              | 预期阶段提交主题                                          | 进入下一阶段的硬门禁                                       |
| --------------- | ----------------- | --------------------------------------------------------- | ---------------------------------------------------------- |
| S0 设计冻结     | 已完成：`e4a9358` | `docs(m2): freeze S0 execution design`                    | M1 check 全绿；SDK 探针全绿；M2-01 通过；19 项均有证据计划 |
| S1 领域与契约   | 已完成：`2ee3b56` | `feat(m2): complete S1 domain contracts and migrations`   | M2-02、M2-13 数据/权限部分；迁移往返和反例全绿             |
| S2 正式任务闭环 | 已完成：`1f384f3` | `feat(m2): complete S2 reliable task delivery`            | M2-03/04 及 09/12/14 基础；真实文件/History/输出一致       |
| S3 补参与审批   | 已完成：`822dbff` | `feat(m2): complete S3 input and approval commands`       | M2-05/06/07 及 11/16/18 对应部分；竞态/重启全绿            |
| S4 定时执行     | 已完成：`1094834` | `feat(m2): complete S4 Temporal schedules`                | M2-08 及计划权限/UI；真实 Schedule/重叠/补跑全绿           |
| S5 故障与接管   | 已完成：`701b19b` | `feat(m2): complete S5 failure compensation and recovery` | M2-03/07/09—12 故障部分；无未知副作用被误报                |
| S6 兼容与恢复   | 已完成：`614c130` | `feat(m2): complete S6 replay observability and recovery` | M2-05/12/15—17；真实历史、跨 build、空目标恢复全绿         |
| S7 集成与候选 | 已完成：`f760b29` | `chore(m2): freeze S7 acceptance candidate` | 历史标签保持不动；后续整改链另记 |
| S8 独立验收 | 已完成：产品`fd7bd4e`、文档`15c3df7` | `docs(m2): close S8 independent acceptance` | M2-01—20独立通过并正式收口，不进入M3 |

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

本节下表保留S0的历史规划/早期部分结论；最新20项独立通过映射以[最终独立报告第9节](GridCrew_M2_独立验收报告.md#9-m2-s8-正式独立验收与收口2026-10-09)为准，不用历史待验状态覆盖最新签署。

| 编号  | 阶段     | 自动化/运行证据                                                     | S0 状态                                                                                        |
| ----- | -------- | ------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------- |
| M2-01 | S0/S7    | 基线/导入边界、三 Workflow/队列注册、依赖锁、范围扫描               | S0 通过：D01/设计/SDK 探针；S7 待总核                                                          |
| M2-02 | S1       | 迁移往返、model drift、快照解析/不可变/撤销/跨租户/production 反例  | S1 通过：真实 PostgreSQL 18.4 往返、零漂移、不可变/单向撤销、受控导入与 production fail-closed |
| M2-03 | S2/S5    | 提交前后、start 成功丢回执、HTTP timeout、补送竞态、同键异参        | 已规划                                                                                         |
| M2-04 | S2       | 真实输入字节/hash → 计算 → 输出字节/hash → Evidence → History close | 已规划                                                                                         |
| M2-05 | S3/S6    | Query 只读、Signal/Update 回执、重复/并发/续 Run 命令               | S3 消息/回执/幂等与并发通过；跨 Run 续接归 S6                                                  |
| M2-06 | S3       | 多轮补参、旧轮次/权限撤销/超时竞态、Worker 重启                     | S3 通过：真实多轮、新摘要、过期/并发、Worker 停启                                              |
| M2-07 | S3/S5    | 五类审批结果、自审批/越权/重审/再鉴权/父子取消                      | S3 五类结果、权限与取消竞态通过；故障补偿归 S5                                                 |
| M2-08 | S4       | 真实 Schedule、Skip/BufferOne、时区/有效期/catch-up/backfill/竞态   | 已规划                                                                                         |
| M2-09 | S2/S5    | retry/heartbeat/timeout/cancel/late attempt、已落地丢回执           | 已规划                                                                                         |
| M2-10 | S5       | 等待/执行/副作用后取消，真实补偿、补偿失败恢复                      | 已规划                                                                                         |
| M2-11 | S3/S5    | 预定义接管动作 + reason/auth/receipt；任意改状态/脚本拒绝           | S3 仅补参/审批受控命令通过；故障恢复动作归 S5                                                  |
| M2-12 | S2/S5/S6 | 重复/乱序/多轮同状态/旧 Run/publisher/DB 中断/终态对账              | 已规划                                                                                         |
| M2-13 | S1—S7    | 双租户多主体全路由、Worker/管理面反例                               | S1 数据/权限部分通过：复合租户外键、应用角色 append-only 权限；全路由/Worker/管理面待后续      |
| M2-14 | S2—S7    | Artifact/Evidence/Audit/Outbox/hash/审批/回执关联与不可覆盖         | 已规划                                                                                         |
| M2-15 | S6       | 实际 Trace/指标/日志脱敏/健康/优雅退出/积压发现                     | 已规划                                                                                         |
| M2-16 | S3/S6    | Replay、时间跳跃、Continue-As-New、跨 Run 去重、跨 build 续跑       | S3 当前 History Replay/时间跳跃通过；旧构建续跑和历史样本归 S6                                 |
| M2-17 | S6/S7    | 含 Temporal 协调备份、空目标恢复、等待续跑/成果/补偿/Schedule       | 已规划                                                                                         |
| M2-18 | S3/S4/S7 | OpenAPI/TS、真实 OIDC 多用户浏览器、刷新/重登                       | S3 契约与双用户审批浏览器通过；补参/取消/计划完整浏览器总门禁归 S7                             |
| M2-19 | S7/S8    | M0/M1 回归、新克隆/空卷、全门禁 0 skip/0 unexpected                 | S0 M1 非集成回归通过；最终待 S7                                                                |
| M2-20 | S8       | 独立审查/复验/清理/哈希/干净 Git                                    | 本轮不执行；仅准备输入                                                                         |

## 6. S0 实际验证证据

执行日期：2026-09-22。验证对象：输入提交 `a841bb7` 加 S0 文档/能力探针工作树。

| 命令                                                                                             |           退出码 | 结果                                                                                                                       |
| ------------------------------------------------------------------------------------------------ | ---------------: | -------------------------------------------------------------------------------------------------------------------------- |
| 锁定 SDK 本地 API 探针（Temporal Python 1.30.0）                                                 |                0 | Signal/Update/Query/Continue-As-New/Schedule Client/Replayer/time-skipping/Worker build/versioning API 均存在              |
| `.venv/bin/python -m pytest packages/py/temporal_workflows/tests/test_m2_sdk_capabilities.py -q` |                0 | `2 passed`；真实 Update validator/handler、Query、Signal、Continue-As-New、History Replay、build_id                        |
| `python scripts/gridcrew.py check`（固定 Node/pnpm/uv cache；允许本机 Temporal test service）    |                0 | 前端/TS `8 passed`；Python `146 passed, 27 deselected, 0 skipped`；Ruff/mypy/contracts/build/security/license/严格基线通过 |
| `git diff --check`                                                                               | 待 S0 提交前复验 | 不允许空白错误                                                                                                             |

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

| 命令/门禁                                                            | 退出码 | 结果                                                                                                                       |
| -------------------------------------------------------------------- | -----: | -------------------------------------------------------------------------------------------------------------------------- |
| M2 S1 单元/API 定向测试                                              |      0 | `29 passed`；包含组织范围列表先裁剪再计数反例                                                                              |
| Python 非 integration/e2e 全量回归（允许本机 Temporal test service） |      0 | `153 passed, 30 deselected, 0 skipped`                                                                                     |
| M1+M2 迁移与数据库约束联跑                                           |      0 | `10 passed`；包含空库→M2、M1→M2、M2→M1→M2、M1 数据保留、跨租户/不可变/权限/导入反例                                        |
| `alembic check` 对 PostgreSQL 18.4                                   |      0 | `No new upgrade operations detected`                                                                                       |
| `pnpm check`                                                         |      0 | 生成契约可复现；TypeScript/前端 `8 passed`；lint/typecheck/build 通过                                                      |
| `ruff format --check .`、`ruff check .`、`mypy .`                    |      0 | `157 source files` 类型检查通过                                                                                            |
| `python scripts/gridcrew.py check`（允许本机 Temporal test service） |      0 | TS/前端 `8 passed`；Python `153 passed, 30 deselected, 0 skipped`；Ruff/mypy/contracts/build/security/license/严格基线通过 |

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

| S2 门禁/证据                                                                                                                                 | 退出码 | 结果                                                                                                                                                                                                                       |
| -------------------------------------------------------------------------------------------------------------------------------------------- | -----: | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 隔离 PostgreSQL 18.4 + SeaweedFS 4.47 + 真实 Keycloak 26.7.4 + Temporal SDK 测试服务：`pytest tests/integration/test_m2_task_delivery.py -q` |      0 | `8 passed, 0 skipped`；真实 OIDC Authorization Code/PKCE、浏览器会话、Task→文件字节→History/Run→输出 hash/Evidence、跨租户拒绝、同键重试/异参冲突、提交前冲突、启动后丢回执、HTTP 超时、双派发竞态、撤权和 production 拒绝 |
| S1 快照/租户/权限集成回归：`pytest tests/integration/test_m2_execution_facts.py -q`                                                          |      0 | `2 passed`                                                                                                                                                                                                                 |
| `alembic -c migrations/alembic.ini check`（隔离 PostgreSQL）                                                                                 |      0 | `No new upgrade operations detected`                                                                                                                                                                                       |
| `.venv/bin/python scripts/gridcrew.py check`（本地 Temporal 测试服务可启动）                                                                 |      0 | OpenAPI/TS 可复现；前端/TS `8 passed`；Python `153 passed, 38 deselected, 0 skipped`；Ruff/mypy/安全/许可证/严格基线通过                                                                                                   |
| `git diff --check`                                                                                                                           |      0 | 无空白错误                                                                                                                                                                                                                 |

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

## 13. S6 开工、决策与接续记录

2026-09-28：输入提交 `701b19b`（S5 独立提交），开工时工作区干净。S5 最后状态文档/源哈希再次严格复核与 403 文件安全扫描为 `exit 0`；独立提交包含 61 个文件，无新增依赖。S6 仅实施第 9 阶段标准及 M2-05/12/15—17 的兼容、可观测和协调恢复，不进入 S7/S8/M3。

顺序：先实现并实证正式 Task 的 Continue-As-New 与真实执行链/跨 Run 命令去重；再完成四类真实脱敏 History/Replay、兼容 Worker build 发布、真实 Trace/低基数指标/告警与优雅退出；最后协调备份 GridCrew/Keycloak/S3/Temporal 并在空隔离目标恢复原任务和暂停计划。既有 S5 的 SQL 双 Run fixture、旧 History 本地回放和仅停启 Worker 均不替代这些门禁。

续 Run 初始实现决定：只在审批子流程已关闭、当前输入 Update 已完成且没有在途副作用的主流程检查点续接；原 Task/release/Workflow ID、输入摘要/轮次和稳定操作键保持。冻结 History 2048 events / 1 MiB、每 Run 8 个输入轮次或 32 个已处理命令的触发阈值；Carry state 最大 16 KiB，不携带文件正文、输入自由文本或无界 command 集合。达到阈值先关闭新 handler 接受窗口、等待既有 handler 收尾，由主流程 Continue-As-New；不在 Update handler 中续接。真实 Run ID 和 parent/new Run History 必须交叉核验后才追加查询执行链，数据库绝不选择续跑步骤。实现/运行证据尚待补充，S6 未通过门禁。

S6 首个兼容增量：新增内部 `TaskRunContinuation` 引用型状态和固定阈值；初始 Run 的 JSON 不增加空 continuation 字段，保持严格 S5 契约可读。主流程在已完成输入检查点等全部 handler，再原生续 Run；续接后重新核验固定快照/源字节和 staged checksum，不携带原输入文本或完整结果。新控制 Activity 交叉验证父 ContinuedAsNew 和子 Started History 的相同载荷、原 Task/代际/原链起点/父子 Run，以及原生 WorkflowTaskCompleted 中实际 Worker build，之后才写执行链事实；reconciler 可修复同一已发生事实，但不能选择续跑。新 Run 尚无实际 Worker build 时明确待观察/unknown，不伪造 build 或让该记录阻断整批公平对账。旧命令先检查不可变 Task/类型/轮次身份，再返回原回执；原回执不能作为当前输入轮次的新结果。输入和审批回执使用真实父 Run 代际，旧 patch 分支仍保留。

`0014_m2_continued_runs` 仅让 Run 关闭约束接受真实 `continued_as_new`，不把它当 Task 终态；降级旧约束遇到已存在续 Run 时拒绝，不改写/删除历史。S5 的 0013 对账部分索引首次漂移检查发现模型遗漏映射（实际数据库索引正常），在 S6 补齐相同映射；复查 `alembic check` 为 `exit 0 / No new upgrade operations detected`，没有删除/重建该索引，未重写旧迁移。只读检查本轮 `s6-continue-*` 的 current Run 均无遗漏关闭投影；失败测试已完成的真实 History 经正常对账保留，没有取消/Terminate/删除。

首次真实用例 `1 failed, 1 passed`（2.00 秒）：fixture 对同租户重复建立 tenant_admin，在 Task 创建前违反唯一约束；旧真实 History Replay 已通过。改为只建一个角色并给另一主体追加 fixture assignment。随后 `1 failed`（6.07 秒）：原 Task 已完成 8 次真实输入/审批并 native Continue-As-New 和交付，唯一失败为 generic handle 结果未按 `TaskWorkflowResult` 解码；按既有契约解码，未改事实或断言结果。复验正式续 Run + 旧 History `2 passed, 0 skipped, exit 0`（5.99 秒）；追加旧回执错轮次/错 Task、防旧 Run 高序列覆盖、错 parent/tenant 验证和 S5 初始序列化兼容后再合跑 `2 passed, 0 skipped, exit 0`（8.23 秒）。此为兼容子门禁，不代表 S6 全部完成。

真实续 Run 证据：真实双用户 Keycloak/OIDC，原 Task/release/workflow_id 不变，原生父 Run ContinuedAsNew→子 Run Started 两份 History 交叉一致；first_run 保留，current_generation=2、parent_run 真实引用，SDK build 为 `gridcrew-m2-s6-can-evidence-v1`。父 Run 的 8 个输入 Update completed 后才续接；旧命令在新 Run 返回同一修订/回执、不改变等待视图，新 Run 命令回执 generation=2；错命令轮次/Task 拒绝。真实已续接旧 Run 的高序列只记迟到审计，不覆盖当前投影；重复真实旧关闭回执幂等，同键异参冲突。继续第 9 次输入/第 10 轮审批后原 Task Completed，一份 Deliverable/ActivityOperation/Evidence、9 个修订、旧 command 只有一个 completed 回执，实际 S3 成果 SHA-256 一致，父/子 Run Replay 通过。

策略/载荷/架构单元 `12 passed, exit 0`；全仓 `scripts/gridcrew.py check` 在首增量后 `exit 0`：前端 15 项/lint/typecheck/build、生成契约、Ruff 307 文件、mypy 225 源文件、Python `239 passed, 80 deselected`、409 文件安全扫描、许可证与严格资料基线通过。80 deselected 是常规排除集成/e2e，不称跳过。随后模型索引补齐后 Ruff/类型/漂移再次通过，最后检查另记。没有新依赖或版本升级。

既有任务/补参/审批/OIDC 回归首次 `1 failed, 24 passed`（65.89 秒）：浏览器 webServer 未启动；只读诊断发现 shell 使用 Node 24.19.0 / pnpm 11.19.0，真实 `ERR_PNPM_UNSUPPORTED_ENGINE` 拒绝仓库冻结的 24.18.0 / 11.17.0。没有业务行为失败、不放宽版本门禁或跳过浏览器，正在用仓库固定 PATH 完整复跑，结果不得提前写为通过。第三方 websocket/Starlette 弃用及 Vite 大包提示仍保留；本次隔离项目没有 Collector，OTLP 连接拒绝日志真实记录，不用它证明 S6 Trace/指标。

S6 修改文件：内部 contracts/execution 与导出；application/dispatch 可信续 Run 回执；persistence/dispatch、models、input_activities、approval_activities；迁移 0014；temporal_workflows 的 task/constants/导出及新增 continuation/history、阈值测试；Tool main/task_runs、dispatcher main、Agent main、config/settings 的实际 build 设置；`test_m2_continue_as_new.py`；本计划、任务书/阶段书、README/PROJECT_STATUS、索引、恢复手册和 SOURCE_MANIFEST 状态/哈希。全部尚属未提交的 S6 增量；不能为子门禁绿色提前作 S6 阶段提交。

固定 PATH 完整回归最终 `25 passed, 0 skipped, exit 0`（81.75 秒），包含实际双用户浏览器审批；未关闭版本门禁或修改锁文件，保留 websocket 弃用提示。第三代续 Run 补充：把真实输入检查点扩为 8/16 两种长度，均由冻结阈值触发，不引入测试型续跑开关。两条原 Task 分别完成到 generation=2/3、保留所有真实 parent 链和 first_run；新 Run 中再补参/审批回执使用本代际，一份成果/operation/Evidence、一条旧 completed 回执和一条幂等迟到审计。所有已续接 Run 及最终 Run History Replay，通过 `test_m2_continue_as_new.py test_m2_s5_legacy_replay.py` 为 `3 passed, 0 skipped, exit 0`（16.72 秒）。未从 SQL fixture 冒充实际续 Run。

S6 首增量最后全仓检查（包含索引映射和第三代用例）为 `exit 0`：前端 15 项/lint/typecheck/build，生成契约、Ruff 307 文件、mypy 225 源文件，Python `239 passed, 81 deselected`（6.75 秒），409 文件安全扫描、382 Node/69 Python 许可证、严格源哈希/文档/归档/原型基线通过。81 deselected 为常规排除集成/e2e，3 项真实兼容测试和 25 项回归已另行执行、零跳过；不称全量 M2 验收。`git diff --check` 为 `exit 0`，源哈希一致；当前 HEAD 仍为 S5 `701b19b`，S6 增量保留未提交。

接续资源核验：`gridcrew-m1-m2s3` 的 PostgreSQL、SeaweedFS、Temporal、Keycloak 四服务最终均 running=true、paused=false、healthy；本 S6 增量未停用/删除原服务或卷，未触碰用户 round3a。所有本轮测试/检查子进程已经退出，未遗留运行中的验证命令。

2026-09-28 跨构建接续增量：新增原生不可变 `workflow_worker_build_observations`（0015）及精确 tenant/Task/Run 组合外键（0016）。0015 已在非空隔离库应用后发现还应强化组合 Run 约束，按前向 0016 演进，不重写已应用的 0015 或历史事实。构建观测只采信原生 WorkflowTaskCompleted，不从 EmployeeRelease、当前配置、进程 identity 或 inherited_build_id 推定新 Run 已执行。reconciler 对 open Run 也观测并追加 build 事实，不改变 Workflow 步骤/投影；空观测是真实未知。API 新增独立 `workflow_build_id` 与各 Run 的 `worker_build_observations`，保留并明确 deprecated 旧 `worker_build_id`，不覆盖旧首 Run 的遗留快照元数据。不可变 Trigger、同事件幂等/异参冲突与组合外键共同防止假证据。

真正旧代码实证：`test_m2_worker_upgrade.py` 从 S5 `701b19b` 的精确 Git 对象归档 Workflow/Contracts/Domain 源，独立进程优先加载旧模块；Task 和 Contracts 文件 SHA-256 与原 Git blob 一致，缺源失败而非跳过。子进程没有 DB/S3/OIDC 密钥。真实双人 OIDC 下原任务分别停在 waiting_input、waiting_approval；当前代码先 Replay 实际父/审批子 History，旧 Worker 正常 SIGTERM→shutdown→exit 0/drained 后才启动 S6 Worker。原两 Task 在相同 Run/first/current/generation=1 续跑完成；原生 History 含两个真实构建 `gridcrew-m2-s5-701b19b`、`gridcrew-m2-s6-compatible-v1`，没有 WorkflowTaskFailed，新代码回放所有完成父子 History。各 Task 仅一份 Deliverable/operation/Evidence，S3 真字节 SHA-256 一致；输入回执绑定原 Run，构建观测重复不增、同键异参/错 tenant/Run 拒绝，SQL 也拒绝另一 Task 的真实 Run。源快照 build 始终为 gridcrew-m2-file-verifier-v1，与实际两个 build 分开。

Agent 新增正常停止信号与 20 秒 graceful shutdown timeout，跨构建用例通过相同退出 helper 实证旧进程 drain。新手册 `M2_WORKER_COMPATIBILITY.md` 明确兼容 Replay 先行、受控停写/暂停计划、旧 poller 完全退出后启动新构建；S5 严格契约不读取新 continuation，不混用同队列旧、新 poller。没有启用未验证的自动路由，不声称零停机发布，也不把仅停启 Worker 当作灾备。

实际命令（均使用仓库 Node 24.18.0/pnpm 11.17.0 固定 PATH）：`scripts/verify_m2_s5_existing_project.py --project gridcrew-m1-m2s3 --database-name gridcrew_test_s4_regression_20260927 tests/integration/test_m2_worker_upgrade.py` 首轮 `1 passed, 0 skipped, exit 0`（5.03 秒）。扩展组合外键/真实首 Run 构建观测/旧源 hash 及每代续 Run 构建核验后，与 `test_m2_continue_as_new.py test_m2_s5_legacy_replay.py test_m2_reconcile_fairness.py` 合跑 `5 passed, 0 skipped, exit 0`（21.02 秒）；保持 8/16 轮自然阈值与所有旧/新 Run Replay，不加假续跑开关。

空库迁移实证：新增 `test_m2_s6_migrations.py`，只在核验过的隔离 PostgreSQL 服务新建 UUID 随机临时库，0→head、空 head→0009→head、漂移检查均执行。其余三种明确 SQL migration-only fixture 分别验证 0014 不能抹除 continued_as_new、0015 不能删除构建证据、0016 不能削弱证据范围；不是 Temporal 执行证明。首跑 `1 passed, 3 failed`（3.13 秒）：数据库确实拒绝三次降级，但测试误期待 SQLAlchemy DBAPIError，而该迁移脚本实际透出 asyncpg 原生异常。改为精确核验 SQLSTATE 23514/关闭约束或 P0001/保护原因，未放宽保护或改数据；复验 `4 passed, 0 skipped, exit 0`（2.87 秒），并核验拒绝后版本、行和约束仍完整，前向升级/漂移通过。两轮共 8 个新建临时库均已按已创建标志/唯一名字/所有者核验后删除，仅含本次可重建 fixture，无真实 Temporal History；原回归任务库未降级、清理或删除。

本接续增量新增/修改：application dispatch/tasks 的观测端口/读取记录；persistence models/dispatch/tasks；0015/0016；contracts/API 和生成 OpenAPI/TS；纯 History 构建核验；Agent lifecycle/main；实际旧 Worker probe、跨构建与新空库迁移测试、既有 CAN/启动/缺历史单元回归；数据/API 实施补记、运行手册/索引、状态和本计划。Ruff 全仓、mypy 231 源文件、8 项阈值/缺历史策略单元通过；生成契约成功，全仓与既有阶段完整回归另记最终结果，不提前声称通过。

完整既有阶段回归首次 `21 failed, 15 passed, exit 1`（217.45 秒）：S2/S3 原任务已有实际交付/关闭，但新的 build 观测在对账前拒绝了官方时间跳跃服务缺少 Started.workflow_id 的历史；对另一临时服务已不存在的历史直接 fetch 返回 INVALID_ARGUMENT，而 Describe 返回 NOT_FOUND，造成未知执行阻断批次。只读原生探针证实 Started.workflow_id 为空，但类型/队列/精确 Run 均一致；不是权限变更或成果损坏，不删失败样本/业务事实。修复为先核验 Describe 的 namespace/workflow/run/type/queue 与 tenant/task memo，再取精确 History 核验 Started 载荷；非空 Started.workflow_id 仍须一致，空字段由已核验 Describe 补强身份，不能伪造实际 build。缺失 Describe 仍标 unknown，公平推进后续执行，未把 INVALID_ARGUMENT 普遍当成功或忽略所有错误。

增加实际官方时间跳跃元数据探针（仅临时服务，不制造 DB Task/完成事实）与错 Task memo 拒绝；跨构建/探针/S2 全部合跑 `10 passed, 0 skipped, exit 0`（15.80 秒）。另外 4 项纯 protobuf 验证器单元证实空 History 拒绝、仅 Started/inherited_build_id 不构成实际 build、错租户拒绝以及续 Run 未完成 Workflow Task 时保持 observation_pending，`4 passed`（0.22 秒）；不冒称无 Worker 物理续 Run 已验收。Ruff 全仓与 mypy 232 源文件通过。

全仓首次复验在前端/生成契约全部通过后，因锁定 asyncpg 没有 py.typed 标记停在新测试导入；对该库的原生错误类型导入加精确 import-untyped 注记，不关闭全仓 strict 模式、不引入或升级依赖。随后全仓 `exit 0`，前端 15 项、Ruff 314、mypy 231、Python `239 passed, 86 deselected`（8.33 秒）、安全 416 文件、许可证/严格基线通过；此时新增的 4 项 verifier 单元尚未加入该次完整检查，当前最后代码的全仓与 46 项集成正在完整复跑，结果另记。此前一次回归入口因误写不存在文件名被脚本提前拒绝 `exit 2`，没有执行测试或修改资源；改用实际已有的 S2/S3/OIDC/S4 五个文件，不隐瞒 21 项首次失败。隔离环境仍无 Collector，真实 OTLP 连接拒绝/metrics 503 不能当 S6 观测门禁通过。

修复后完整组合最终 `46 passed, 0 skipped, exit 0`（257.35 秒）：前述 S2/S3/OIDC/S4 五文件共 36 项，加 `test_m2_worker_upgrade.py` 两项、`test_m2_continue_as_new.py` 两项、`test_m2_s5_legacy_replay.py` 一项、`test_m2_reconcile_fairness.py` 一项、`test_m2_s6_migrations.py` 四项。统一命令仍为固定 PATH 的 `scripts/verify_m2_s5_existing_project.py --project gridcrew-m1-m2s3 --database-name gridcrew_test_s4_regression_20260927` 后接以上十文件，使用 pytest_no_skip；包含实际双人浏览器审批和 Schedule 浏览器，未放宽版本门禁或禁用确定性校验。只保留两个第三方 websocket 弃用警告，没有通过删历史/改投影消除首次失败。

最后代码（含原生元数据修复与四项验证器单元）的全仓 `scripts/gridcrew.py check` 为 `exit 0`：生成 OpenAPI/TS 可重生、前端 15 项/lint/typecheck/build、Ruff 315 文件、mypy 232 源文件、Python `243 passed, 87 deselected`（7.19 秒）、安全 417 文件、382 Node/69 Python 许可证及严格资料/归档/原型基线全过。87 deselected 为设计上排除 integration/e2e，46 项相关集成已单独运行零跳过，不等于 S7 全量验收。Vite 大包和 Starlette/websocket 弃用仍为保留的非阻断提示；当前仍不把未启动 Collector 的 OTLP 失败当作观测通过。HEAD 仍是 S5 `701b19b`，本 S6 增量未提交，`git diff --check` 通过。

最后资源核验（只读）：本次迁移临时库剩余 0，最后完整组合新增的 4 个临时库也按已创建/唯一名/所有者证明清理，共 12 个仅 fixture 临时库可由测试重建，没有清理原任务库。所有 s6-upgrade/s6-continue 的 current Run 未关闭数为 0；四个原服务 running=true、paused=false、healthy，用户其他项目/round3a 未操作，所有本轮测试/检查进程已退出。最后两条跨构建原 Task 与两条 8/16 轮 native CAN 的脱敏 Task/Workflow/完整 Run 链保存在 [S6 执行引用](evidence/m2_s6_runtime_references.json)，它不是四类 History 样本归档，也不表示冻结候选。

2026-09-28 四类归档增量：`tests/m2_history_archive.py` 仅从两个已登记的真实自有 fixture 测试采集完整父子 History，目的地固定、拒绝 symlink/覆盖；普通集成不导出。补参与审批在原 live Query 等待状态中采集并再次核验，成功历史与补参历史为同一个原 Task/Run，完整前缀一致。新 `tests/fixtures/m2_history/` 共四类、8 份真实父子历史/4 份 manifest，保留 Task/Run/命令/patch/实际 build/事件时间顺序和载荷摘要。逐字节 SHA、采集时间、源文件 hash、精确 S5 源提交、真实 Server/SDK 版本、脱敏路径可核对；明确不是候选冻结、灾备或独立验收。

脱敏决策：只移除进程/本机 identity、sticky queue 本机名称及异常栈本地路径，不改正常业务队列、Payload、事件或 UUID。取消的 `gridcrew-command:<UUID>` 是语义证明，必须保留。所有 Payload 的 base64 被解码后扫描；凭据/邮箱/原文件正文、缺/坏 encoding、未知 metadata/type/codec/二进制正文拒绝，原生搜索属性只按锁定 SDK 已知类型处理。导出前对脱敏历史严格 Replay；没有清空 Payload 或关闭确定性检查。原生 history JSON 由 SDK 序列化并 SHA 固定，仅精确 corpus 的 history-\*.json 不经通用格式器变更字节；manifest 仍格式检查，安全/完整性/离线 Replay 不豁免。

初次采集命令：固定 PATH、`GRIDCREW_M2_HISTORY_CAPTURE_ROOT="$PWD/tests/fixtures/m2_history"`、`PYTEST_ADDOPTS="-k 'original_waiting or (command and not command_pending and not command_revoked and not command_recovery)'"`，既有隔离项目脚本后接 `test_m2_worker_upgrade.py test_m2_task_compensation.py`。首次 `2 failed, 6 deselected`（10.10 秒）：安全规则未识别 Temporal 原生搜索属性 type metadata，尚未写出样本；按已安装 SDK 解码已知 metadata/type 后第二次仍 `2 failed, 6 deselected`（10.07 秒）：sticky queue 含本机 identity，邮箱规则正确阻断。精确增加非业务 sticky 名称脱敏，不放宽 Payload 隐私或删原生搜索属性；第三次 `2 passed, 0 skipped, 6 deselected, exit 0`（14.19 秒），实际旧源等待→新构建原 Run 成功、真实 OIDC 取消/补偿及载荷/字节证据均继续核验。deselected 为明确采集子集，不称全量 M2。

离线门禁：新 `tests/test_m2_history_archive.py` 纳入非集成全仓检查，四类全部八份 Replay、原 Run 前缀/父子范围、SHA/事件数/真实 build、脱敏幂等和拒绝覆盖。初版 `14 passed`（2.18 秒），补充缺/坏 metadata 与仅原生 search attribute type 的反例后最终单独 `18 passed, exit 0`（2.20 秒）；未连接 DB/S3/OIDC/浏览器或 Temporal Server，缺归档失败不 skip。单独启动时保留 Pydantic core 延迟导入提示，不把它作为确定性失败忽略。完整手册见 `M2_HISTORY_REPLAY.md`。

未观察续 Run 实证：`m2_native_run_poll_gate.py` 仅使用既有锁定 grpcio，在自有 loopback 测试连接逐字转发实际 Server RPC/回包，暂存本 Task 新 Run 的真实 Poll/eager task，Token 不输出/落盘，不生成假的 History/task/result。`test_m2_continue_as_new.py` 新 `8-True` 用例仍经过真实八轮输入/审批与冻结阈值；旧 Worker 实际 shutdown 后父 Run 原生 ContinuedAsNew、新 Run Started 但 WorkflowTaskCompleted 数为 0。原生验证器 observation_pending，应用对账 unknown、非终态、无成果，尚不假装新 build/SQL执行链已被处理；公平批次仍推进。直连新 Worker 后同一原 Task 推进到 generation=2 并交付，一份成果/Evidence、旧回执去重/迟到防覆盖/父子 Replay 均通过，没有改队列/Workflow测试开关或开启版本路由。

此物理用例首跑 `1 failed, 2 deselected`（4.57 秒）：纯验证器确实返回 observation_pending，但测试误期待底层异常；应用适配器按既有契约映射为 WorkflowHistoryUnavailable。只修正精确断言，不修改平台处理；复验 `1 passed, 0 skipped, 2 deselected, exit 0`（16.48 秒）。故障断开时 SDK shutdown RPC 取消/连接警告是本次原生 transport 故障的实际结果，不冒称正常无故障优雅退出。正常退出另由真实旧源进程 SIGTERM/drain 用例证明。

首两次导出失败留下四个原等待 fixture，首次边界断言失败留下第五个原 CAN Task；全部保留，没有删事实、取消或建同名替代。只读精确确认后，新增 `verify_m2_s6_owned_waiting_resume.py` 限定唯一保留隔离库及固定 Task/first Run/代际：`40f62430-77b2-4c6a-bf04-d855db8b30f0` / `01a0e6f4-6f02-75af-a11f-6c57873e1fe0`；`67e7746a-eda2-46ea-a89f-446a80bd7bfe` / `01a0e6f4-6f1d-710d-abc3-6f0f3c7539fe`；`ec0e67fb-367c-4a5e-95a0-a863d523cce5` / `01a0e6f6-fd93-736f-bbef-be0a8c443c87`；`a500d9a9-1de5-47d9-a3a1-b3107a24b557` / `01a0e6f6-fdaf-7c4b-951a-517af58b5724`；`c7de13de-2bd7-414a-97dc-c21b1e535f6f` / `01a0e6fa-f3e5-7a4a-991d-adb696d44f43`。工具实际 `exit 0`，真实测试 OIDC 双主体、正常补参/审批、原链 generation=1/2、原 Task 一份成果及 S3 SHA、所有原 Run/审批子历史 Replay 均核验。只更新既有 fixture 身份绑定/会话，不改权限或执行状态，不作为生产/全新环境恢复入口。

完整兼容/补偿组合：固定 PATH 的既有隔离脚本后接 `test_m2_continue_as_new.py test_m2_worker_upgrade.py test_m2_task_compensation.py test_m2_s5_legacy_replay.py test_m2_reconcile_fairness.py`，最终 `13 passed, 0 skipped, exit 0`（195.09 秒）；包含八/十六轮/无 Worker 续 Run、旧代码跨构建和全部六种真实取消/补偿恢复，普通模式未覆盖归档。最后物理用例 Task `435c6ef2-a50d-475e-983c-3d69dae741e9`，Workflow `gc-task-v1-7fd5cc8982de4976bfab2cba744a343c-435c6ef2a50d475e983c3d69dae741e9`，first Run `01a0e702-27b0-7548-b8e9-d41c45156853` → current `d78b56e4-41b7-4dca-ab67-10c0ffc1570b`，generation=2/Completed；该引用不是新候选提交。

本增量修改文件：两个既有兼容/补偿测试与 CAN 用例；新 archive producer、离线/隐私测试、四类原生 fixture/manifest、native poll fault fixture、固定失败 fixture 接续工具；精确格式例外、History 手册/运行和开发索引/项目状态/证据索引/本计划。没有生产实现、API、依赖版本、旧迁移或架构基线变更。单文件 mypy 曾因没有以整个 monorepo 源检查而报告 workspace import-untyped，正式 `mypy .` 为 236 源文件通过，不加全局 ignore。全仓首次检查被12个原生/manifest JSON 格式差异拒绝，精确保留 SDK 原生 history 字节、格式化4份 manifest 后前端全部通过；第二次止于新增安全反例的 Ruff 排版，已格式化，最后完整结果另记，不能把前端通过当全仓通过。

本增量最后全仓 `check`：第三次在沙箱内为 `3 failed, 258 passed, 88 deselected`（7.42 秒），三个官方时间跳跃服务均因绑定本机端口被 Operation not permitted 拒绝启动，不是 Workflow 业务失败；新18项离线门禁全部通过。未改测试、关闭服务或 skip，使用本机端口所需执行权限后完整复跑 `exit 0`：前端15项/lint/typecheck/build、生成 OpenAPI/TS 可重生、Ruff321文件、mypy236源文件、Python `261 passed, 88 deselected`（8.62 秒）、安全436源文件、382 Node/69 Python许可证和严格资料/源 hash/文档/归档/原型基线全部通过。88 deselected 为普通 gate 排除 integration/e2e；13项相关实际集成另行执行零跳过，不等于 S7全量验收。Vite大包与Starlette弃用保持非阻断记录；没有以未运行 Collector 的 OTLP拒绝/metrics503证明 M2观测成功。

最后资源只读核验：所有 s6-upgrade/s6-continue current Run 的未关闭数为0（包括5个正常授权续跑后的失败原 fixture）；四个原服务 running=true/paused=false/healthy。13项集成、完整check、专项续跑和资料检查进程均已正常退出；未停止/覆盖/删除原服务、容器或卷，未碰用户 round3a。`git diff --check`、安全和严格基线均通过；HEAD仍S5 `701b19b`，本S6增量未暂存或提交。

当前剩余：真实 Trace/低基数指标/告警、全部 Worker 健康和退出异常路径；GridCrew/Keycloak/S3/Temporal 主存储及 Visibility 协调停写备份与空隔离恢复，原完成/等待/审批/待补偿任务及暂停 Schedule 不双跑；随后 S6 合取门禁/既有阶段回归和独立阶段提交。History/未观察边界/兼容/构建/空库子门禁通过不代表 S6 完成；S6 未阶段提交，S7/S8/M3 未进入、未冻结候选。

2026-09-28 Worker 运行保障增量：Observability 新增唯一自有 Worker lifecycle 与 loopback-only health server；Agent 旧 helper 保留接口转入它，Tool/Artifact 不再裸 gather。三类入口先就绪撤销再 SDK shutdown、正常 20 秒 grace、管理 soft deadline 30 秒/失败取消与非零退出、Compose hard stop 70 秒；启动 Temporal/engine/bucket 失败均清理已创建资源，初始化未完成的失败 Run 不等待永不完成的 SDK shutdown。某个同伴异常也清理其余 Worker，原异常不隐藏。健康只读原生 DescribeTaskQueue/服务健康与 PG/S3，不改业务状态或承担步骤执行。

实际 readiness 要求本进程 SDK running、两条 smoke/正式队列近期原生同 identity poller；时间 90 秒/允许未来 5 秒，缺时间/异进程/旧记录拒绝。每次探针最多 6 秒，观测过期失效；S3 线程探针超时后复用，不每轮叠加线程。HTTP 只有 live/ready、2 KiB/2 秒/最多16连接，不回显 Header/异常/凭据，容器内9101不发布。API 以六条队列并发只读探针检查三个服务，不再仅凭 smoke poller，保留集群近期观察而非实例 PID 的语义。默认每队列 Workflow/Activity 并发16、cache256、poller最多2（不超过执行并发），配置都有上限；这些是本地保守部署值，不是 SLA/性能承诺或 Workflow 状态变化，不新增依赖/ADR/版本路由。

低基数 `gridcrew_worker_poll_ready` 与 observation_age_seconds 由实际健康状态回调采集，只固定角色 agent/tool/artifact；未知 age 不导出，draining/失败/陈旧 readiness 为0，绝不以 SQL 或未知数据伪造成功。运维 API 只增加精确 prefix 与受限 role，不放行 task/tenant/command/run/identity 标签。新的独立 `infra/compose/observability-test.yaml` 使用已锁定正式 Collector/Jaeger 镜像和同一 Collector 配置，前置只读核验自有项目及四个回环端口空闲后启动；没有业务卷，没有改变/暂停原四服务或用户 round3a。保留观测项目供后续 S6 Trace/其余指标验证。

首轮单元/配置/部署测试42 passed（0.83秒），mypy240源通过；后增加 drain deadline/cancellation、原生 recency 和 API 双队列反例，全部相关单元55 passed（0.96秒）。这些 lifecycle double/protobuf/mock 仅为软件边界，不当作业务 Task/Temporal 运行证据。格式/strict typing 首检拒绝了新测试的属性 narrowing、SDK Any 和长行，修正后 mypy244源通过，没有关闭 strict 或加宽范围 ignore。

真实命令：固定 Node/pnpm PATH、`GRIDCREW_TEST_OTLP_ENDPOINT=http://127.0.0.1:14317 GRIDCREW_TEST_OTEL_METRICS_URL=http://127.0.0.1:18889/metrics GRIDCREW_TEST_JAEGER_URL=http://127.0.0.1:26686`，既有隔离脚本后接 `test_m2_worker_health.py`。首次1 failed/3 passed（27.37秒）：三类实际未注册 namespace 初始化非零退出已成功；跨进程 smoke 的 S3 往返因子进程没有保留 NO_PROXY 而命中本机失效代理，真实 Workflow 为 Failed，不能称健康链路全通过。所有自有子进程由 finally 正常停止，保留该失败 namespace/History，不删 Task/执行事实。对子进程明确 loopback NO_PROXY/no_proxy，不继承无关 OIDC/管理凭据，未修改业务实现、服务权限或测试断言以掩盖失败。

复验4 passed（33.16秒），实际三个入口在新一日保留 namespace 使用原队列名，未消费 default 旧回归任务；跨进程原生重试到第2次、PG、S3实际往返/hash与 Replay。Collector 实际先收到三个角色ready=1，再收到 SIGTERM/drain退出后的0；各进程exit0、健康端口拒绝连接、日志无实际 DB/S3密钥。回放的 Replayer 初版漏传既有 DATA_CONVERTER 引起7条 Pydantic弃用/格式提示，补上同一 converter 而非关闭确定性检查，扩展后6 passed/0 skipped（32.99秒），不再有该警告。

新增实际在途原生 Activity probe：HTTP draining=503且执行尚未完成时不提前退出；释放后真实Activity完成回包、SDKshutdown结束，父Workflow完成仍核验原生 Describe/History并Replay，不能把Activity返回当终态。另真实未注册SDKWorker与有效同伴并行启动，失败时有效同伴确实is_shutdown且不running。三个初始化失败入口均非零退出，不把失败 SDK初始化的 shutdown 永久等待作为 drain 成功。以上probe不创建GridCrew Task/命令/投影/Schedule，不能替代真实业务成果验收。

本增量修改：config/settings与.env.example，Observability health/lifecycle/指标allowlist及测试，Temporal纯只读poller helper及测试，三个Worker入口及Agent兼容wrapper，API六队列状态/单元，正式Compose就绪与退出、独立观测测试Compose，真实Worker/原生在途probe测试；健康手册、观测/兼容/测试/索引/项目状态及本计划。最终兼容组合、完整全仓和资源结果另记；仍未提交S6，不因本子门禁提前进S7。

本增量最后真实兼容组合：同一观测配置及固定PATH，既有隔离脚本后接 `test_m2_worker_health.py test_m2_worker_upgrade.py test_m2_continue_as_new.py`，11 passed/0 skipped/exit0（67.90秒）；包含三个真实入口/Collector、原生在途与失败清理、真实旧源SIGTERM→同Run新build、8/16轮及无Worker新Run物理边界。未因共用退出helper导致旧源兼容或未知观测退化。Worker smoke的真实namespace/Workflow/Run引用含首轮FAILED及三个后续COMPLETED，见 [健康运行引用](evidence/m2_s6_worker_health_references.json)；明确不是业务Task、History归档、灾备或冻结候选。

完整既有阶段回归：入口首次因误写不存在的 `test_m2_oidc_service_identity.py` 在路径检查拒绝exit2，没有读取凭据、执行测试或操作资源；改为真实已有的 `test_oidc_service_identity.py`，与 `test_m2_task_delivery.py test_m2_approval_delivery.py test_m2_schedule_create.py test_m2_schedule_sdk_probe.py` 合跑，36 passed/0 skipped/exit0（211.89秒），真实双人浏览器审批与Schedule链路仍成功。11与36组合顺序运行、不并发争用同一业务隔离库；只保留两个第三方websocket弃用提示，没有用删除旧History/改投影掩盖失败。

本增量全仓check最后exit0：生成OpenAPI/TS可重生、Prettier/lint/typecheck/build、前端15项、Ruff330文件、mypy244源、Python294 passed/94 deselected（8.91秒）、安全446源、382 Node/69 Python许可证、严格权威资料/源hash/链接/文档/归档/原型基线全部通过。94 deselected为普通门禁排除integration/e2e，47项有关真实集成另行运行零跳过，不称S7全量验收。新增只含原生执行引用的JSON后安全扫描447源通过、JSON格式通过；最终git diff --check与严格基线均exit0。Vite大包/Starlette弃用保持非阻断，不关闭门禁或升级依赖。

最后资源核验：范围仅business_key为s6-upgrade-/s6-continue-的35个自有Task，SQL只读事务中当前Run未关闭0，逐一真实TemporalDescribe当前Run open0/unknown0。四个原服务和新增两个观测服务均running=true/paused=false/healthy；所有验证进程和Worker子进程已退出，未暂停、覆盖或删除任何原容器/卷，未触碰round3a。保留观测项目继续供S6使用，不把保留服务当清理失败。HEAD仍S5 `701b19b`，S6仍未暂存/提交。

当前剩余（本段取代此前同日中间状态）：任务/命令Trace关联、其余M2低基数指标/告警；运行中原生fatal故障及dispatcher/publisher运行保障进一步核验；GridCrew/Keycloak/S3/Temporal主存储和Visibility的协调停写备份/空隔离目标恢复，原完成/补参/审批/待补偿任务与暂停Schedule不双跑。三类Worker正常健康/退出、启动失败与有效同伴清理子门禁通过，不冒称所有运行故障或完整可观测已覆盖。之后才能做S6合取门禁/独立提交，再进入S7全新环境复验/冻结候选；S8/M3未执行、候选未冻结。

2026-09-28 任务/命令追踪增量：API 创建有限真实 Span，只接受有界 W3C00 上下文并丢弃任意 baggage/tracestate；实际当前 Span traceparent 随已授权 ActorContext 写入既有固定 start/update 递送 payload/hash，不进入业务幂等摘要/Workflow DTO。dispatcher 从持久元数据建立有限实际 Producer Span，再由锁定 SDK 正式 TracingInterceptor 递送至 Workflow/Activity；旧或错误元数据创建真实根，绝不按字符串伪造父 Span。没有新迁移、框架依赖、公共契约字段或权限/生命周期规则，未改已接受架构/引入第二内核。

Tool/Artifact 注册纯 SDK Activity-only observer，正式固定名称映射为有限 operation；真实 attempt、有限耗时、完成/失败/取消、原生 namespace/Workflow/Run/Activity 与 typed UUID 摘取，不导出 DTO/正文/conditions/content_summary。真正结果返回后关联 stable operation、Artifact/Evidence；SQL Audit/Outbox 原事实仍通过真实 API trace_id/命令引用关联，不造数据库提交 Span。独立人工作业 Trace 通过 SDK 实际 Update link 接续原 Workflow Trace。SDK Workflow spans 是有限事件标记，不能冒称其零耗时为长期任务耗时；续 Run/Schedule/全部故障追踪仍待实证。

低基数新 attempt/retry/duration：原生 Activity attempt>1 才记 retry，只 operation/outcome，不加 tenant/task/command/run/operation/identity 标签。Metric adapter异常保留原执行返回/异常并只记固定无原始异常文本的观测不可用日志。SDK HTTP info/debug 原URL暴露 OIDC state/nonce/session code 的风险被收紧至warning，实际API仍按路由模板记录；日志不缓存已停止runtime的输出流，capture恢复其自有输出而非关闭下一测试日志。

实际证据环境为已核实原四服务加自有 Collector/Jaeger。每个 Trace 用例另建专属空 UUID 库与一日保留新namespace，用canonical dispatcher，避免默认全局扫描启动/对账回归库他人任务；新空库迁移前完整采用既有 bootstrap 权限，迁移后 append-only REVOKE 不放宽、不GRANT ALL。新空库/真实事实均保留，没有原库降级、删库、停服务或删卷。浏览器复用既有真实双用户审批UI，Task开始由实际API创建，不假称新增创建UI。

失败链全部保留：初次1 failed（1.22秒）测试重复创建 tenant_admin role；修正为共享既有角色正常assignment。第二次1 failed（1.19秒）新空库遗漏迁移前默认应用权限初始化；补齐仓库既有bootstrap而非事后放宽。第三次1 failed（3.59秒）误把SQL最近validated Activity投影当原生等待状态；第四次加等待仍1 failed（18.48秒），只读源代码确认此等待由parent Query与child round表达，纠正为原生Query/Describe/无成果事实，未改执行状态。随后API真实子门禁1 passed（4.92秒），双通道2 passed（18.39秒）。

两次等待断言失败留下原Task `3c640d0b-07f6-4149-baed-56bdecd87a99` / 原Run `01a0e7e9-24bb-7196-b6d3-95f902fdfeb4` 与 `f17ec8d6-88ab-4531-a900-6c03f8d112da` / 原Run `01a0e7ea-6936-7b93-9825-fa411b35db17`。只读精确定位后，`verify_m2_s6_owned_trace_resume.py` 在静态限定的两库/Task/Run/namespace核验总Task数1、首次/当前同Run/代际1/实际执行引用范围，通过真实测试OIDC正常审批。实际exit0，原Run完成、一份成果/Evidence/S3SHA、原父子History严格Replay和三个真实入口exit0。没有cancel/delete/替代Task/SQL改状态；详情与最后两条成功运行引用见 [追踪引用](evidence/m2_s6_trace_references.json)。

增加capture/受权指标查询与SDK URL日志保护后，组合1 failed/7 passed（49.49秒），第二runtime遇缓存PrintLogger指向已关闭capture；不缓存该输出流并归还测试自有捕获。后组合1 failed/7 passed（72.18秒）：实际Collector已有健康/重试点，但1048个GridCrew样本中458 Activity/475 HTTP/48 Worker，旧“前500点”截断隐藏Worker。保持1MiB/500返回/安全标签约束，改为按metric name公平有界取样（最多64名称/每名称500缓存），不以清Collector或伪造0修复。新增繁忙直方图/重试/worker软件反例，capture收尾恢复活输出流。首次相关40项单元在sandbox无端口权限4 failed/36 passed（4.94秒）；带必需loopback权限后40 passed（0.53秒），额外公平/大小上限及保护门禁28 passed（0.28秒）。单元double不当作业务运行证据；strict typing最后mypy251源通过，无新增依赖或宽泛ignore。

最后真实组合：固定PATH及三个观测endpoint，既有隔离脚本后接 `test_m2_trace_delivery.py test_m2_worker_health.py`，8 passed/0 skipped/exit0（51.34秒），仅两个上游websocket弃用提示。实际API/双用户浏览器命令Trace→三个独立Worker→原Task/Run/实际operation/Artifact/Evidence；父native Replay、一份成果与S3SHA、8 Audit/8 Outbox/真实SDK command link均核验。两个Task原Trace各28片段、命令Trace各3片段；在waitingApproval时API/递送span已结束。受权metrics API200、实际Collector failed/completed/retry与正常ready1→0、全部日志/Jaeger无实际S3/OIDC密钥/正文标记/URL参数。连续健康组合先暴露后修复截断，不把早期2passed当整体合取成功。

本增量修改：Application可选观测元数据传递、持久start/command payload；API有界上下文、dispatcher真实Span桥；Observability tracing/activity/logging/fair parser与软件反例；SDK Activity-only observer及Tool/Artifact注册；真实Trace用例/健康重试点核验、固定失败fixture续跑脚本；追踪手册/引用JSON/运行和开发索引/项目状态/本计划。未提前暂存或提交S6。

本增量最后兼容组合：既有隔离脚本后接 `test_m2_worker_upgrade.py test_m2_continue_as_new.py`，5 passed/0 skipped/exit0（35.92秒）；包括SDK构建元数据软件边界、真实S5源归档旧进程SIGTERM→原等待补参/审批Run由新build续跑、8/16轮真实续Run及无Worker新Run物理边界。软件元数据用例不冒称业务运行。然后同一原隔离库顺序复验 `test_m2_task_delivery.py test_m2_approval_delivery.py test_m2_schedule_create.py test_m2_schedule_sdk_probe.py test_oidc_service_identity.py`，36 passed/0 skipped/exit0（193.11秒），真实成果/审批浏览器/Schedule/身份权限仍通过；仅两个上游websocket弃用提示。8+5+36是本轮专项和既有回归组合，不是S6全量合取或S7。

本增量全仓check最后exit0：生成OpenAPI/TS可重生、Prettier/lint/typecheck/build、前端15项、Ruff338文件、mypy251源、Python317 passed/96 deselected（9.53秒）、安全456源、382 Node/69 Python许可证、严格权威资料/源hash/链接/文档/归档/原型基线全部通过。96 deselected为普通门禁排除integration/e2e，专项和既有回归另行零跳过，不用普通门禁替代完整M2验收。Vite大包及Starlette弃用提示仍非阻断，未关闭门禁或升级依赖。只对新引用JSON独立格式化，未改SHA固定的原生History字节。

最后只读资源核验：精确自有追踪库13个，其中3个初始化后无Task、10个各一Task，全部保留；原回归库 business_key 为 s6-upgrade-/s6-continue-的40个自有Task。SQL只读事务当前Run未关闭0；50个当前Run逐一真实TemporalDescribe均closed，open0/unknown0。此前两个等待断言失败的原Task已通过正常审批完成；未做前缀发现后的恢复/取消/删除/SQL改状态。四个原服务和两个观测服务均running=true/paused=false/healthy；保留观测服务继续供S6使用，未操作round3a。回归结束后本轮验证进程与Worker子进程均已退出。最后git diff --check、引用JSON格式、安全456源及严格基线复核均exit0，无暂存差异；HEAD仍S5 `701b19b`，S6未提交。

当前剩余（本段更新前段中间状态）：Continue-As-New/无客户端父的Schedule真实Trace与全部故障脱敏；其余M2 pending/unknown年龄、失败/重试/等待/计划延迟与overlap/补偿/投影落后指标和告警；运行中原生fatal及dispatcher/publisher运行保障；GridCrew/Keycloak/S3/Temporal主与Visibility协调停写、空隔离目标恢复四类原Task与暂停Schedule不双跑。完成以上后S6合取/单独提交，才进入S7新克隆/空卷/全量verify-m2/冻结候选；S8/M3未进入、候选未冻结。

2026-09-28 续Run与Schedule追踪增量（S6内）：在既有真实追踪门禁增加自然8轮退回/补参→两代Run、16条中间真实HTTP命令Trace、逐Run Replay；增加无客户端头的原生paused Schedule触发→实际高风险审批→真实成果/Evidence，以及等待后禁用服务身份仍拒绝交付的反例。每例继续专属空UUID库/一日namespace/canonical dispatcher/三个真实进程，不修改历史样本字节或旧库，不新增迁移/契约/依赖。

决定：Agent 使用锁定SDK `always_create_workflow_spans=True`生成有限真实headerless事件标记；SDK的Schedule RunWorkflow与StartActivity可以是不同真实根，缓存重放后也可能独立，按原生workflow/run关联而非伪造一个父Span。Schedule start Activity只把真实current Span元数据经原授权TaskService带入固定递送；无上下文则保留旧run相关引用。正常CAN仍沿SDK正式headers，两代真实RunWorkflow、Run登记Activity与最终原operation/Artifact/Evidence关联，不在Workflow中增加I/O或长等待Span。Jaeger v1 search在本机锁定服务404；按官方QueryService定义改用v3精确service/operation/workflow/run、10分钟/20深度/1MiB边界查询实际Trace ID，随后读取同一UI Trace，不替换服务/依赖。

首次实证组合1 failed/1 passed/2 deselected（12.97秒）：自然CAN追踪/两代Replay通过，Schedule已审批但旧交付复核把服务requester硬编码HUMAN而拒绝。按当前同租户membership/Principal事实解析仅human/service，经既有reader复核active membership、服务身份、grants/scope；审批人仍HUMAN独立复核，无请求体身份信任、无权限/策略放宽。7项软件边界passed（0.21秒），明确不当作实际交付。复验Schedule1 failed/3 deselected（8.79秒）仅为旧search404，Task/包装流程已实际完成、成果/hash/Replay已通过；正确v3查询后1 passed/3 deselected（8.73秒）。

撤销反例初次1 failed/4 deselected（4.39秒）：真实Task已Failed/无成果，测试误按tenant/principal查询reader无snapshot时的拒绝审计；既有安全语义将其匿名化为NULL。改为实际start Trace/固定内部来源/拒绝类别/NULL身份精确关联，不改审计实现。复验1 passed/4 deselected（9.10秒），原Task Failed、原包装流程按实际failed结束、成果对象真实404而非网络失败、零Evidence、拒绝审计、父/包装History Replay和三Worker exit0；该反例不冒称全部故障脱敏完成。

两个遗留原包装Run由新 `scripts/verify_m2_s6_owned_schedule_close.py`在静态限定库/Task/TaskRun/wrapperRun/namespace上，先核验实际Task Failed、每库一Task、一occurrence、零Evidence和paused Schedule，再正常Worker继续原包装流程；仅canonical对账真实关闭事实。首次工具exit0，原Task仍Failed/原Run不变、包装Run Completed、零Evidence/计划paused、三入口均exit0，严格Replay通过；三个SDK late pydantic_core导入warning保留披露。没有Reset/Start/Cancel/Approve原失败Task、删库/History或用新Task冒充其恢复。两确切目标：库e90245cb87a24c8881be488fd9486013中Task `57f0c119-3780-41cd-ae04-2337bade7104`、Run `01a0e80f-c3cf-7852-a21b-43449c163fc5`、wrapper Run `01a0e80f-c2ee-7b3e-8061-60944c98128c`；库ac5b5da47e73455585bffb1e0103e9ee中Task `a45dfbf4-e401-4bbd-8b20-ec9ef1dca849`、Run `01a0e81b-3cc3-7a6a-aa9d-e4fb77142e06`、wrapper Run `01a0e81b-3be8-721e-9e16-52c044ab69e0`，完整库名/namespace固定在脚本。追加原生输入解码在sandbox外核验tenant/Task，未抑制warning、放宽sandbox或关闭确定性检查。

完整组合入口：固定PATH及三个实际观测endpoint，既有隔离脚本后接 `test_m2_trace_delivery.py test_m2_worker_health.py test_m2_worker_upgrade.py test_m2_continue_as_new.py`。首次1 failed/15 passed/exit1（170.39秒），CAN成果/逐Run Replay已通过，但首个Jaeger读取只等artifact.commit，对账TaskRecord片段稍晚抵达而被判缺失。同一实际Trace `51de337377901bbdf5716e7aaf747461`只读复查已有190片段/1真实task.record、Run `d2b0fb46-c7ed-4383-bbdd-30a4d1b1dfee`。改为有限等待全部必需片段的交集后才判断，不补零/改任务/清后端或隐藏首次失败；完整复验结果另记。

本增量修改文件：`workers/agent/src/gridcrew_worker_agent/main.py`、`workers/tool/src/gridcrew_worker_tool/schedule_activities.py`、`packages/py/persistence/src/gridcrew_persistence/task_activities.py`、新增 `packages/py/persistence/tests/test_delivery_requester_identity.py`、扩展 `tests/integration/test_m2_trace_delivery.py`、新增固定包装续查脚本；追踪/测试/观测手册、脚本说明、项目状态和本计划随验证更新。Ruff/strict typing修复了长行和测试直接导入无stubs的botocore异常；改为核验实际S3 404响应而非宽泛异常即当作缺失，没有加ignore/关闭strict/增依赖。

本增量首次全仓check已exit0：前端15、Ruff340文件、mypy253源、Python324 passed/99 deselected（9.30秒）、安全458源、382 Node/69 Python许可证、生成契约/格式/类型/build与严格权威资料/源hash/链接/文档/归档/原型基线。99 deselected为普通门禁排除integration/e2e，不替代专项组合/整体S6；追加有限观测等待、最终引用/文档与工具后的最终复核另记。S6仍未暂存/提交，不提前进S7。

最后完整组合 `16 passed, 0 skipped, exit 0`（110.84秒）：五条追踪路径、三类Worker真实健康/初始化异常/正常drain、旧源原等待Run跨build、8/16轮续Run和无Worker未知边界通过；其中SDK metadata软件边界不当作业务交付证据。原Task自然两代Run的实际Trace190片段/16条中间命令link，Schedule实际任务Trace30片段且headerless包装标记为独立真实根；成果字节/hash、逐Run/包装Replay及服务撤销零成果反例全部核验。没有复写首次失败Task/Run，三个实际Worker均正常exit0。随后按同一既有隔离入口顺序复验 `test_m2_task_delivery.py test_m2_approval_delivery.py test_m2_schedule_create.py test_m2_schedule_sdk_probe.py test_oidc_service_identity.py`，`36 passed, 0 skipped, exit 0`（193.07秒），既有成果/审批浏览器/Schedule/身份门禁继续通过。两组各2个上游websocket弃用提示保留，不改版本或忽略。

最后完整全仓check `exit 0`：前端15、Ruff340文件、mypy253源、Python324 passed/99 deselected（8.76秒）、安全459源、382 Node/69 Python许可证、契约可重生/格式/lint/类型/build和严格资料/源hash/文档/归档/原型基线均通过。Vite大包、Starlette弃用提示继续记录；99 deselected为普通门禁显式排除integration/e2e，不称全量S6/M2通过。仅格式化新增引用JSON，未修改SHA固定的原生History文件。

最后只读资源核验：29个精确自有trace UUID库均保留，3个为空、26个各一Task；原回归库仅查询s6-upgrade-/s6-continue-的50个自有Task。113个真实Task Run（71 Completed、37 ContinuedAsNew、5 Failed）及9个原包装Run（Completed）逐一Describe，与SQL关闭事实一致，未关闭0/状态不一致0；9个自有原生Schedule仍paused。此核验只读事务、未执行任何恢复/取消/删除/审批/状态改写。原失败Task及原Run保持Failed，不冒称成功恢复。四个原服务及Collector/Jaeger共六个服务running=true/paused=false/healthy；本轮测试/检查/Worker/浏览器进程全部退出，无遗留。最新引用、组合与只读统计见 [续Run/Schedule追踪证据](evidence/m2_s6_run_schedule_trace_references.json)，不是History归档、候选或灾备证据。HEAD仍S5 `701b19b9de2f285a0f81d0720f77795bb6c5af4f`，无暂存差异，S6未提交。

当前剩余（本段替代前段中间状态）：完整SDK故障路径Trace/日志脱敏；其余M2递送pending/unknown年龄、失败/重试/等待、计划延迟/overlap、补偿、投影落后实际指标与告警；运行中fatal和dispatcher/publisher运行保障；GridCrew/Keycloak/S3/Temporal主与Visibility协调停写备份、空隔离目标恢复四类原Task与暂停Schedule不双跑。下一步先核验SDK实际异常导出边界，不能以本轮安全拒绝反例替代全部故障隐私门禁。以上完成后才做S6合取/单独阶段提交，再进入S7；S7后冻结停止交S8独立验收，不进入M3。

2026-09-28—29 异常观测增量（S6内，当前组合未通过）：锁定SDK软件实证发现原 `TracingInterceptor` 的异常event、status.description及标准日志三个表面都包含合成敏感异常消息。新增 `gridcrew_observability/privacy.py` 的统一export只读视图与JSON日志边界：保留真实Span/context/parent/link、时间/类型/状态码、有限异常类别、注册操作名和受检执行引用；删除原异常消息/栈、未知event/attribute、TraceState和原始日志args/extra。原业务异常继续传播、原生失败/重试/取消/History不改，实际下游export失败也不返回成功。Runtime接入唯一OTLP出口；标准和structlog均不格式化异常正文，uncaught进程仍非零退出。Settings验证在日志配置前也不渲染完整输入环境。没有权限、Workflow业务编排、契约、迁移、依赖或镜像版本变化。

SDK Core经显式process-local缓存Runtime的官方LogForwardingConfig进入同一安全Python输出，仍保留WARN/ERROR，不让原生stderr/任意Core fields绕过；三个Worker、API和dispatcher的Client显式使用该Runtime，不替换外部/default Runtime，也不在Workflow沙箱中创建Runtime。该实现仍受后述Tool退出失败门禁阻断，不能称运行保障已完成。新真实故障fixture使用唯一UUID namespace/queue、独立实际进程和相同产品导出/日志配置，不产生或伪装正式Task/Artifact/Evidence；专门证明SDK真实故障回调，正常业务追踪/既有阶段回归仍须在本改动后复跑。

软件边界首次39 passed（0.22秒），增加SDK包装日志identifier与启动配置输入保护后56 passed（0.25秒）；最初strict typing拒绝structlog processor签名、LogRecord extra静态访问、SDK Any返回和Settings构造，均精确修正，未加全局ignore；最后mypy259源/全仓Ruff通过。原软件复现只输出三个unsafe布尔值，没有输出异常正文/凭据，也不当作业务运行。

真实入口仍是固定PATH、三个自有观测endpoint、原 `verify_m2_s5_existing_project.py --project gridcrew-m1-m2s3 --database-name gridcrew_test_s4_regression_20260927`。新 `test_m2_fault_trace_privacy.py` 首次4 failed/3 passed（10.54秒）：SDK LoggerAdapter附加上下文导致固定日志分类不匹配；Query实际映射WorkflowQueryFailedError而非底层RPCError；服务端Activity超时不能要求Worker产生一个伪造的Activity failure日志。已采用SDK固定ActivityFailure identifier、精确客户端异常类型和真实native timeout事件；原首次History/namespace保留，不删失败记录、不新建Task冒充恢复。

追加 `test_m2_worker_health.py` 的组合复验1 failed/12 passed/exit1（143.16秒）。六个真实retry/Activity失败/Workflow失败/Query失败/timeout/cancel已核验原生终态、保留合成输入/真实失败History、严格Replay、实际Jaeger无消息/栈/正文标记、Worker正常exit0；uncaught真实进程非零且无原错误/栈。正常三角色readiness/Collector/SIGTERM和Agent/Artifact未注册namespace退出通过，但Tool在Server已只读确认NOT_FOUND的namespace超过原40秒退出期限，组合未通过，未放宽超时或隐藏失败。该测试finally已清理自己的进程；只读进程核验无遗留。启动拒绝的真实原因由独立DescribeNamespace证明，而非依赖输出原错误消息。

2026-09-28诊断请求因自动审批审核额度耗尽未执行，不是安全拒绝；没有绕过审批。2026-09-29继续先核对时间（23:32:53 UTC，对应本地07:32）与HEAD仍S5/无暂存，再向原审批通道请求同一自有进程诊断；实际结果另记。下一步定位Tool退出阻断，补齐Update/validator故障与在途取消证据，重新执行故障/健康及业务追踪/既有回归，全仓check；再继续其余S6指标/告警、运行中fatal/递送保障及协调灾备。此增量和先前子门禁均不能代表S6合取完成，不提交S6、不进S7、不冻结候选、不执行S8/M3。

本增量文件：Observability新增privacy与软件反例、runtime统一出口/日志；Config settings与验证反例；Temporal SDK process runtime_logging；API runtime与Agent/Tool/Artifact/dispatcher入口；新telemetry fault Workflow/进程/真实集成，以及worker health精确Server拒绝验证；本计划、追踪/测试/观测说明与项目状态随后补齐最终实证。SDK fault fixture代码与结构均不是新增专业业务或第二执行内核。

2026-09-29 退出与故障实证接续（仍为S6子范围）：SDK源码证明validate在is_running之前；新增确定性反例首次1 failed/9 deselected，原管理器对未启动同伴等待不能结束的shutdown。现在只取消未开始轮询的自有初始化协程，已运行Worker仍按原SDK drain。新两个反例通过。67项软件组合首次4 failed/63 passed仅因沙箱禁止loopback bind，获准原范围重跑67 passed（0.58秒），没有skip或改弱检查。真实健康六项仍2 failed/4 passed（112.17秒），Tool/Artifact超过原40秒，故初始化修正未被误记为解决全部退出问题。

持续捕获诊断证明两条真实Worker.run约0.39秒抛RuntimeError，telemetry、asyncio.run及安全异常hook均结束，但12/20秒仍不退出。只终止该诊断子进程（-15），不是通过证据。异常帧保留SDK原生对象是待验证假设，不把线程栈当完整原生死锁证明。在诊断子进程用标准库清理已结束异常链帧和循环引用后，实际0.50秒自然exit1。产品仅在未捕获、已致命的进程hook采用该清理，保留原异常对象/消息/因果及非零结果，正常handled/propagated业务异常和native History不变；不使用私有SDK生命周期或强制exit。17项privacy软件边界通过（0.19秒），含弱引用实证；最终Ruff/mypy259源通过。

新增真实Update失败、validator拒绝和严格已启动Activity取消。accepted后失败保留原生Update completed failure；validator拒绝无accepted/completed事件；两者Workflow仍开放到正常finish信号后Completed。首次2 failed/7 passed（12.71秒）是错误要求SDK completed-span自动ERROR；锁定源码只record_exception，修正检查为保留真实状态码、核验真实异常event/Update结果。复验9 passed/0 skipped（11.93秒）：retry、Activity/Workflow/Query/Update/validator/timeout/物理在途cancel及uncaught，原合成输入/失败History与严格Replay不改，Jaeger/日志无正文或栈；每例仅自有namespace/queue，不产生正式Task/成果。

退出修正后的完整故障/健康组合15 passed/0 skipped/exit0（45.42秒）：三角色未注册namespace均在原40秒内自然非零，正常readiness/Collector/SIGTERM、在途drain及有效同伴清理通过。之后有效同伴测试收紧为先观察其真实自有poller再触发另一SDK初始化失败，避免把未启动对象误作运行Worker；故障/正常追踪/健康/旧源/续Run五文件组合正在复跑，结果不提前记为通过。只读自有故障审计36条Run全部关闭，含首次Query断言失败的 `01a0e843-7635-7e0e-9856-5f7b510f78eb` 自然TimedOut；保留原namespace/History，无恢复/取消/删除/Reset或替代业务Task。

本次首个全仓check exit0：345 Python/108 deselected、前端15、Ruff346文件、mypy259源、安全465源、382 Node/69 Python许可证与严格基线。它发生在致命帧清理最后修改前，不能代表当前最终树；最终全仓和既有36项业务/浏览器回归待复跑。自动审批额度问题已解除，仍走原审批通道、不扩权。当前HEAD仍S5、无暂存，S6合取未满足不提交；其余指标/告警、运行中fatal/递送保障和协调灾备仍待实施，不进入S7/S8/M3。

本增量最终组合25 passed/0 skipped/exit0（125.87秒），文件顺序为fault_trace_privacy、trace_delivery、worker_health、worker_upgrade、continue_as_new；有效同伴已有真实自有poller，更新测试后仍通过。正常四条业务交付、两代Run/16命令link/190实际Span、真实浏览器、Schedule 30片段与撤权零成果均在隐私改动后通过，业务字节/审计/Outbox/Replay不退化。随后同一隔离入口的既有task_delivery、approval_delivery、schedule_create、schedule_sdk_probe、oidc_service_identity五文件36 passed/0 skipped/exit0（219.73秒），两组各两个上游websocket弃用提示仍保留。最新8条基础设施故障、4条正式交付和1条正式拒绝的真实引用见 [故障增量证据](evidence/m2_s6_fault_trace_references.json)，不覆盖前轮失败，也不当History归档或候选。

当前代码及已落盘说明的完整全仓check exit0：346 Python/108 deselected（8.91秒）、前端15、Ruff346文件、mypy259源、安全466源、382 Node/69 Python许可证、可重生契约和严格源资料/文档/链接/原型/归档基线；Starlette弃用与Vite大包提示保留。最终引用/资源状态补记后，仅文档/格式/安全/基线再核验，不需要以重复实际业务操作重造证据。

最终只读资源审计首次应用身份ProgrammingError，补充安全阶段/SQLSTATE显示42501：早期半初始化库的tasks表存在但未授应用角色SELECT，并非已证缺表。使用已有测试迁移身份和只读事务完成原精确范围审计，没有Grant/DDL/迁移/执行事实写入：34个自有trace库保留，3个零Task；31个trace Task及原回归库55个s6-upgrade/continue Task，共128个原生Task Run（80 Completed/42 ContinuedAsNew/6 Failed）和11个原包装Run全部关闭、SQL/native一致，11个Schedule仍paused。另44个基础设施故障Run全关闭（19 Completed/18 Failed/6 Canceled/1自然TimedOut）；原失败Query/Update断言记录均保留，不Reset或用新Task冒充恢复。六个原验证服务均running/未paused/healthy；本轮测试、Worker和浏览器无匹配遗留进程，服务/库/History不删除，继续供S6使用。

当前剩余（本段替代所有此前中间状态）：SDK故障/正常追踪与启动退出子路径已有上述实证；其余M2任务/命令递送pending/unknown年龄、原生失败/重试/等待、Schedule延迟/overlap、补偿、投影落后的低基数指标与实际告警；运行中native fatal及dispatcher/publisher生命周期保障；GridCrew/Keycloak/S3/Temporal主和Visibility协调停写备份，在空隔离目标恢复原完成/补参/审批/待补偿Task和暂停Schedule不双跑。下一步从这些观测/告警契约及现有读取代码开始，不重复制造已通过SDK故障记录。上述合取通过并单独提交S6后才能S7；HEAD仍 `701b19b9de2f285a0f81d0720f77795bb6c5af4f`、无暂存，候选未冻结，S8/M3不进入。

2026-09-29 执行观测增量（S6内，合取未通过）：application新增只读事实DTO/port，persistence以READ ONLY/REPEATABLE READ和2秒statement timeout读取既有传输聚合、精确Run和Schedule绑定，无迁移、权限放宽或第二执行状态机；dispatcher拥有观察协程，8并发，SQL/native/Schedule期限3/12/8秒、每RPC2秒，默认512 Run/64 Schedule及硬上限2048/256。Run只统计未关闭与近1小时关闭的诊断窗口，不声称全历史成功率。超限/身份不符/失败/过期标未知；TaskGroup取消并等待同批读取，不用gather首错留下同伴；未知不补零、没有对象不创造年龄。Task state Query仅新增最高已发起projection_sequence，旧Query缺字段仅投影未知，不改业务执行/History。原生关闭未对账实际年龄和代际/序号落后计数分离，移除人为0.001秒。有限Gauge/本地规则与安全固定告警事件、M2 Prometheus严格白名单接入原观测出口，不使用task/tenant/Run/正文作instrument标签，不驱动恢复。

首次Ruff三处未通过（长行和两处吞错）先修复；首次软件68项通过，类型263源通过。原隔离入口误传-k参数被拒绝exit2、零测试/无新资源。真实Collector首次1 failed/4 deselected（17.85秒）：自动附加job/instance/scope，严格解析器全部拒绝，正式Task创建前失败；空库保留，不用新Task冒充恢复。核验锁定SDK公开Resource detector与实际五个元数据后，仅固定服务/scope/空version/schema与合法instance UUID通过，保留有限service_name而不公开UUID。未知字段/重复标签/非法枚举/非有限或负值整点拒绝，不去掉执行ID后改称聚合。API单项初验1 passed/4 deselected（65.92秒）只是中间结果；随后收紧当前真实进程Resource关联，防另一保留实例的零值假清除。

当前完整五条trace_delivery组合5 passed/0 skipped/exit0（108.62秒）：API实际pending年龄60.825752秒触发告警，没有回填created_at；唯一Agent正常停止后实际Query约2.153481秒不可读，native/projection未知，无新Gauge假零，原Task/Run随同一namespace Worker恢复继续。真实审批等待、8轮两代Run及原生关闭未对账/对账后告警清除均通过。两个自有暂停Schedule由原严格Schedule client按真实40秒前名义时间触发，迟发分别40.456298/40.732395秒（不是客户端网络SLA）；等待期间第二次实际触发overlap skip，原生num_actions仍1、SQL仅原一个Task。四份原成果bytes/hash、Audit/Outbox、真实浏览器、逐Run严格Replay继续通过；撤权原Task保持Failed和零成果，原包装自然关闭，不抹掉拒绝。两个websocket上游弃用提示保留。

独立dispatcher首次1 failed（1.37秒）：测试误设不使用的worker_health_port=0，被Settings在业务启动前拒绝；改为合法但不绑定的9101，没有放宽验证。复验1 passed/0 skipped/exit0（31.71秒）：唯一namespace/专属空库，服务端实际SHOW transaction_read_only=on，四组件原生/SQL空范围已知零、Collector真实产品进程数据、SIGTERM自然exit0、停止后同一真实resource available全部0。tasks/dispatch仍0，不把空范围观察当正式Task交付。入口补齐engine/Client初始化失败清理、正常信号当前批drain与自有observer清理；并发fatal不能因stop隐藏的确定性软件反例仍须与完整运行中native fatal/publisher保障区分。

最终针对软件93 passed（0.67秒）、零跳过，Ruff与mypy265源通过；包括有限模式、旧Query、跨身份拒绝、读取同伴清理/取消、新鲜度、快照不累加、告警变化只报一次、启动清理及fatal并发stop原异常保留。最新实际引用/测量/首次失败见 [执行观测证据](evidence/m2_s6_execution_observation_references.json)，说明见 [执行观测手册](../runbooks/M2_EXECUTION_OBSERVATION.md)。最新只读审计仅最后五个精确trace自有库：5 Task/6原Run（4 Completed/1 ContinuedAsNew/1 Failed），全部关闭、SQL/native一致，2个Schedule均paused、各1 action/1 overlap skip；不改权限或执行事实。早前失败/空库、原回归库、全部History和用户round3a保留。当前完整全仓check随后执行，不能以此前346项结果代替新树。

当前增量文件：application/observation、persistence/observation；dispatcher/observation、main及新软件测试；config Settings/测试与.env.example参数；temporal_workflows/task只读Query元数据；observability/prometheus、privacy及Prometheus测试；startup清理测试；trace_delivery增强、m2_execution_observation辅助、独立dispatcher集成；本计划/PROJECT_STATUS/TESTING、执行观测手册及runbooks索引、新引用JSON。没有依赖/锁文件/镜像变更，没有重要架构变更需ADR；新Query字段不成为生命周期权威。

当前剩余（替代前述本增量待验证状态）：真实待补参/Activity retry/待补偿/失败及递送unknown/quarantine完整指标告警证据；运行中native fatal、publisher生命周期与完整递送保障；GridCrew/Keycloak/S3/Temporal主和Visibility协调停写备份，空隔离目标恢复四类原Task和暂停Schedule不双跑。独立dispatcher正常空范围子证据已通过，不代表全部运行保障。S6合取与单独提交之前不进入S7；HEAD仍701b19b、候选未冻结、不执行S8/M3。

当前增量完整全仓check最终exit0：Python396 passed/109 deselected（9.30秒）、前端15、Ruff353文件、mypy265源、安全474源、382 Node/69 Python许可证，契约可重生与严格权威资料/源hash/文档/链接/原型/归档基线通过。Starlette弃用与Vite大包提示保留。109 deselected是常规明确排除integration/e2e，实际五条交付及独立dispatcher共6项另行零skip通过，不称S6全部完成。首次尝试以不存在的.tools/bin/pnpm路径格式化未执行（格式命令失败），正式check经冻结PATH解析的pnpm仍完整exit0；docs是默认格式排除目录，因此最后指定只格式化本增量文档/引用JSON，再核验文档/安全/严格基线。没有格式化SHA固定的原生History。测得Agent未知2.153481秒为从读取开始到实际Collector断言结束的总窗，不是单独RPC线时或生产SLA；RPC仍固定2秒期限。当前HEAD仍S5、无暂存，S6不提交。

最后仅指定本增量文档/JSON的格式和解析、严格基线/安全474源、diff检查均exit0；SHA固定History未被格式化。六个原自有服务running=true/paused=false/healthy，库/History/服务未删除。进程核验首次因ps包含非UTF-8字节UnicodeDecodeError失败，仅改只读解码为replacement后完成，本轮验证/Worker/dispatcher/check入口匹配0，无进程或权限变更；无暂存，HEAD仍S5。上述最终资源状态已写入新引用JSON。下一步先补齐尚缺的真实故障/等待/补偿与unknown/quarantine观测，再完成运行中fatal/publisher和协调灾备，不能以本增量代替S6合取。

2026-09-29 补参/补偿/未知/隔离观测接续（S6内）：在既有真实八轮续Run中读取原Task的waiting_input并实际导出；撤权后的原Failed Task实际触发workflow_failure告警。补偿测试配置真实OTLP时使用专属UUID空库和唯一namespace，普通S5模式保持原行为；新有限辅助仅允许已登记两种测试库前缀、验证既有PG项目/健康/回环端口，使用批准的迁移前bootstrap，不在迁移后改权限，不扫描或递送保留回归Task。

首个五条追踪与补偿组合为5 passed/1 failed/exit1（122.73秒）：五条交付/追踪含新补参/失败观测全部通过，首次补偿观测断言错误使用展示名cancelled而非原生指标canceled。断言修正同时把新unknown计数查询的标签改为既有transport_kind，不改产品枚举/状态或RPC期限。首次原补偿Task已原生取消、对账并Replay，其库、Run和关闭事实保留。补偿完整复验6 passed/0 skipped/exit0（160.68秒）：实际pending Activity attempt>1告警、六次失败后的原待补偿、授权恢复和原关闭后告警清除；二次恢复六次失败的真实RPC超时产生outcome_unknown，原回执核验/第二条授权恢复后unknown告警清除。现再增加真实最早创建年龄的Collector精确断言，最终完整组合尚在运行，不能用中间结果代替。

新增实际身份冲突隔离用例：接受正常OIDC Task后在该专属namespace创建另一类型/队列的真实Server冲突探针，不启动Worker或伪造回包；正式start_or_find核验身份拒绝，按原1/2/4/8秒退避与5次上限进入quarantined。首次fixture查询错用不存在的task_id列，1 failed/exit1（1.62秒）；改用既有target_id，没有迁移或产品修改。原失败Task与pending/attempt1保留、冲突探针仅在finally原生终止，不删除事实。复验1 passed/0 skipped/exit0（17.09秒），实测最早创建年龄15.692600秒、实际Collector告警0→1；probe终止后隔离仍存在且不被再次认领，Task仍无执行链/Activity operation/成果，不把probe当业务完成或自动恢复。首次命令误用127.0.1回环缩写，复验用规范127.0.0.1，证据保留实际参数。

当前完整工程check首跑前端通过后因新fixture一行缩进被Ruff拒绝；格式化后完整复验exit0：Python396 passed/110 deselected（10.08秒）、前端15、Ruff354文件、mypy266源、安全475源、锁定382 Node/69 Python许可证、契约可重生及严格资料/归档/原型/源hash基线通过。110项是普通门禁排除integration/e2e，不等于实际全量验收；针对软件93项也通过（0.50秒）。Starlette/Vite和真实浏览器的两条上游websocket提示保留，不调整版本或关闭检查。

本次修改文件：test_m2_trace_delivery的只读观测断言；test_m2_task_compensation的专属范围、指标与有限错误类型输出（不打印原错误正文）；m2_execution_observation的严格空库辅助；新test_m2_dispatch_quarantine_observation；本计划/状态/测试/观测手册与[补偿观测引用](evidence/m2_s6_compensation_observation_references.json)。没有业务实现、迁移、公共契约、依赖或架构变化。最终12项真实组合与资源复核结果另记；随后仍须完成运行中native fatal、publisher/dispatcher完整保障和含Temporal主/Visibility的协调停写空目标恢复。S6合取未通过、未阶段提交；HEAD仍701b19b、候选未冻结，S7/S8/M3不进入。

本接续最终12项实际完整组合：固定Node/pnpm PATH、原三个OTLP/Collector/Jaeger回环endpoint、PYTEST_ADDOPTS="-rP -x"，既有隔离入口后接test_m2_trace_delivery.py、test_m2_task_compensation.py、test_m2_dispatch_quarantine_observation.py；12 passed/0 failed/0 skipped/0 deselected/exit0（291.35秒），保留两个上游websocket弃用。包含当前代码的全部五条真实交付/追踪、六种补偿和实际身份冲突；未知Update的最早创建年龄20.053235秒已实际导出并精确比对，不称进入unknown的持续时间或生产RPC SLA。原Task成果bytes/hash、Artifact/Evidence分离、Audit/Outbox、关闭和逐业务Run严格Replay继续核验；冲突probe没有Worker/业务Run/结果，不把它称Replay业务样本。

最后只读复核范围明确为本接续的26个精确UUID自有库（中间通过、最终组合及两次失败原Task）：26 Task、25业务Run全部原生关闭/SQL一致（8 Completed、2 ContinuedAsNew、2 Failed、13 Canceled），4个Schedule均暂停、各1 action/1 overlap skip；3个身份冲突probe均原生Terminated，均非业务Run。三个未启动Task中，两条真实隔离transport保留quarantined/attempt5；首次查询失败原Task保留pending/attempt1，无执行链，不自动恢复、不伪装完成。六个原自有服务全部running/未暂停/healthy；验证/Worker/dispatcher/check入口匹配0，资源、失败库、原History及用户round3a未删除或改动。当前源文件SHA与有限原执行引用/告警/完整审计已写入[新引用JSON](evidence/m2_s6_compensation_observation_references.json)，它不是候选冻结、History归档或灾备证据。

当前剩余（替代本接续待复核状态）：运行中native SDK fatal、publisher/dispatcher完整生命周期/递送保障；GridCrew/Keycloak/S3/Temporal主和Visibility同切点协调停写备份、空隔离目标恢复原完成/补参/审批/待补偿Task和暂停Schedule不双跑；随后S6合取门禁及单独阶段提交。观测等待/补偿/unknown/quarantine子证据已补齐，不用测试数量替代剩余门禁。当前HEAD仍701b19b、无暂存，S6未提交；S7未开始/候选未冻结，不执行S8/M3。

最后仅格式化本接续5个Markdown/引用JSON（默认docs排除需显式指定），未格式化SHA固定原生History；JSON解析/4个当前代码SHA精确比对、严格资料/文档/归档/原型/源hash基线、安全476源与diff检查均exit0。暂存变化0、HEAD仍完整S5提交。运行/依赖未变，当前剩余与停点不变；下一次接续从运行中native fatal与publisher保障开始，不重复重造已通过观测Task。

2026-09-29 publisher/SDK运行期fatal接续（仍在S6）：代码核对发现 publisher 独立入口未接管正常停止信号，且 engine/store/service 初始化在旧清理范围之外。新增 stdlib-only 独占进程信号辅助，publisher 收到 SIGTERM/SIGINT 只停止下次批次认领，等待当前 consumer/ACK，再 dispose 和 OTLP shutdown；所有已创建资源在启动失败也清理，dispose失败不漏OTLP。dispatcher 原信号入口复用同一辅助，不改变正式递送/命令/定时协议。Compose 为两者显式添加70秒 supervisor grace，不重建保留容器；持续阻塞的 hard stop 不是优雅成功，不增加新执行内核/业务期限/依赖/权限。

初轮软件验证因替身没有 Span context manager 导致第8项等待；精确核实并中断仅本轮pytest进程，7 passed/exit2（268.59秒）保留，未停止任何业务服务。替身与有界finally修正后63项全部通过（0.56秒）。新隐私断言误把未允许的任意模块前缀当类型，1 failed/79 passed（0.68秒）；保留原严格前缀策略，只允许固定BrokenThreadPool类型，完整80项复验通过（0.58秒）。它们都是软件边界，不冒充物理运行。

真实publisher首次1 failed/exit1（16.52秒），测试把未使用的Worker健康端口设为0导致Settings拒绝；原接受Task/空库保留。第二次1 failed/exit1（16.71秒），普通迁移角色不能读取另一应用角色的pg_stat_activity详细信息，故检查超时；改查实际pg_locks未授予锁和精确pg_blocking_pids，不扩大权限或回显SQL。完整复验2 passed/0 skipped/exit0（5.42秒）：SIGTERM时实际consumer仍被锁、进程仍在，释放后当前事件delivered/Inbox1且第二真实事件pending/attempt0；强杀只针对自有子进程（预期-9），原Inbox事务已提交、ACK实际被锁，自然两秒租约后正式重启attempt2/Inbox1/checkpoint1，自然exit0。实际当前Collector实例delivered1；事件不可变SHA和原Task事实SHA不变，没有执行链/Run/执行投影/Activity operation/成果，不能称业务Task已运行。新严格空库辅助只增加已登记publisher UUID前缀；先前SHA固定引用仍为当时快照，不改历史证据。

真实运行期SDKfatal首次1 failed/exit1（21.20秒）：已初始化轮询后真实线程池故障进入SDK，但fixture误期望直接BrokenExecutor；锁定SDK实际在\_activity.run包装RuntimeError，cause是BrokenThreadPool。未改SDK/产品异常，修正预期与callback后1 passed/0 skipped/exit0（10.98秒）。四个实际poller/Collector ready1后，Server确认兄弟Activity STARTED，真实线程池初始化失败触发SDK致命队列；同一RuntimeError及cause保留、兄弟Activity完成、两SDKshutdown、ready0/健康关闭、无停止信号而自然exit1。原两个辅助Workflow实际Failed/Completed并严格Replay，无GridCrew业务事实；首个失败namespace/History保留。只证明SDK执行器fatal共用管理路径，不泛称生产运输层故障或三类Worker业务交付。

完整工程check首轮前端通过后因沙箱外默认uv缓存拒绝exit2，没有声称代码通过；改用项目专属UV_CACHE_DIR并原范围获准本地健康套接字后完整check exit0：406 Python/113常规integration/e2e排除（9.20秒）、15前端、Ruff360文件、mypy272源、安全482源、锁定382 Node/69 Python许可证、契约/严格资料/原型/归档/源hash基线通过。保留Starlette弃用与Vite体积提示，不调整依赖、屏蔽检查或称远程CI已运行。四文件实际10项完整组合正在复验；最后原范围资源审计、当前代码SHA及有限引用另记。

本次修改：observability/process与4项单元、publisher入口及5项清理单元、dispatcher信号入口、Compose/架构上限反例、privacy固定类型/单元；publisher实际用例、SDK辅助Workflow/子进程与真实fatal用例、严格空库辅助、本计划/状态/测试/两个手册/证据引用。未修改公共业务契约、迁移、依赖版本或架构基线。当前仍需实际在途dispatcher正式递送停止保障、GridCrew/Keycloak/S3/Temporal主和Visibility同切点停写备份与空隔离目标恢复（原完成/补参/审批/待补偿Task及暂停Schedule）实测RTO/切点；随后才能S6合取并单独阶段提交。HEAD仍701b19b，S6不提前提交，候选未冻结，不执行S7/S8/M3。

本接续最终补记（替代本次待复验状态）：固定工具链PATH、原两个OTLP/Collector回环endpoint、PYTEST_ADDOPTS="-rP -x"；既有隔离入口完整执行worker_health/publisher_lifecycle/sdk_runtime_fatal/dispatcher_observation四文件，10 passed/0 failed/0 skipped/0 deselected/exit0（79.94秒）。三类真实入口/重试/正常信号、运行中SDKfatal及物理publisher新路径均由当前代码完整组合通过，dispatcher仍只是实际空范围观测/自然停止，不冒充正式递送在途保障。保留初始化探针的原生Core namespace warning；非产品进程的合成namespace元数据不含业务正文或凭据，没有关闭日志检查。

只读审计精确本轮六个publisher UUID库及一个最终dispatcher观测库：共8个接受Task，全部start transport仍pending/attempt0、无执行链/Run/执行投影/Activity operation/成果/Schedule；五条技术事件delivered/Inbox1，三个刻意未认领事件pending/Inbox0。第二次锁检查失败原事件在finally释放锁后自然递送，不冒充其失败用例通过。三个SDKfatal namespace的六个原探针Run全部关闭：2 Failed/2 Completed来自通过用例，首个失败的2 Terminated只作保留失败事实。六个原服务running/未暂停/healthy，验证/Worker/publisher/dispatcher入口匹配0；未删除/重写库、namespace/History、用户round3a或既有卷。14个当前代码SHA、两轮publisher/SDK真实引用、首次失败与完整精确资源审计已落盘到[进程生命周期引用](evidence/m2_s6_process_lifecycle_references.json)，不是History归档、候选冻结或灾备证据。

当前剩余：实际在途dispatcher正式递送停止保障及同切点协调停写/空目标恢复/RTO；之后完整S6合取与独立阶段提交。运行期SDK执行器fatal和publisher物理停止/重启子证据已补齐，不泛称Core运输fatal、生产SLA或全部运行保障通过。当前HEAD仍701b19b，暂存变化0、S6未提交，S7/S8/M3不进入。最后文档/引用格式与严格资料、安全/源码SHA核验另行记录，不重造已通过Task。

2026-09-29在途dispatcher递送接续（S6内，当前剩余替代前述未验状态）：新增 `test_m2_dispatcher_lifecycle.py` 使用同一严格空UUID库/真实OIDC/S3输入辅助，不改辅助或新增宽泛权限。库沿用publisher测试前缀只表示已批准自有bootstrap，不在dispatcher用例启动publisher。唯一namespace、固定正式Task的实际StartWorkflowExecution响应已由原Server返回后才被回环gRPC故障夹具暂扣；全部其他RPC及原请求/响应字节不变，不伪造接受、History、执行或结果。独立Describe验证原Run真实Running/启动已接受，而SQL仍leased/attempt1、尚无执行链；接受第二真实Task后SIGTERM，进程仍等待原回包。释放真实回包后当前ACK/同一Run入库、自然exit0，第二start仍pending/attempt0、不产生执行链。原10秒启动门槛/业务定时/租约和SDK均未改变。

随后三个不修改的产品Worker入口只在原namespace/自有库继续原第一个Run：实际成果字节/hash、源摘要、Artifact/Evidence、SQL/native Completed及严格Replay均通过，三个Worker自然exit0；第二Task继续未认领，无成果。独立子门禁首次即1 passed/0 skipped/exit0（4.71秒），保留SDK初次沙箱pydantic_core导入的3条上游提示及gRPC父进程fork提示。新的五文件完整组合（worker_health/publisher_lifecycle/sdk_runtime_fatal/dispatcher_observation/dispatcher_lifecycle）11 passed/0 failed/0 skipped/0 deselected/exit0（74.39秒），不是用窄用例代替完整本子门禁组合。当前完整check exit0：406 Python/114常规integration/e2e排除（9.18秒）、15前端、Ruff361文件/mypy273源、安全484源、382 Node/69 Python许可证、契约/严格资料/归档/原型/源hash基线通过。没有新增产品业务代码、迁移、公共契约、依赖或架构变化。

最新只读审计精确12个自有UUID库（之前失败与通过、最终组合、两个在途dispatcher库）共15 Task：两条实际业务原Run均Completed/SQL关闭与执行投影一致、各1 Activity operation/1成果；13个刻意未启动Task仍pending/attempt0，不假称完成。四个SDKfatal namespace共8辅助Run关闭（3 Failed/3 Completed/原失败2 Terminated），非业务样本；两条实际dispatcher业务Run的原引用、成果hash、7个当前代码SHA及新完整组合/精确资源审计保存于[在途递送引用](evidence/m2_s6_dispatcher_drain_references.json)。六个保留服务全部running/未暂停/healthy、本轮入口进程匹配0；所有失败库/namespace/History、用户round3a与既有卷保留。之前进程引用JSON仍是其当时完整10项/7库快照，不改写为新11项或当前12库。

当前下一步直接推进含Temporal主/Visibility的同切点协调停写备份、空隔离目标恢复原完成/补参/审批/待补偿Task及暂停Schedule、RTO/丢失/重复核验；M1备份或Worker重启不能替代。已读取现有M1备份/恢复工具与验证/生成器及相关M2架构切点要求，尚未实施或执行M2灾备，不用阅读/计划当进度完成。灾备通过后才能S6合取并独立阶段提交。当前HEAD仍701b19b，S6未提交/未整体通过；S7候选未冻结，不执行S8/M3。

最后仅格式化7个本增量Markdown/引用JSON，严格资料/文档/原型/归档/源hash基线、安全485源与diff检查均exit0；两个当前引用的14/7项代码SHA分别精确比对通过。HEAD仍完整S5提交、暂存0，服务/依赖未改变。此次接续是progress：退出逻辑实现、实际publisher/SDKfatal/在途dispatcher子门禁和原任务成果/Replay改变了可验事实；当前剩余真实灾备不因这些通过而缩减或冒充完成。

2026-09-29 四库持久层灾备接续（S6 内的部分子门禁，不是四状态业务恢复）：新增 `scripts/m2_backup_restore.py`、独立 `scripts/verify_m2_persistence_restore.py`、仅自有项目回环端口 override 和 [协调恢复手册](../runbooks/M2_COORDINATED_RESTORE.md)。M1 工具行为不变；M2 在全部写入者关闭、源 Temporal 正常退出、四库无客户端/prepared transaction 后导出 GridCrew/Keycloak/Temporal 主与 Visibility 四份锁定 custom archive 及实际 S3 字节。逐表正文、序列、所有者/函数/ACL/default privileges、对象 hash 在前后与目标核验，ArtifactVersion 引用另查。四库恢复使用原领域所有者、保留 archive 权限，不用管理员导入或恢复后全表授权。源/目标项目/专属网络/回环 URL/数据库角色/实际 image ID 强核验，空库空桶与显式确认前置；部分恢复、非空目标不重导、不清库。原 namespace UUID、原 Run/实际 History 在空目标恢复，不重造或改执行状态；计划必须始终暂停。

私有环境和完整介质在仓库外0700目录/0600文件，不写用户.env、不输出连接串/容器Config.Env/Keycloak内部材料。新独立入口只创建随机本地自有项目，源/目标凭据独立，目标恢复 Keycloak 原用户/client 后使用原凭据重新换服务 Token；不是人类 OIDC/browser 验收。锁定主版本与 SHA 不变，当前镜像可选已批准缓存别名必须同 digest，PG client 仅允许两个已登记的18.4同摘要引用。未改变架构、业务契约、现有迁移、依赖版本、服务端权限或原回归环境。此小样本只运行技术 Workflow/Schedule/S3 对象，九个项目中的 GridCrew tasks 等七张业务执行事实表均为0；不能冒称正式 Task、成果、四状态恢复或 M2-17 完成。

如实失败记录：首次新入口 exit1，原包装未保存底层失败正文，确切原因未证，不能事后断言镜像 registry 故障；原空配置随后复用同 SHA 缓存别名。实际源初始化四服务健康、三个一次性初始化 exit0，但 `compose up --wait` 把正常退出误判失败；入口现分别核验真实一次性退出码，拒绝重跑。后两次前置失败为 Docker Go 模板在无 Health 的一次性容器取值、`compose create --no-deps` 不支持，修正只读模板和命令后前置通过。首个真实恢复1 failed（8.29秒）：四库正文均一致，20个业务表因目标初始化默认 arw 与 archive 增量 ACL 累积保留了源不允许的 UPDATE。失败目标/原完整切点不改、不重复导入；仅在已核验全空目标且默认授权等同批准源 bootstrap 时，导入前撤回这一项默认表授权，再由 archive 恢复原逐表 ACL/default privileges。有效权限摘要只规范化 ACL 顺序/NULL隐式owner，不忽略实际授权差异。静态限定的原切点在另一个新空目标1 passed（16.02秒），原 manifest SHA `53ced02ceff1874c91c6d6a9f0cc00bd9bd26446eba056de4a2cf0e569579a41` 未变；两原Run恢复/续跑/Replay。该历史通过发生在最后成员退役/poller辅助修改前，不把它写成当前代码全新通过。

第二组全新演练1 failed（33.06秒）：四库/权限/S3/OIDC/原History已核验，首次 Query UNAVAILABLE/Not enough hosts；原目标RestartCount0、稍后未重启即就绪。有限原运行恢复实测exit0，继续同一等待Run并Replay两个原Run，原Schedule暂停/0发生、源未变；这是原失败夹具核验，不是完整全新 pytest 通过。第三组1 failed（64.04秒）：只读原队列诊断 UNKNOWN/transport，实际Server记录 ringpop bootstrap Fatal（join duration 53.274246484s exceeded max 30s）、Supervisor自动重启1次/OOMfalse，不能称纯就绪延迟或成功结果。其原等待Run仍Running保留，不Reset/终止/另造替代完成。

锁定Temporal1.31.2原生membership源码及实际故障证明：bootstrap选择最近20秒心跳，48小时成员记录仍在恢复库；隔离网段的新鲜源地址不可达。新增导入/校验后、两Server都关闭时的只读部署屏障，最多45秒等待旧成员心跳自然退出原生候选窗，不删原成员、改时钟/服务端配置或漏备份表。外部技术门禁再观察本次唯一Worker identity的原队列真实poller（最多90秒，单次只读RPC3秒），仅UNAVAILABLE/DEADLINE_EXCEEDED等待，UNKNOWN/鉴权等直接失败；不扩大产品期限/SDK重试。核验目标Server同一StartedAt且RestartCount0，不用Compose端口健康或固定sleep代替Matching就绪。官方锁定源码链接和部署边界见协调恢复手册。

当前源码最终全新门禁1 passed/0 failed/0 skipped/0 deselected/exit0（35.71秒），备份 `888b354f-466a-43cf-8fbc-56da18c39135`、自有源 `gridcrew-m2-s6-dr-505d920253e7-source` 与空目标 `gridcrew-m2-s6-dr-505d920253e7-restore`。四库正文/实际有效权限/默认权限/序列/S3字节元数据、原namespace UUID、完成和等待Run原History、同一等待RunSignal完成及两个严格Replay、新发服务Token原主体、非空再导拒绝、源未变和Schedule暂停/0发生均通过，目标Server零重启。切点3.034215秒，持久导入/校验16.025734秒（含成员自然退役12.913811秒），原队列poller0.207937秒、原生技术探针续跑0.232398秒；这些不是业务RTO。实际引用、九项当前源码/override SHA、首次失败/保留环境与审计见[持久层恢复引用](evidence/m2_s6_persistence_restore_references.json)，完整dump/History/敏感manifest不入Git。

软件定向33项通过（0.21秒），覆盖M1不变、空目标/所有权/URL/版本/损坏/路径/私有文件/ACL/poller错误边界。当前全仓check exit0：437 Python/116常规integration/e2e排除（10.82秒）、15前端、Ruff370文件、mypy281源、安全495源、锁定382 Node/69 Python许可证、契约可重生与严格资料/文档/原型/归档/源hash基线；前一435项check安全阶段真实拒绝测试dummy凭据字面量，改明显test占位值、不关扫描后通过。定向 readiness 首次缺 RPCError 第三参数导致1 failed/32 passed且mypy报错，修正后33 passed。Starlette弃用/Vite体积等上游提示保留，无远程CI声明。最后仅格式化本增量文档/引用并重新核验资料、安全和源码hash，不更改已通过Python逻辑或固定原生History。

最后只读复核精确九个自有项目（四源/五目标）：四源全部四库原始快照和S3仍与各自原切点一致；九项目tasks/workflow_execution_runs/task_deliverables/evidence/activity_operations/task_commands/schedule_bindings均0，实际各桶1技术对象字节/元数据一致。源PG/S3健康、Temporal停止Exit0、Keycloak停止Exit143、初始化Exit0；不能把Keycloak143称正常0退出。首个ACL失败目标Temporal/Keycloak仍只创建未运行，部分恢复保留。其余四目标健康，第三失败目标Temporal重启1、其余0；四在线目标的8个原技术Run副本只读Describe为7 Completed/1 Running，4个Schedule暂停/0发生；不将恢复副本合计成新业务Task。原22个确切容器身份全部保留核验，六个原验证服务和用户round3a健康/未暂停，12个无关已退出容器不动；本轮入口/pytest进程匹配0。无删除、双源Worker、重启保留项目或用户数据写入。

当前剩余（替代此前“尚未实施灾备”的中间状态）：在新自有源用正式三类Worker/API/命令/人类OIDC建立完成、waiting_input、waiting_approval、compensation_pending四类原业务Task及原Schedule，扩展完整业务镜像/build/config与全部入口停写清单，同切点四库/S3备份→空隔离目标恢复，验证原成果/Evidence/Audit、拒绝与批准权限、补参/审批/受控恢复原Run、原生关闭/SQL一致、计划不双跑以及真实业务RTO/丢失/重复。不得以本次0业务Task技术探针或Worker重启代替。完成后才做S6合取和单独阶段提交；S7全新克隆空卷最终verify-m2随后实施，S7冻结候选停止交S8、不执行S8或M3。HEAD仍完整S5 `701b19b9de2f285a0f81d0720f77795bb6c5af4f`、暂存0，S6未提交/未整体通过，候选为null。本次是持久层实现和实际恢复的progress，不是停止门禁或范围/授权变化。

本持久层增量最后核验：8个指定Markdown/引用JSON格式完成，端口override格式检查未变，当前9项源SHA与原进程生命周期14项/在途dispatcher7项源SHA精确比对通过，新脱敏引用与本轮私有安全结果相符；JSON解析、严格资料/文档/源hash/原型/归档基线、安全496源与diff检查均exit0。未更改已通过实现或固定原生History，HEAD仍完整S5、暂存0。下一接续从四类真实业务Task恢复夹具和完整业务停写/build/config清单开始，当前S6状态与串行停点不变。

2026-09-29 四状态业务灾备接续（S6 内，未通过）：新增 `verify_m2_business_restore.py`、`m2_business_dr_support.py` 和真实业务集成夹具。源使用实际人类 OIDC 授权码/PKCE、正式 API/应用服务和三类锁定 host SDK Worker/真实存储 adapter；只有专属待补偿 Task 使用已有真实失败/在途辅助。API 使用生产 ASGI 路由，不占用或联系用户的8000端口，不把它称浏览器验收或三个容器进程。原 issuer 在源身份服务关闭后由目标接管，重新登录核验原主体。计划要求四类原 Task 和一次实际正式暂停 Schedule occurrence、正式补参/审批/恢复命令、原生关闭/Replay和原字节；该完整夹具尚未通过，不能宣称 M2-17 或业务 RTO。

新增服务端 `api_maintenance_mode`，默认 false，只通过受控运行配置开启，无公开开关/请求头绕过；开启时 `/auth/` 及非 GET/HEAD/OPTIONS 返回契约 `GC-MAINTENANCE-MODE`/503/Retry-After60，普通只读和健康保持原权限。真正切点仍须关闭 API/所有客户端，不把只读会话刷新当数据库停写。修改 Settings、API middleware、`.env.example`（不改用户 `.env`）及基础 Compose 的配置传递，配9项软件测试。首次测试因错误码不符既有契约、未授权只读用例期望错误而9项失败，修正后9通过，再与应用/CSRF/Settings组合68通过（4.41秒）。全仓工程检查446 Python/117常规集成排除（10.72秒）、15前端、Ruff374/mypy285、安全500源、382 Node/69 Python许可证、契约可重生及严格资料基线均通过；此检查发生在后述内存约束/启动零重启检查之前，不冒称最新全仓复验。

首组业务源 `gridcrew-m2-s6-dr-7a5ea7dad942-source` / 空目标 `gridcrew-m2-s6-dr-7a5ea7dad942-restore`，私有目录 `gridcrew-m2-s6-dr-business-aunj6la3`：真实人类登录并创建4个原 Task 后，夹具仅做发送而漏调正式关闭对账；native Completed 的查询投影停在 result_recorded，60秒等待超时。保持在途的另一个 Task 同时耗尽真实 record_result Activity timeout/retry 并原生 Failed，实际尚未发送取消。1 failed/exit1（72.58秒），发生在备份之前，未生成业务恢复成功介质。原2个待审批父子 Run、原 Completed/Failed、SQL事实与全部资源保留；不得把它们称已恢复/待补偿/关闭。修正为实际 `reconcile_closed` 并在接受/启动后保存私有原 Task/Run journal，未直接写执行状态、重置或删除原 Task。

第二组 `gridcrew-m2-s6-dr-b3578202fe29-source`，私有目录 `gridcrew-m2-s6-dr-business-f8bum4tr`：在4服务前置启动时 Compose 报身份服务 unhealthy、exit1，尚未初始化业务schema/创建Task/目标容器。其后 Supervisor 自动重启3次并 healthy；日志确认两次 Java 进程 Killed，当前 OOMKilled=false、cgroup oom_kill=0、历史 Docker events 已无记录，不能断言 OOM 根因或把随后健康当门禁通过。锁定镜像 kc.sh 确认容器默认初始堆50%/最大70%，实际该容器无内存上限，共享 Docker VM7.748GiB。仅为之后新建专属灾备 profile 加1GiB内存上限与128/384MiB堆，基础 Keycloak/镜像版本、保留项目/用户服务不变；新增源 Temporal/Keycloak 启动零重启检查。定向架构/维护模式22通过（1.33秒），完整新业务复验进行中；未知根因仍如实保留。具体原失败执行引用见[业务恢复接续引用](evidence/m2_s6_business_restore_references.json)。

当前剩余：修复并完整实跑业务恢复夹具，补齐不可变事实/Audit、权限拒绝无副作用、原 Run 不替换、丢失/重复与真实恢复计时；随后最新全仓与 S6 合取及单独提交。当前仍完整 S5 HEAD701b19b、无阶段提交、候选 null，S7/S8/M3 未开始。不得用首次失败原 Task 或技术四库存储子门禁替代四状态业务通过；没有依赖/批准架构版本变更。

本业务接续第三次实跑1 failed（44.42秒），`gridcrew-m2-s6-dr-5bb0f4c30a06-source` / 空目标与 `gridcrew-m2-s6-dr-business-hslxyzg0` 保留：已实际完成原任务、请求补参/等待审批、原生取消及六次真实补偿失败后待补偿；正式计划创建403。原因是夹具仅给服务主体成果权限，没有既有S4要求的 workspace member/task:create；新源明确复用既有member角色做范围内assignment，不扩展基线政策/产品权限。此组未备份，4原父Run只读Describe为1 Completed/3 Running，SQL为1 completed/2 validated/1 compensation_pending、计划0。waiting_input/approval来自最后有Worker时的原生Query，不把validated投影改写成权威等待状态。原Tasks/History未Reset/删除/重造；其身份服务后来自动重启1次也保留。两次只读诊断分别误用不存在的SQL列、向已无Worker队列Query导致真实context canceled，随后改正确execution_projections/close_status字段与3秒只读Describe，没有扩大产品期限或修改数据。

第四、第五次前置源 `gridcrew-m2-s6-dr-db87561b10dd-source` 与 `gridcrew-m2-s6-dr-28d3cf44e15f-source`，私有目录分别 `gridcrew-m2-s6-dr-business-zgtulb24` / `gridcrew-m2-s6-dr-business-pd61qgwm`：启动零重启检查均实际拒绝Keycloak RestartCount1，未启动业务夹具。第五次容器实际内存上限1GiB，当前OOMfalse/cgroup oom_kill0；共享VM仅489552KiB可用，不能断言此前精确杀进程根因。没有将健康重试算通过。第三次授权配置修改首次Ruff真实拒绝一行超长，拆行后检查与285源mypy均通过。

为停止继续积累启动环境，先核验第二/第四源业务库完全空，再仅停止其两精确身份容器；第二源停时RestartCount已增至4。另只读核验前轮四个在线技术目标：业务Task/命令/正式计划0、技术Schedule均暂停/0 action，仅停止四个精确空闲Keycloak。总计六容器保持可恢复停止状态、Exit143，不称正常0；所有容器/卷/dump/日志和原技术History保留，未停止Temporal、保留业务源、原用户服务或round3a。共享VM可用内存随后2309604KiB。前轮九项目资源审计是当时历史，不冒称目前四目标身份服务仍在线；实际资源变更与精确ID已补入业务接续引用，没有生产切换/删除或改权限。

夹具进一步增加切点伴随清单hash绑定、全行SHA的原12类不可变事实包含关系、拒绝/非法/重复命令前后7类业务副作用事实不变、5原Task/Run/chain不替换、8原Run加唯一批准第二轮child共9严格Replay、原成果不丢失/不重复与Audit追加。只对原生Query确认等待阶段，保留实际SQL投影，不造等待行；记录锁文件、三类Worker build/配置及实际辅助代码SHA。当前Ruff/mypy285通过，完整新业务复验仍进行，不能用新断言代码本身当实际通过或RTO。S6仍未整体通过/未提交，S7/S8/M3停点不变。

第六次实际业务夹具1 failed（52.87秒），`gridcrew-m2-s6-dr-2e44f63db59f-source` / 空目标与私有 `gridcrew-m2-s6-dr-business-_34h3uly` 保留：源启动零重启通过、正式暂停计划触发一次并生成第五个真实Task；但取消接受在待补偿Task实际record_result Activity开始之前，故它没有交付Artifact/Evidence，源成果集合断言正确拒绝。未备份，不把no_delivery补偿冒称交付后恢复。修正为等待已有真实Activity post-delivery event、核验原API确有1交付后再发送取消；不伪造事件或改产品流程。

第七次1 failed（79.60秒），源/目标 `gridcrew-m2-s6-dr-9f56880977d0-{source,restore}`，私有 `gridcrew-m2-s6-dr-business-b72wnny0`：已实际建立四状态原Task及一次正式计划，完成四库/ACL/S3切点备份 `87eec99e-5fec-4eb2-9516-27595098aa07` 和空目标持久恢复，切点3.643129秒、持久恢复8.229063秒，仍不是业务RTO。重新导出History的原始JSON hash不符；只读逐8个原Run复核，事件数均相同、每一完整protobuf事件完全相等、无追加事件。锁定SDK `WorkflowHistory.to_json` 直接调用无sorted map keys的MessageToJson，因此正文语义相同但map顺序不稳定。原归档文件hash校验仍保留，新增严格全事件/确定性protobuf byte比较，拒绝payload、少事件或多事件，不比较子集或脱敏影子。4个软件反例通过（0.18秒），新辅助与原归档均不格式化改写原History。源/目标/原5Task和8Run保留，目标尚无业务Worker/恢复命令，不把此次持久层成功当完整业务成功。

前瞻核对补参权限发现member基线不含task:provide_input；新源用既有版本化自定义角色helper仅给原owner一个本workspace的input动作，保留必须原assignee的人类限制，不授予审批/恢复，也不修改member/tenant_admin基线。该helper也纳入实际源码SHA清单。新增辅助初轮mypy真实拒绝整数EventType与变量类型重用，修正为原枚举/独立变量；Ruff格式修正后287源严格类型与定向维护/恢复/原事件边界44项通过（1.51秒），没有忽略类型检查。

第八次仅前置源 `gridcrew-m2-s6-dr-2f3a5a5cfa60-source` / 私有 `gridcrew-m2-s6-dr-business-7wztl5j9` 仍被启动零重启检查拒绝（Keycloak1，Temporal0、共享VM可用450840KiB），业务pytest未启动，源业务库全空已只读确认；不能以稍后healthy当通过。第五空失败源已再次验证全空，仅其精确Keycloak停止保留，未影响业务源/用户服务。最新全仓第一次运行实际451选中中的7项因沙箱拒绝本地回环绑定/锁定测试Server启动失败（444 passed/7 failed/117 deselected，16.80秒）；前端/格式/Ruff376/mypy287/安全503/许可证/严格资料通过不抵消Python失败。正在按已授权本地测试权限完整复验，任一失败立即停止，不改测试跳过或吞错。本轮源SHA与完整业务恢复尚须最终结果；S6未通过/未提交，S7/S8/M3停点不变。

最新完整工程复验采用立即失败退出，已授权本地回环/锁定测试Server正常启动：451 Python passed/117常规integration/e2e排除（11.46秒）、15前端、Ruff376/mypy287、安全503源、382 Node/69 Python许可证、契约可重生及严格权威资料/源hash基线全部通过、exit0。Starlette/Vite既有上游提示保留，无远程CI声明。随后仅修正业务集成断言将投影chain_sequence错误当作Run代数的混淆，按既有契约使用run_generation1；不改产品投影、允许事件链序号正常递增。该最后测试改动之后Ruff格式/lint/mypy287通过，完整业务门禁仍未通过，工程通过不替代真实恢复。

最后释放资源前再次只读核验第二/第四/第五/第八四个失败源：GridCrew schema全空、无非系统native执行/计划（第二无default，后三default空）；先仅停止第八空闲Keycloak和四个Temporal，再停止四个PG/S3，共13个本轮精确支持容器。此前三个Keycloak已停止；全部容器/卷/日志保留，不删除网络，不停止实际业务源或用户服务。精确ID见业务接续引用的附加空源支持清单。随后VM可用1875416KiB，原PG/S3/Keycloak/Temporal、Collector/Jaeger和用户round3a均running/healthy。这里明确停止了空失败源Temporal，替代此前“只停身份服务”的历史操作范围，不冒称所有保留服务目前在线。

第九次前置源 `gridcrew-m2-s6-dr-64bb0fde79d4-source` / 私有 `gridcrew-m2-s6-dr-business-79fjaw4g` 实际启动/init成功、Temporal和Keycloak均RestartCount0；但空目标 `gridcrew-m2-s6-dr-64bb0fde79d4-restore` 创建网络失败：Docker明确报告 `all predefined address pools have been fully subnetted`。只读核验源业务库仍全空、目标容器0；现有32网络，其中22个为本轮/前轮自有灾备网络，卷/配置均保留。首次诊断以专用非空项目查询空目标正确抛“owned project has no containers”，改用只读精确label列表验证0，没有创建/删除资源绕过。

**当前授权停点**：默认网络池耗尽，继续需选择经现有网络/主机路由冲突检查的显式本地验证子网，或明确授权释放选定空失败网络并保留卷/证据。按用户“需要额外授权停下来”规则，首次遇到该边界即停止新环境创建；不自行选子网、删网络/容器/卷或改Docker全局配置。第九前置源可在确认后经严格空状态/健康/身份复核继续，不再盲目新建另一组。源码SHA、九次实际尝试、历史失败和当前环境边界已落盘。HEAD仍完整S5 `701b19b9de2f285a0f81d0720f77795bb6c5af4f`、暂存0、S6未通过/未阶段提交、候选null；S7/S8/M3未进入。此为本接续首次网络授权阻点，不把它写为三轮反复或已完成M2。

2026-09-29 授权停点只读接续复核（同一阻点第二个连续目标轮）：接续消息未包含显式子网配置或网络释放批准，不能当作额外授权。依权威资料读取顺序复核任务书、阶段门禁、架构基线和已接受 ADR；未发现可以绕开当前停点的既有授权。源 `gridcrew-m2-s6-dr-64bb0fde79d4-source` 四个支持服务仍 running/healthy、各 RestartCount0，业务库仍全空；精确目标 label 查询容器0，Docker网络仍32个/自有灾备22个。只读复核 exit0，未运行新业务尝试、未创建/配置/删除网络、未停止/重启服务，原失败环境和私有证据保留。

本轮仅更新本实施计划、项目状态和业务接续脱敏引用；不改实现、不把历史451 Python/15前端工程检查重新标为本轮业务通过。既有11项当前源码SHA已精确复核，HEAD仍完整S5 `701b19b9de2f285a0f81d0720f77795bb6c5af4f`、暂存0、S6未通过/未阶段提交、候选null，S7/S8/M3未进入。网络授权边界第一次发生于前一实施轮，本轮为第二次复核，未达到三轮重复阻点门槛，目标保持 active；后续如仍无明确批准且同一阻点继续出现，应按真实轮次记录，不能把同轮多次查询计为多个目标轮。下一步仍须用户明确授权仅本次专属恢复目标采用经冲突检查的显式本地子网；确认后先严格复核既有空源/目标、健康与身份，再继续真实业务恢复，不盲目创建第十组环境。

2026-09-29 第三个连续目标轮授权阻点复核：前一目标轮只有状态/权限复核和记录更新，没有实现或业务门禁进展，也没有确认仍在运行的验收进程，因此分类为 no progress，不作为 verified wait。用户关于测试容器能否清理、是否临时的提问未明确批准删除资源或配置子网；不据此扩大授权。当前只读 Docker/数据库复核 exit0：第九源四服务仍 running/healthy、各 RestartCount0，业务库全空；指定目标容器0，网络仍32/自有灾备22。没有重新创建目标试错、清理任何容器/卷/网络、停止/重启服务或改变实现。

同一网络授权条件已连续三个目标轮存在，且没有可继续真实业务恢复的已获授权动作；按目标阻塞审计门槛调用状态更新，实际返回 `blocked`。这是 S6 等待网络授权的停点，不是 M2 完成、S7 候选冻结或 S8 独立结论。仅更新本计划、PROJECT_STATUS 和业务接续引用，保留前两轮历史及全部失败资源/介质。HEAD仍完整S5 `701b19b9de2f285a0f81d0720f77795bb6c5af4f`、暂存0、S6未通过/未提交、候选null。下一步须明确批准仅为 `gridcrew-m2-s6-dr-64bb0fde79d4-restore` 配置经现有网络/主机路由冲突检查的本地子网；取得批准后才能继续原空源/目标的身份和健康前置核验及四状态业务恢复，S7/S8/M3边界不变。

本次记录检查：三个指定文件显式格式检查、JSON状态断言、11项当前实现SHA精确比对、严格资料/源manifest/文档语义/链接/原型/归档基线、安全503源和diff检查均exit0。这里只证明记录与未变源码一致，没有复跑Python/前端或完整业务恢复，不复用历史工程通过当S6门禁。检查后仅补写本结果和脱敏引用中的验证范围，再检查最终记录格式/JSON/diff；阶段和资源状态不变。

2026-09-29 网络授权已解除：用户明确批准“允许仅为当前专属恢复目标配置一个经冲突检查的本地子网，如果地址用尽，可以清理掉不需要的测试容器”。目标控制状态已因用户接续恢复 active；以前三轮 blocked 记录保留为历史，不再继续询问同一批准。先只读核验32个Docker网络与当前主机IPv4路由，选择未重叠的 `10.250.0.0/24`，仅配置 `gridcrew-m2-s6-dr-64bb0fde79d4-restore`；不改源网络或Docker全局设置。此时尚未执行清理，许可仅在必要时核实本轮不再需要的测试容器。

新增单独 opt-in IPAM override；共享Compose入口仅在目标私有配置存在显式子网时加载，逐次检查RFC1918小网段、专属恢复目标名称、已有网络的所有权/IPAM一致、其它Docker网段与主机路由冲突。普通Compose和源仍不加载该文件。目标私有0600环境仅追加非敏感子网字段。业务入口增加 `--prepared-workspace`：仅接受0700专属目录/0600配置、配对源目标和相同issuer、七个精确源服务及退出0初始化、四服务健康/零重启/真实回环端口、源业务schema全空、目标容器0、无旧业务journal/cut；不重跑已有源初始化，不复用非空或失败业务切点。

首次新增代码检查真实失败于Ruff导入/长行，修正后mypy拒绝测试中的未显式导出模块成员与嵌套类型推断，改为字符串patch目标和明确类型，未关闭检查。当前Ruff通过、mypy289源通过，网络/复用拒绝边界与既有备份/Matching/完整原生事件组合53项通过（0.38秒）。原业务夹具未改弱。使用已批准同摘要镜像别名，从第九原私有目录接续真实门禁；当前进程已启动且结果未确认，不将软件53项或网络配置本身当业务恢复通过。下一步读取该原进程结果，核验原任务/字节/事实/权限/History和测量RTO；S6未通过/未提交，S7/S8/M3停点不变。

上述第九前置环境接续最终真实门禁 `1 passed/0 failed/0 skipped/exit0`（108.29秒）；不是新增第十组环境。备份 `033ea902-dcac-441b-b107-205eaf557e81`，实际目标网段 `10.250.0.0/24`，原源和目标完全隔离。切点3.874417秒、持久恢复/校验14.52948秒、包含切点/导入/原业务续跑/权限/成果/Replay及最终校验的保守业务恢复总窗53.361192秒；不声称生产RTO/SLA或单独纯恢复耗时。源四类Task加一次原正式Schedule occurrence共5个原业务Task；目标4 Completed/1 Cancelled，5个原Task/父Run及run_generation1保留，原8个Run全事件protobuf精确相等，批准新第二轮child后共9个native Run严格Replay且全部关闭。

恢复后人类重新OIDC登录原owner/approver，原owner真实补参，另一人批准原两轮审批；owner审批/恢复403、非法mark_completed422且7类副作用事实不变。原待补偿交付受控resume后Cancelled、交付追加abandoned事实，原字节/ArtifactVersion/Evidence不删；重复恢复命令无新递送/事实。原12类不可变全行SHA集合保留，原3份成果hash不变，最终5交付/5 Evidence、3审批决定、1输入revision、Audit追加。原正式Schedule继续paused、1 action/1 occurrence；5 Task与成果丢失/重复均0。目标Temporal/Keycloak均零重启/同一StartedAt；源四库/S3仍与原切点一致且两个执行/身份服务停止，无双源Worker/计划。脱敏标识、精确原生hash、结果和时长已保存[业务接续引用](evidence/m2_s6_business_restore_references.json)，原完整介质/输入/凭据仍在0700/0600私有目录。

四状态恢复子门禁已通过，但S6尚未整体通过或提交；接下来当前完整工程检查、全部S6子门禁证据/当前源码合取审计和资源复核。S7全新克隆/verify-m2与恢复后浏览器仍未实施，不能把此次host SDK/ASGI证据称浏览器或容器Worker最终验收；不进入S8/M3。

最新当前源码完整工程检查已通过、exit0：469 Python/117常规integration与e2e明确排除（10.61秒）、15前端、Ruff378文件/mypy289源、安全506源、382 Node/69 Python许可证、契约可重生、严格权威资料/源hash/文档语义/原型/归档检查全通过。Starlette/Vite既有提示保留，无远程CI通过声明；普通工程测试不代替真实S6组合。

按用户本次“地址用尽可以清理不需要的测试容器”授权，精确核实第二/第四/第五/第八四个空失败前置项目的26个容器全部停止、4个专属网络无附着容器，先归档26份完整带时间日志、容器/网络元数据与全局卷/其他135容器状态，0700目录/0600文件。随后仅移除这26个精确容器和4个空网络，不用强制删除、删卷或全局prune。清理后全部既有卷名称集合及其余135容器身份/running/paused/StartedAt/RestartCount完全不变，当前成功恢复源/目标保留，Docker网络29个、释放4个默认池范围。私有归档 `gridcrew-m2-s6-dr-cleanup-0bhm2khy`、receipt SHA256 `2b6c00b3da90fa3191a0af65c59cb8d9e69f82715dd1373de3d5a467bdba8931`，脱敏范围和恢复边界已入业务引用。容器/网络原身份已退休，不再声称这26个容器仍保留；卷、私有配置、锁定镜像、元数据/日志可用于重建。此前全部保留的记录仅代表清理前历史。

S6合取审计发现历史引用有5个源SHA已被后续同阶段修订改变：补偿观测的辅助启动前缀1项、持久层共享入口/灾备内存边界2项、生命周期引用的基础Compose维护模式/架构断言2项。保留历史SHA及其通过范围，不把它们偷偷改写为当前源码证明；当前业务引用15项与dispatcher drain引用7项精确匹配。正在保留专属 `gridcrew-m1-m2s3` 与测试库运行当前源码12文件真实组合（Continue-As-New、跨build、迁移、五类trace/隐私、readiness、dispatcher观测、六类补偿、隔离观测及publisher/SDK fatal/dispatcher生命周期），启用0skip/意外结果失败和首失败即停。未重建用户服务或消费其他环境默认任务。原运行进程尚未完成，S6仍未整体通过/未提交、候选null，S7/S8/M3未开始；下一步读取同一进程最终结果、归档当前SHA/真实执行引用、资源复核，再决定S6阶段提交。

### S6 最终合取与阶段交接

2026-09-29 当前源码12文件真实组合最终 `41 passed/0 failed/0 skipped/0 unexpected/0 deselected/exit0`（432.34秒），含三条自然阈值Continue-As-New（其中一条物理新Run尚未被Worker观察）、S5精确Git对象旧Worker到S6原补参/审批任务同Run续跑、四个迁移/证据保护、八类SDK故障/隐私、五条实际追踪含浏览器/续Run/暂停计划、readiness、只读dispatcher指标/告警、六条真实取消/受控补偿、五次真实身份冲突隔离，以及publisher SIGTERM drain/SIGKILL后原事件去重、运行中SDK fatal和在途dispatcher完成当前启动后退出。两条上游websocket提示保留，没有关闭确定性或放宽期限/权限。

真实八份历史当前离线Replay与安全/完整性边界 `18 passed/0 skipped/exit0`（2.23秒），保留三条首次进程导入pydantic沙箱提示。初次直接pytest console入口不能导入根scripts插件、测试未执行；改用既有 `uv run --frozen python -m pytest -p scripts.pytest_no_skip` 正常复验。最后只读资源核对首次使用不存在执行表、随后错取Run上的workflow_id，均失败且无写入；按实际chain/run模型更正后得到本组合最新5个原Task的9Run，三条CAN共有7Run（4 continued_as_new/3 completed），两条跨build另2个completed，共9Run全部关闭。4个本组合迁移临时库清理后剩0；Docker项目列表的错误模板也改用正式Label accessor复验，不能以错误命令退出码冒充资源审计成功。

最终资源：原回归四服务和Collector/Jaeger均running/healthy、未paused；成功恢复目标四服务健康、Temporal/Keycloak重启0，原封存源PG/S3健康、源Temporal/Keycloak保持协调切点停止。原回归Temporal/Keycloak历史重启计数1/2如实保留，不称它们零重启。用户 `gridcrew-m1-round3a` PostgreSQL原容器 `22274f5441c1` 仍running，清理前后其他135容器状态和全部卷不变；本轮pytest/验证入口/辅助Worker进程0、网络29个。敏感介质、原业务Task/失败历史与未清理环境保留，无生产切换。

S6 M2-05/12/15/16/17 合取已通过，工程469 Python/15前端、真实组合41、四状态恢复1、离线历史18及当前128项source SHA精确核对、严格权威/资料/hash/原型/归档检查已过。全部实际命令、五条原Task/Run链、113项阶段源码SHA、历史5处SHA差异、失败和资源审计见[最终S6门禁引用](evidence/m2_s6_final_gate_references.json)。没有新增依赖或改锁定核心版本/架构基线。阶段修改涉及API维护/readiness、Application执行观察、Contract与TS、Persistence执行链/build事实和三条前向0014—0016迁移、Workflow续Run/历史/健康、可观测隐私/进程/追踪/指标、三Worker/dispatcher/publisher、协调备份/恢复与scope护栏、实际测试/八份归档以及文档/索引；确切源码清单在该引用。

阶段输入完整S5 `701b19b9de2f285a0f81d0720f77795bb6c5af4f`。S6阻断项：无；先完成最终状态/格式/manifest一致性检查并单独提交本阶段，提交形成前不实施S7。下一阶段需记录S6精确提交，再实现verify-m2并在全新克隆/独立空卷执行M0/M1/M2、恢复后真实浏览器、全量安全与20项证据索引。当前S7尚未开始，候选null；本S6自测不是独立验收、不称M2正式收口，S8/M3不执行。

## 14. S7 执行记录（当前实施阶段）

2026-09-29：S6阶段提交实际形成 `614c130c3caf36dac795fa01da6d8f79d596f6fc`（162文件，含八份完整合成真实History），提交后Git工作区干净。此为S7输入，不是冻结候选。S6文档和引用中的“待提交”是提交前不可自嵌hash的快照，本节记录真实输出；S7未通过门禁，候选null，S8/M3不实施。

S7先读取统一入口/M1完整验收及S6恢复接口。现有S6迁移/故障/观测fixture精确限定旧隔离项目 `gridcrew-m1-m2s3`，不能直接用于全新克隆/空卷。决定新增独立M2验收项目识别，只接受新的 `gridcrew-m2-verify-*` UUID项目并核对真实容器标签/服务/健康/回环端口；默认旧项目防线保持，M1脚本的专属项目限制不删除、不放宽。没有改变执行内核、产品权限、核心依赖或新增专业能力。

接下来补齐verify-m2的fail-closed前置、全必需用例收集/0skip与机器/可读结果，建立全新克隆和独立空卷，在真实OIDC、多用户、三类Workflow/成果/权限、故障/兼容/观测、协调恢复及恢复后浏览器下完整复验。失败立即停止并保留原事实/介质；当前不预报测试数量或成功，不复用S6通过当S7结果。远程CI实际条件另记；最终候选只在全部S7门禁和清理/资料/源码一致性通过后冻结，然后停止实施交独立S8。

S7隔离fixture首增量：新增 `scripts/m2_verification_scope.py`，五个实际迁移/故障/trace/指标fixture依然检查精确容器名、project/service标签、healthy、未paused与实际回环端口，仅将项目选择从原常量变为默认原项目或显式12位hex UUID验收项目。12项白名单/反例与Ruff通过，mypy291源通过；没有调用Docker或改变保留环境。

最终结果门禁首增量：新增必需集成文件清单/分组、逐实际collection与setup/call/teardown报告的JSON插件和父进程严格合取读取器。只排除固定旧S6失败切点的专用历史诊断 `test_m2_retained_persistence_cut.py`（它只认旧静态Source/Backup/Run，不是全新验收fixture），三种真实恢复文件单独分组且必须执行；其它全部现有/新增集成文件恰分组一次，缺必需文件拒绝。skip/xfail/xpass/失败/未执行/不完整回执都失败，报告只白名单保留nodeid/outcome/count，不复制日志、消息或payload。

首轮拟用JUnit读取被Ruff S314真实拒绝；没有关闭XML安全检查或加新依赖，改为自产生的有界UTF8/JSON结果与完整收集/执行核对。当前范围与JSON反例25项通过（0.03秒）、mypy294源通过。插件真实嵌套软件探针首次被S603拒绝，限定固定解释器/插件和pytest自有临时路径、无shell后作精确调用注记（不改变全局扫描）；随后 `1 failed/29 passed`（0.67秒）：软件用例错误期待pytest对仓库外probe给绝对nodeid，实际按rootdir归一化。按实际collected路径核验本probe，保持正式门禁required-file精确比较不放宽；最新插件组合/全仓结果仍须复验。这里均是结果护栏的软件证明，不是正式业务成功、全新克隆或S7通过。

2026-09-30 接续核对：HEAD仍为 S6 `614c130`，S7 工作区未提交。前述插件探针已按实际收集路径修正；四个 S7 软件文件合计 `40 passed/0 failed`（2.32秒），包含真实子进程结果、skip/xfail/xpass 拒绝、缺文件/不完整报告拒绝、私有输出和超时记录。沙箱内第一次 `6 failed/33 passed` 的六项均由既有临时端口分配调用被 `Operation not permitted` 拒绝；按本机回环执行权限重跑为 `39 passed`，加入超时反例后 `40 passed`。此处仅证明验收入口的软件护栏，未复用为业务门禁。`pnpm --dir apps/web typecheck` exit0；Ruff源检查通过，格式检查指出一处单行格式，已按其要求修正，最终格式复验待做。

只读 Docker 盘点证实保留的 `gridcrew-m1-m2s3` 身份服务占用回环8081。S7新项目仍独立生成专属身份端口，现已移除 S7 入口中误写的固定8081，OIDC issuer/登录浏览器断言随专属端口解析；API/Web 维持现有测试约定的8000/5173，预检要求它们确实空闲。专属 `gridcrew-m2-verify-6be401d6ae62` 只读资源/端口 preflight exit0，未创建任何容器/卷/网络，临时配置已清理；旧栈与成功恢复栈未改。S7 `SourceStack.run` 执行的子命令现设默认1小时上限，Compose 操作设15分钟上限，并在失败/超时后保留私有日志或资源；完整统一入口仍待接入。设计决定只作用于 S7 验收隔离与失败证据，不改变服务权限、执行架构或核心依赖。

同日发现 S7 最小浏览器闭环的真实产品缺口：原网页仅有补参、审批、计划和通用成果管理，缺少从真实员工运行快照与已上传文件版本发起任务、查看递送/执行链、取消、核对任务交付物与 Evidence 的界面。现新增 `TaskExecution`，沿用生成的契约和服务端 API，任务创建带 CSRF/稳定幂等键、取消带命令 ID/投影版本；下载实际字节并比对两份服务端摘要与本地 SHA-256，Evidence 按引用和校验状态比对。已接入现有平台页面并补充真实请求形状的前端单测。`pnpm --dir apps/web typecheck`、`lint`、`test` 均 exit0（13 passed），`build` exit0（Vite 单包体积提示为非阻断，仍须记录）；Ruff/mypy S7 验证器源文件通过，回环授权环境下其40项单测通过。首次前端 lint 因测试中的不安全 matcher 失败，改为明确取 Header 后通过；普通沙箱内回环端口权限拒绝造成7项单测失败，获准本地回环重跑 `40 passed`。这些仅是代码/单测证据，不是浏览器、真实执行或 S7 总门禁。尚须在真实 OIDC、Temporal、PostgreSQL、S3 的独立空卷环境下验证新界面的刷新、重登、权限与交付字节。

同日隔离端口补正：保留的 S6 Jaeger/Collector 使用默认4317/4318/8889/13133/16686；不停止或重建它们。仅专属灾备/验收 overlay 增加可选端口映射，默认值完全沿用原端口，S7新源为五个观测端口另生成动态值并在预检时合取冲突检查，测试端点指向新源。软件组合重跑仍为40 passed，Ruff/格式/mypy与`git diff --check`通过。全仓工程首试因终端默认 Node 24.19.0/pnpm 11.19.0 与项目锁定24.18.0/11.17.0不一致而按约束拒绝；切换仓库自带的确切版本后 `pnpm check` exit0，OpenAPI/TS生成无漂移、Prettier、lint、类型、前端16项测试与构建全部通过，Vite仍提示948.25 kB单包体积。Python全量软件/真实集成和严格基线尚未因此被视为通过。

后续软件回归：以0 skip插件执行 `pytest -q -m 'not integration and not e2e'` 得到509 passed、117 deselected、0 skip/failed（11.83秒；Starlette上游弃用警告1项）；Ruff 386文件格式/规则、mypy 297源、安全516源和锁定许可证382 Node/69 Python包通过。只读新项目预检 `gridcrew-m2-verify-c73c493680c0` 与 Compose 配置解析 `gridcrew-m2-verify-49fbc235c67e` 均exit0，临时配置随后精确移除，没有创建容器/卷。严格资料基线首次因本轮仅更新执行状态的两份M2权威文档摘要未同步而失败；更新 `SOURCE_MANIFEST` 两项确切字节数/SHA-256及阶段状态后复跑exit0，权威范围/20项标准未变。上述509项不包含被排除的117项真实集成/E2E；S7最终全量门禁仍未运行。

S7真实网页子门禁：新增两条真实OIDC浏览器脚本和 `test_m2_s7_task_browser.py`，在专属项目中由真实 PostgreSQL/SeaweedFS/Keycloak/Temporal、SDK Worker、API 与 Vite 验证浏览器创建→原Task唯一递送→原生History关闭/严格Replay→输出字节与Evidence→刷新后查询。初次新项目 `gridcrew-m2-verify-0d9cdb8fd9a0` 连容器都未创建：锁定Docker Hub镜像拉取TLS握手超时；只读发现本机已有已批准同摘要的PostgreSQL/Temporal镜像别名，未换版本。新项目 `gridcrew-m2-verify-38b58c06e2ad` 的四基础服务健康、初始化0退出，首次真实浏览器测试在员工快照下拉框超时（1 failed，139.14秒）：API真实返回200但空列表，因原 S2 夹具只赋空间范围 member，快照读取需要同组织范围。只在该验收夹具增加同一主体的组织范围 member 授权并先以服务端用例验证可见，产品权限未放宽；同时浏览器直接运行锁定依赖中的Playwright/Vite，避免pnpm包装输出污染机器JSON以及无关在线自检。

复用同一健康零重启专属项目、没有生成第三套容器，修正后当前源码 `s7-real-browser-retry` 为 `1 passed/0 failed/0 skipped/0 unexpected`（25.57秒），嵌套两条真实Playwright各 `1 expected/0 skipped/0 unexpected/0 flaky`。浏览器真实提交202请求含CSRF、幂等键、员工快照和文件SHA；刷新后看到原pending Task；SDK三队列运行后原Run的Temporal Completed History、严格Replay、SQL执行链/交付物、对象存储输出字节/hash一致；重新登录浏览器下载字节并核对Evidence，刷新仍读到completed。两条上游websockets弃用告警保留。成功项目经精确 `down --volumes --remove-orphans` 清理，按项目标签复核容器/卷/网络均0。首次失败、当前源码SHA、真实机器结果与资源清理界限保存在 [S7网页子门禁引用](evidence/m2_s7_browser_probe_references.json)。这是当前工作区子门禁，不是全新克隆或S7最终合取，候选仍null。

2026-09-30 验收源编排增量：新增 `scripts/m2_verification_core.py`，按完整必需清单先检查 M0/M1、M2执行及M2真实浏览器集成三组和平台浏览器脚本，再只对新专属源启动基础设施、执行迁移、应用服务、用本源服务Token/数据库导入受控本地身份，顺序运行平台集成、真实Temporal烟雾与Worker恢复、平台浏览器；随后停止仅本源应用/Worker容器，使Host SDK业务集成与浏览器夹具不会和容器poller并发消费。它只返回源子门禁结果，**不返回M2总验收成功**，恢复/新克隆/最终清理和统一入口仍须接续。独立单测覆盖三组顺序、缺组在建资源前拒绝、外来项目身份拒绝：5 passed；Ruff与mypy两源通过。验证器既有组合初跑因沙箱禁止回环绑定为46 passed/10 failed；按已限本地回环权限复跑暴露一个夹具目录名不合生产严格项目规则（55 passed/1 failed），只改测试目录命名后原样复跑56 passed/0 failed。没有放宽项目/权限护栏，也没有新建容器/卷。当前尚未实际执行本源完整编排；须在专属环境中验证其服务启停、全部集成、浏览器和真实副作用，再纳入最终入口。

2026-09-30 源编排实跑补记（替代上段“尚未实际执行”的时点状态）：使用同一个专属 `gridcrew-m2-verify-407d65e3bbc1`，7个基础/观测服务健康、7个应用服务已停止、4个初始化服务exit0，共18容器、2卷、1网络；没有因每次复验另建项目。平台集成最终26项、真实平台浏览器3项通过，烟雾与Worker恢复均exit0；M2逐文件独立进程00—16共53项通过。Trace文件首轮1项通过后1项实际失败并停止，其余3项未执行，不能把插件对未执行项的失败计数说成4个已执行失败。修复独立浏览器JSON输出后 `trace-file-retry` 5项通过，0skip/0unexpected；余下Worker故障/健康/跨build和三文件真实浏览器仍在接续，不称源合取或S7通过。

本轮实际失败/决策：锁定Temporal UI镜像拉取TLS失败后只采用已批准同摘要本地别名；旧M1服务权限夹具缺真实active ServiceIdentity，仅补测试事实、不放宽产品再鉴权；默认Chromium缺失改为真实Chrome；共享迁移库已有受保护build事实，改用严格归属的新临时库作原升降级往返、成功才删除；新空源无旧日期Task，采用原S5精确Git来源的真实归档Replay并保留原旧源诊断分支；组合进程中补偿观测失配、原断言单文件6项通过，全部execution文件统一独立进程隔离OTel实例而不删用例；审批/计划嵌套浏览器改用锁定可执行文件和独立JSON报告，显式禁止only、重试、flaky，沿用严格结果读取器。最新Ruff/格式、mypy302源及结果/编排软件30项通过。进程盘点首次被沙箱拒绝，获准只读后确认无此前测试遗留，再启动上述唯一接续进程。私有报告SHA、逐文件结果和初次失败见[S7源子门禁引用](evidence/m2_s7_source_probe_references.json)。此次开发探针未取得资源创建前完整全局快照，不能声明已通过最终既有资源不变门禁；Vite容器停止exit137且非OOM，不声称网页优雅退出，API/三Worker/dispatcher/publisher仍须exit0。

剩余阻断：统一 `verify-m2` 尚未接入新克隆/锁定安装、独立源栈、M0/M1/M2全量集成/浏览器、两类恢复及恢复后浏览器；当前软件及源子门禁不能支持 M2-01—19 最终合取。需完成入口、实际全量执行、0skip/0unexpected与原有资源清理核对、20项证据索引和最终报告，再单独提交 S7 冻结候选。此时不提交阶段通过、不执行 S8/M3。

同日旧版本证明纠正（取代上段旧legacy归档方案）：原S5/S6 success样本内patch ID在原生base64 Payload，外层字符串“不包含”不是前S5证明，且该样本不能代替普通成功/审批成功/取消三路径。首次旧源SQL误取默认库；核对正确原回归库有三路径事实，但Describe为NOT_FOUND，原私有env文件缺失。只读诊断未改旧环境，SQL行不冒充可读取的History。保留原八份S5/S6样本，新增解码原生patch检查及S4精确Git `109483418c92474df6153ac6e4c3c0f4134aaed6` 源复现，验证实际导入路径/源码SHA/native build。三个真实Task/四份完整父子History均经当前严格Replay后归档；这是旧源码在新服务上的复现，不是原旧Task续跑或恢复，S4原生Cancel不冒充S5业务取消Update。

真实失败与修复：第一次31.79秒超时，native WorkflowTaskFailed明确为S4严格DTO拒绝新增但为空的projection_sequence；仅在现有内部typed Contract设置None不序列化，显式正序列仍保留，不改原History、公共权限/架构/版本。第二次2.38秒失败为探针取消版本号0无效且S4并无新业务取消命令，改为原生取消。随后三路径1 passed（3.16秒），四份归档23/38/24/11事件。当前交付回归初次3 passed后1实际失败/4未执行：legacy共库的failed Run触发正确Namespace拒绝。没有放宽guard、改状态或删除失败；改为专属UUID数据库/Namespace隔离，以每文件新库执行旧历史1、交付8、真实补偿6、旧Worker原等待Run接续2、Continue-As-New3，共20 passed/0 skipped/0 unexpected/exit0。源SHA、报告/完整私有log SHA、失败和范围见[S7兼容引用](evidence/m2_s7_legacy_probe_references.json)。仅复用同一18容器/2卷/1网络，无新容器；新库及原失败Task/History保留。

源尾部/浏览器回执补记：Worker故障/健康/升级共12项、三文件真实浏览器集成共18项已全部exit0/零例外，不把旧源码时点结果合并冒称当前最终门禁。49项契约/两组历史/续Run策略通过，随后完整非集成软件549 passed/118 deselected/0 skip（13.30秒）；394文件Ruff/格式、mypy305源通过。新增资源单测首次mypy未显式导出subprocess错误，按既有精确模块路径patch后通过。完整资源盘点新增容器身份/状态、卷、网络检查，成功清理后必须精确等于前快照；缺快照、丢失、变更、新资源泄漏均拒绝。它仍是工具与软件反例，不是最终全局资源实跑证据。

锁定工具预检首试误把uv官方构建元数据当版本变化，软件测试尚未启动；实际0.12.16，只接受相同确切版本的可选括号元数据，0.12.17反例仍拒绝，软件3项通过。格式器经pnpm包装首试触发默认依赖自检安装/在线元数据，非交互模式拒绝且未删除modules；直接锁定Prettier确认manifest无需修改。验收环境设CI/依赖自检error：依赖不符失败，不自动重装；新克隆仍须显式frozen安装，锁文件/版本未改。锁定工具下`pnpm check`当前exit0：OpenAPI/TS可重生、格式/规则/类型、16项TS/前端及构建全过，948.25 kB单包体积提示保留为非阻断。

本增量最终完整工程门禁通过：锁定工具下 `PYTEST_ADDOPTS='-p scripts.pytest_no_skip' python scripts/gridcrew.py check` exit0，551 Python/118明确排除/0 skip（13.30秒）、16 TS/前端、395文件Ruff/格式、mypy306源、安全535源、380 Node/69 Python许可证、OpenAPI/TS可重生、严格权威资料/源hash/语义/原型/归档均通过，Starlette与948.25 kB Vite提示保留。完整工程首轮在pytest console导入scripts插件前失败（软件尚未开始）；将现有test/check入口改为 `uv run python -m pytest`，两个软件回归及原插件边界保持。额外默认沙箱资源子集14 passed/3 failed/12 deselected的3项为loopback bind拒绝，不隐去；获本机回环权限的上述当前完整551项全部通过。真实完整资源盘点连续两次只读一致（52容器/61卷/13网络），只证明模板可用及此次诊断期间无变化，绝不当作创建前/最终清理后的证据。新兼容引用的6项源SHA、4份实际归档及5个实际报告/私有日志SHA再核对全部吻合，20项真实回执零例外。

当前S7剩余不变：统一verify-m2、新克隆锁定安装、三类恢复与恢复后真实浏览器、全局创建前/清理后资源核对、20项映射及最终报告未完成。不提交阶段通过、不冻结候选、不执行S8/M3；下一步补齐统一入口和恢复编排，在最终精确源码上全量执行，不以零散子门禁代替收口。

同日统一入口实施增量：已接入 `scripts/gridcrew.py verify-m2` 和真实编排模块，要求完整源测试、M1平台恢复、Temporal持久层恢复、四状态原Task恢复、两类恢复后浏览器与全局创建前/清理后核对。新恢复后浏览器读取5原Task/Run，下载4已交付成果并核对SHA、确认原补偿成果abandoned/不可下载和Evidence保留；该检查在HTTP/SDK续跑完成后读取，不称“浏览器完成原等待任务恢复”。M1原project guard及S6灾备guard保持，另用S7严格标签/容器身份适配器检查新专属项目。成功才精确清理本次项目；任何阶段失败保留原介质，不隐藏重试。新增parent分配空0700目录/专属machine report的恢复CLI参数，旧独立CLI仍自动生成结果路径。

解决“阶段门禁通过后才提交”与“新克隆必须测试已提交字节”的验证顺序：仅在新建私有Git仓库记录非忽略工作树的实际文件/删除和SHA，再独立克隆该确切私有验证提交及frozen安装。主HEAD/索引保持S6、私有提交不作为S7阶段提交或冻结候选；禁止symlink、非普通文件和凭据文件，排除忽略的.env/缓存/runtime，拒绝复制期间源变化，并隔离继承的Python/uv环境及隐藏pytest筛选。真实小仓库测试核验修改/新增/删除、忽略配置、主HEAD/index不变。新增软件回归首次Ruff长行/未用导入及测试可变class字段被拒绝，修正；mypy9源通过，第一组合30项、追加恢复顺序/失败不出成功/标签反例后38项通过。曾误指不存在的Prettier版本路径而失败，随后从锁文件确认3.6.2格式化成功；前端lint/typecheck通过。上述均是实现和软件护栏证据，完整统一流程尚未实跑通过，S7候选仍null，S8/M3不执行。下一步以当前精确源码运行统一入口，真实失败继续定位，最终全门禁及报告/20项映射通过后才单独提交S7。

统一入口第一次真实实跑：私有验证提交 `3c4b33fe7e713afd17e98d754591062377a73d6f`，复制540个实际版本化/非忽略文件，主HEAD仍S6；新克隆0.449秒、frozen pnpm安装2.118秒、uv同步8.361秒均exit0。完整工程前端16项/构建/契约/格式通过，mypy310源在既有dispatcher lifecycle的泛型句柄推断报2项错误，29.141秒按门禁停止，Python软件/业务及恢复尚未开始、容器资源创建0。保留失败原私有结果，不把当前开发venv或前轮通过当新克隆成功；追加明确WorkflowHandle类型后完整mypy310源exit0，真实Workflow/Run及所有断言不改。只读完整资源快照复核52容器/61卷/13网络精确等于本次创建前；仅证明此次前置失败未改环境，不是最终成功清理。新浏览器实际收集9文件9case通过，仅collection不称浏览器执行。首次回执、失败/修复和后续剩余见[统一入口引用](evidence/m2_s7_unified_probe_references.json)。下一步运行纠正后的精确新快照完整统一流程，S7仍未通过/未提交、候选null，S8/M3不执行。

统一入口第二次真实实跑：纠正后私有验证提交 `856af27338d3193ccb55262aa2a99db5588d8372`，541源文件；重新独立克隆及frozen pnpm/uv安装均通过。新克隆完整工程check exit0：584 Python（118明确留给真实环境集成/E2E）、16前端、Ruff399、mypy310、安全541、380 Node/69 Python许可证、契约/构建/严格资料通过，0skip/0unexpected，70.477秒。专属新源 `gridcrew-m2-verify-339c252606c4` 仅7容器/2卷/1网络：4支持服务healthy、3初始化exit0，迁移命令exit0；随后完整应用构建在Linux锁定依赖下载阶段达到900秒上限，实际TimeoutExpired停止，未开始业务集成、浏览器或恢复。只读BuildKit记录核对同一project/service标签和私有源提交，context/本地项目构建完成、第三方轮子仍在下载，原日志已归档私有SHA；不将15分钟等待称产品编码或业务测试。原进程40951和日志observer54322均终态，OS精确进程盘点无遗留；不因观察超时重启，未创建第三个源项目。

超时后严格复核同一7容器的归属/健康/回环端口/零重启通过，源私有配置与新克隆/日志保留用于接续；全局59容器/63卷/14网络，仅新增本次7/2/1，原52/61/13完整资源逐项未变。没有清理本次尚需复用的前置源、旧失败事实或用户资源。当前S7仍未通过/未提交，候选null。下一步先处理可重建构建的依赖下载/缓存边界，并把“构建当前镜像→用当前镜像迁移→启动”的顺序显式落实；在严格验证原前置为空业务事实后复用本次专属源和最初资源快照继续统一门禁，不盲目再生成重复栈。完整恢复/恢复后浏览器、精确最终清理、20项映射及最终报告仍未完成，S8/M3不执行。

超时后的当前代码补正：`source_core` 已改为先构建7个应用镜像、成功后才创建支持资源，再用当前API共用镜像迁移和启动；阻断“源码构建失败仍先生成一组容器”与“迁移先用本机旧tag”的风险。Dockerfile仅增加BuildKit的uv依赖缓存挂载，仍执行frozen/all-packages/no-dev及既有确切镜像/版本，不借用业务卷或旧源码镜像冒充重建。45项针对性软件回归/0skip通过，首次测试访问未显式导出的常量被mypy拒绝，改为从定义模块导入后全mypy310源exit0，Ruff/格式/diff检查通过。缓存变更尚未实际构建；上述第二次新克隆584项是此前源码时点证据，不覆盖后来这两项修正。下一步必须把仅限本次已确认归属、无业务事实的原前置源安全接续接入统一入口，并完成当前代码真实构建/全量测试/恢复；不以软件45项或缓存配置本身报成功。最新修改清单及SHA均追加至统一入口引用，S7/S8/M3停点不变。

同日受保护接续：新增 `m2_verification_resume.py` 和显式 `verify-m2 --resume-owned-attempt`，仍走完整独立快照/新克隆/frozen安装/工程门禁，不能复用旧通过或部分业务测试。只接受原统一入口特定的前置构建超时与原质量日志SHA，迁移/Compose/锁文件不变；精确7服务健康/回环绑定/零重启、全局原资源逐项不变与仅自有7/2/1增量。实际只读确认原源56个业务表为空、Temporal Workflow和Schedule均0；原创建前52/61/13基线继续有效，不以59/63/14重置。日志写入新的私有介质、source.env不重写；构建成功后用当前镜像迁移，只启动应用/观测服务，不再次运行Keycloak初始化。原命令失败、业务已开始、假/缺失回执、迁移/锁漂移、旧资源变化、额外资源及错归属均有软件拒绝反例。首次软件组合默认沙箱52通过/12失败均为回环绑定权限，授权后64项零skip通过，当前核心补正38项通过，完整mypy312源/Ruff通过。原只读私有回执 `gridcrew-m2-continuation-check-3_ge3wan/checks.json` 保留；仍无真实当前全流程通过结论，不提交/冻结S7，不执行S8/M3。下一步立即使用本次原失败回执运行完整统一入口，不创建第二个前置源。

统一入口第三次实跑真实停点：私有快照 `b71765d3b1d07e6da829b01cbf592390561e01eb`、新克隆 `gridcrew-m2-fresh-84clwi_a`、回执 `gridcrew-m2-acceptance-1a9ie2l0`，原前置保护全部通过；工程Python601通过/1失败/118明确集成排除，质量命令264.869秒exit1，未开始应用构建/业务/浏览器/恢复、新Docker资源0。第一审批时间跳跃用例在官方 `temporal.download` 依赖下载失败，实际进程连接SYN_SENT/缓存为空；后续用例成功下载并继续，但首个失败未重跑/隐藏。原进程24334终态exit1；只读官方端点恢复为HTTP200（10.266585秒），原7服务仍健康。补正为测试前独立的官方SDK依赖准备（新克隆缓存、120秒期限、实际启动/RPC/关闭、SHA记录、无自动重试），不借开发机数据或测试服务器、不更换依赖、不skip。真实全流程仍未通过，S7未提交/候选null，S8/M3停点不变。

2026-10-01 S7 接续：第四次统一新克隆 `1ee4f42b3a977d44f43e38e46acfa48af6b65321` 的原前置保护通过，但官方时间跳跃服务准备50.408秒RuntimeError/exit1，完整门禁尚未开始、新Docker资源0。保留原私有失败/日志SHA；随后在同一克隆显式诊断，官方SDK下载、真实启动/RPC/关闭成功，二进制SHA `3a9cd757fc118c0cf134c6fa16d5cf901a02985d02782a11029f7c2833e95cb6`、65436232字节，不覆盖失败或称统一成功。详见统一入口引用新增第四次记录。

同日 M2-18 浏览器覆盖补正：原S3浏览器只批准一轮、不证明浏览器补参和取消；现扩展真实双用户退回补充→新InputRevision→第二轮审批、原Task取消/刷新/重登录，父子原History/严格Replay及SQL回执与对象事实仍由后台核对。不新增容器，复用健康、应用已停止的 `gridcrew-m2-verify-407d65e3bbc1`，每个显式开发探针使用独立UUID测试库/Namespace，最终空源339c不装开发业务。初次两用例失败：locator同时匹配隐藏选项，以及产品页面仅展示validated持久化状态；修正定位并新增受原Task/read+execution:read授权的只读Query，精确namespace/current Run/代际和阶段白名单，3秒有界Query；不可用明确标注，已记录关闭Run不查，不回写投影或把issued sequence充当并发版本。HTTP路由未增加/改名，修正权限文档中的既有路径笔误，OpenAPI/TS按现有生成入口同步；无需改变架构、权限或Workflow History。

API单测50、Web单测16、mypy316源、Ruff405及契约可复现/前端lint/types通过；首次Ruff长行与新增运行时Protocol漏配CSRF stub、夹具异构Activity列表类型错误均修正后完整复核，不关闭检查。后续真实双用户补参/重审成功，但取消分别因专属API未取正确Temporal地址、原S3夹具缺 lifecycle Activity而失败；原生History只读诊断 NotFoundError，并非产品取消状态被改库。补齐真实存储/Client的正式 Activity 注册后，取消与刷新断言过，重登录因真实SSO返回无用户名框达到120秒上限；当前脚本补识别SSO及真实主体后复验中。全部原失败/私有SHA、当前产品源码SHA、隔离边界与剩余在[补参与取消引用](evidence/m2_s7_commands_probe_references.json)。当前不是最终新克隆或S7合取；S7未提交、候选null，S8/M3不执行，下一步先取得完整原Task双浏览器与后台一致结果，再进行当前精确新克隆全量门禁。

上述双用例最终补记：`gridcrew-m2-s7-commands-probe-bc5yaj18` 当前实际 **2 passed/0 failed/0 skipped/0 unexpected、15明确deselected（58.32秒；命令59.085秒exit0）**，两条嵌套浏览器真实补参/重审与取消/刷新/退出/新OIDC会话通过；后端原Task/父子原生完成或取消History/严格Replay、输入追加及审批轮次、单次取消命令和completed/cancel_requested回执、对象字节/Evidence均核验。新容器0，仍只是开发子集，不把其余15项或最终恢复视为通过。机器结果/完整私有日志SHA及当前源码SHA已追加至同一引用；严格资料基线与549源安全扫描通过。下一步执行当前精确快照的统一全新克隆、锁定安装、原空前置源安全接续和完整质量/业务/恢复/资源门禁；S7未提交、候选null，S8/M3不执行。

2026-10-01 S7 最终完整门禁与收口：第五次当前精确私有快照 `7c7b08c350bb4fe106ba93b62870aa864e2bf5fb`，主输入仍S6 `614c130`。最初原前置构建失败的专属源经过原失败/日志SHA、锁/Compose/迁移、7服务健康/零重启/归属/端口及全局原资源复核，56业务表空、Workflow/Schedule均0，沿用最初52/61/13基线。重新快照549文件、新克隆/frozen pnpm/uv安装exit0，官方SDK真实下载/启动/RPC/关闭前置5.950秒exit0；未借用开发机运行时、旧业务数据或旧通过结果。

统一入口本次全部exit0：完整工程56.746秒，624非集成Python与19 TS/前端、Ruff405/mypy316、契约/构建、549源安全、380 Node/69 Python许可证、架构与严格资料基线；真实源26平台、21执行文件70项、3浏览器宿主文件19项及平台浏览器3项；M1平台恢复及其浏览器、Temporal四库/ACL/技术Run恢复、原四状态业务恢复及其浏览器全部通过。真实验收集成合计118项，10个必需不同browser spec实际执行，0skip/0unexpected/0flaky、retries=0。软件排除119项，其中118项转入真实环境，另1项固定历史切点诊断不冒充新克隆验收；没有隐藏重试。完整命令/用例/日志SHA、私有路径与精确文件清单摘要存[最终S7引用](evidence/m2_s7_final_gate_references.json)，总内部门禁1290.203秒、外层执行1295.553秒。

本次业务恢复的原5Task/父Run、8原native History、原事实/字节/ACL保持；补参/审批/待补偿通过受控命令继续，9个Run严格Replay、原计划暂停/1发生不双跑，丢失和重复Task/交付均0。切点2.688610秒、持久恢复11.149800秒、业务阶段42.103477秒；恢复后浏览器只读取原任务和4成果字节/hash、原补偿abandoned与Evidence，不声称浏览器执行HTTP/SDK恢复。成功精确清理本次6归属项目，最终全局资源及额外只读复核均精确等于最初52容器/61卷/13网络，新项目资源剩余0，旧容器/用户卷未变；原日志/备份/临时克隆受控留存S8。

收口修改只新增[执行与验收报告](GridCrew_M2_执行与验收报告.md)/20项映射/最终机器引用，同步README、PROJECT_STATUS、文档/任务/架构/证据索引、R1摘要、当前任务书和阶段状态、运行/命令说明及SOURCE_MANIFEST；不改刚验证的产品/测试/依赖/部署。原失败完整保留，证据提取首次因Compose回执无timed_out字段KeyError停止，按真实字段修正后40份日志SHA逐项一致；没有改原回执或测试。冻结前检查本轮只读差异边界并复跑完整工程，随后**单独S7提交**，由 `refs/tags/codex/m2-s7-candidate-20261001` 唯一选择包含本报告的提交（私有验证提交不是候选）。S8记录确切候选SHA，不在本提交内自引用自身SHA。

最后文档工程复核 `check` exit0，41.731秒：624 Python/19 TS前端、Ruff406/mypy316、安全551源、380 Node/69 Python许可证和严格资料基线通过，0skip/0unexpected；原私有log SHA `424b6bd00a35913138482831c803eedc7c4df337f591a6579fbed518a00e346b`、检查/软件JSON摘要已加入最终引用。逐一重解析45登记验收文件、原机器结果/私有证据SHA和S0→S6精确父链通过，20项表行完整。原531文件SHA/执行位未变，仅20报告/证据/状态文件与实跑快照不同；临时表行提取正则因重复转义首试失败，改实际表行编号解析后通过，未改标准/测试/产品。之后只补本回执字段/文字并做资料/安全/一致性复核，不新增测试栈。

提交前接续复核：严格资料检查已实际退出0；重新解析45登记验收文件、原回执和阶段父链通过，Docker只读清单再次精确等于原52容器/61卷/13网络。日志核对首试误将独立克隆日志也定位到统一回执目录，按实际独立克隆目录复核后40份日志SHA全部吻合；最终机器引用现显式记录两处日志目录，避免S8误定位。完整工程回执/624项软件JSON的实际SHA再次吻合。仅补本段与日志位置字段，未修改产品、测试、依赖、部署或原实跑回执，也未启动新测试栈。

剩余交接不是实施阻断：S8/M2-20独立反例与候选新克隆/空卷复验尚未执行；远程CI未运行，因为没有Git remote。上游弃用提示、Vite单包体积及生产身份/灾备/客户能力边界在报告明确披露，不升级依赖或前移M3处理。本轮完成S7冻结后停止，后续若整改须另行授权成新候选再独立验收。

## 15. 停止条件

2026-10-01 后续 S8 接续：用户另行授权独立验收及全新上下文子代理；冻结候选 `f760b29495c85ced3139e5da41c81c38d8ba1738` 完整新克隆/空卷复验退出 0（624 Python、19 前端、118 真实集成及三类恢复）。独立组织/工作区逐入口权限补证未完成，计划创建范围仅有源码疑点、没有真实越界副作用证明。子代理两次受工具风控阻断，已停止相关探针和重试，原失败保留；本轮资源剩余 0、原 52/61/13 资源语义逐字段未变。只记录进度，不整改候选、不授予 S8/M2-20 通过，不进入 M3。当前事实、失败、证据、限制与后续需用户决定的事项见[独立验收过程报告](GridCrew_M2_独立验收报告.md)及[机器引用](evidence/m2_s8_progress_references.json)；第 1—14 节保留各实施时点记录，不覆盖本段。

- 需要完整 M3 发布/装配、Agent Runtime、模型/工具/客户系统能力或改变核心版本时停止。
- 需要生产凭据、客户网络、高风险真实副作用、破坏现有容器/卷或放宽服务端权限时停止。
- 任一阶段门禁失败先修复复验；证据缺失不得进入下一阶段。
- S7冻结后停止实施，后续已明确批准限定整改和S8；现M2正式收口，停止，不进入M3。


## 16. S8最终独立验收与正式收口

2026-10-09 正式收口：M2-01—20 已由原独立验收代理全部核验通过。受验产品候选 `fd7bd4e8bc42fb8b2f63b99bdbd3c43a10cf49c2`；docs-only 收口提交 `15c3df75a4223525bc4a0dacff168b0fbc0ffa86`，由 `refs/tags/codex/m2-s8-accepted-20261008` 定位。完整结论及最终独立签署见[独立验收报告](GridCrew_M2_独立验收报告.md#9-m2-s8-正式独立验收与收口2026-10-09)。本次只收口 M2，不进入 M3；主工作区既有 M3 改动保留，未自动合入已验收 M2 代码。无 Git remote，远程 CI 未运行。

原S7 f760b29后获批整改形成7436e15→24f9f17→5607c7b→fd7bd4e，旧标签保持。r4独立新克隆空卷实际全门耗时1969.767秒：687 Python/19TS、126真实集成（含三恢复）、10必需浏览器spec、500权限请求254拒绝无业务变化，44条内部命令exit0，0skip/unexpected/flaky。168 raw/562blob/892媒体文件及26恢复引用闭合，6个自有project已清理，原52/61/13资源不变。

2026-10-08收口14文档预核及全新561文件软件快照check通过（57.099秒、687Python/19TS）；提交命令当晚因自动审批额度服务失效未执行，非代码失败或安全判定。2026-10-09用户接续，先逐文件确认快照未变，经正常审批提交15c3df7、创建既定accepted标签，独立代理实际核commit/tree/tag/源码/20项/clean后最终签署。所有历史失败保留，未再建栈或重跑业务。最终原回执见独立报告及机器证据。

本工作区仅同步报告、状态、索引和任务书执行状态/两行哈希；M3许可证等原未提交修改不纳入提交，不合并产品修复、不宣称混合工作区通过。远程CI无remote未运行，生产/客户/M3不在验收内。M2无阻断遗留，停止。
