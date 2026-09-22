# GridCrew M2：Temporal 可靠执行内核实施计划

版本：V1.0  
状态：S0 设计冻结完成；S1 待开始；未进入 S8/M3  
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

S0 输出提交使用提交主题 `docs(m2): freeze S0 execution design`；确切 hash 在 S1 首次记录时回填，避免在提交正文中产生自引用 hash 循环。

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
| S0 设计冻结 | 已完成，待提交 | `docs(m2): freeze S0 execution design` | M1 check 全绿；SDK 探针全绿；M2-01 通过；19 项均有证据计划 |
| S1 领域与契约 | 待开始 | `feat(m2): complete S1 domain contracts and migrations` | M2-02、M2-13 数据/权限部分；迁移往返和反例全绿 |
| S2 正式任务闭环 | 未开始 | `feat(m2): complete S2 reliable task delivery` | M2-03/04 及 09/12/14 基础；真实文件/History/输出一致 |
| S3 补参与审批 | 未开始 | `feat(m2): complete S3 input and approval commands` | M2-05/06/07 及 11/16/18 对应部分；竞态/重启全绿 |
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
| M2-02 | S1 | 迁移往返、model drift、快照解析/不可变/撤销/跨租户/production 反例 | 已规划 |
| M2-03 | S2/S5 | 提交前后、start 成功丢回执、HTTP timeout、补送竞态、同键异参 | 已规划 |
| M2-04 | S2 | 真实输入字节/hash → 计算 → 输出字节/hash → Evidence → History close | 已规划 |
| M2-05 | S3/S6 | Query 只读、Signal/Update 回执、重复/并发/续 Run 命令 | 已规划 |
| M2-06 | S3 | 多轮补参、旧轮次/权限撤销/超时竞态、Worker 重启 | 已规划 |
| M2-07 | S3/S5 | 五类审批结果、自审批/越权/重审/再鉴权/父子取消 | 已规划 |
| M2-08 | S4 | 真实 Schedule、Skip/BufferOne、时区/有效期/catch-up/backfill/竞态 | 已规划 |
| M2-09 | S2/S5 | retry/heartbeat/timeout/cancel/late attempt、已落地丢回执 | 已规划 |
| M2-10 | S5 | 等待/执行/副作用后取消，真实补偿、补偿失败恢复 | 已规划 |
| M2-11 | S3/S5 | 预定义接管动作 + reason/auth/receipt；任意改状态/脚本拒绝 | 已规划 |
| M2-12 | S2/S5/S6 | 重复/乱序/多轮同状态/旧 Run/publisher/DB 中断/终态对账 | 已规划 |
| M2-13 | S1—S7 | 双租户多主体全路由、Worker/管理面反例 | 已规划 |
| M2-14 | S2—S7 | Artifact/Evidence/Audit/Outbox/hash/审批/回执关联与不可覆盖 | 已规划 |
| M2-15 | S6 | 实际 Trace/指标/日志脱敏/健康/优雅退出/积压发现 | 已规划 |
| M2-16 | S3/S6 | Replay、时间跳跃、Continue-As-New、跨 Run 去重、跨 build 续跑 | S0 SDK 能力通过；业务证据待后续 |
| M2-17 | S6/S7 | 含 Temporal 协调备份、空目标恢复、等待续跑/成果/补偿/Schedule | 已规划 |
| M2-18 | S3/S4/S7 | OpenAPI/TS、真实 OIDC 多用户浏览器、刷新/重登 | 已规划 |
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

S1 前置条件：S0 阶段提交完成且工作区干净；先记录 S0 hash，然后只实施冻结的事实/契约/迁移和受控导入，不提前注册正式 Workflow 或把表存在当作 M2-02 全部完成。

## 8. 停止条件

- 需要完整 M3 发布/装配、Agent Runtime、模型/工具/客户系统能力或改变核心版本时停止。
- 需要生产凭据、客户网络、高风险真实副作用、破坏现有容器/卷或放宽服务端权限时停止。
- 任一阶段门禁失败先修复复验；证据缺失不得进入下一阶段。
- S7 候选冻结后停止；不执行 S8，不进入 M3。
