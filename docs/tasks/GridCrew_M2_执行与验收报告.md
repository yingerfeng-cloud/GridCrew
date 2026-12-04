# GridCrew M2：执行与验收报告（S7 实施候选）

日期：2026-10-01。范围：用户授权的 S0→S7；**不是 S8 独立验收报告，不宣称 M2 正式验收通过，不进入 M3。**

## 1. 结论与候选身份

后续 S8 状态：用户已另行授权独立验收；候选 `f760b29495c85ced3139e5da41c81c38d8ba1738` 完整统一复验通过，但独立组织/工作区权限补证受工具风控阻断，S8/M2-20 未通过。详见[独立验收过程报告](GridCrew_M2_独立验收报告.md)。以下保留 S7 实施时点结论，冻结引用不移动。

S0—S6 已逐阶段通过门禁并单独提交。S7 当前实现的完整统一入口已真实退出 0；全新克隆/锁定安装、工程质量、M0/M1/M2 源验证、三类恢复、两类恢复后浏览器及精确资源清理合取通过，0 skip、0 unexpected、0 flaky。此前失败不被删除或改成成功。

本报告及最终证据随 **一个 S7 阶段提交**交付；冻结引用为 `refs/tags/codex/m2-s7-candidate-20261001`，通过 `git rev-parse refs/tags/codex/m2-s7-candidate-20261001^{commit}` 得到唯一候选 SHA。该引用必须指向包含本报告的 S7 提交，不能指向下面的私有验证提交。提交后不再修改实现；S8 必须另行授权并在独立上下文验收。

完整实跑测试的私有验证提交为 `7c7b08c350bb4fe106ba93b62870aa864e2bf5fb`，其父输入为 S6 `614c130c3caf36dac795fa01da6d8f79d596f6fc`。它仅解决“先通过门禁再提交 S7”与“全新克隆必须有确定源码”的顺序，不是候选。实跑结束时主工作区 549 个非忽略文件与其逐文件 SHA/执行位一致；之后仅补本报告、证据与文档状态/哈希，不改产品、测试、依赖或部署字节。冻结前再次核对这种差异边界并执行完整工程检查。

机器证据：[S7 最终合取引用](evidence/m2_s7_final_gate_references.json)。其中保留实际用例标识、命令耗时/退出码、日志 SHA、锁文件 SHA、原 Task/Run、恢复切点和源清单摘要；完整原回执与 549 文件清单位于所引用的仓库外私有介质。候选提交不能自包含自己的 SHA，故通过上述冻结 Git 引用解析，S8 再记录确切验收对象 SHA。

## 2. 串行阶段提交与交付

| 阶段 | 独立提交 | 主要交付 |
| --- | --- | --- |
| S0 | `e4a9358` | D01/架构、模型、命令、队列、故障/恢复设计与锁定 SDK 能力冻结 |
| S1 | `2ee3b56` | 真实不可变员工快照、Task/命令/审批/计划事实、契约及 0010—0012 迁移 |
| S2 | `1f384f3` | 正式文件核验 Workflow、唯一启动、真实 Artifact/Evidence 与可信执行投影 |
| S3 | `822dbff` | 补参/审批子流程、消息回执、再鉴权、竞态及双用户界面 |
| S4 | `1094834` | Temporal Schedule/包装 Workflow、发生去重、有限补跑与计划管理 |
| S5 | `701b19b` | 故障注入、取消、真实补偿/受控恢复与投影对账 |
| S6 | `614c130` | Continue-As-New、Replay/跨构建兼容、Trace/指标/退出及协调恢复 |
| S7 | 本报告所在提交；以上冻结引用唯一选择 | 完整最小执行页面、统一验收、全回归/恢复/浏览器与候选证据收口 |

逐阶段首次失败、决策、运行命令、验证结果和遗留均保留在[实施计划](GridCrew_M2_实施计划.md)第 6—14 节及其证据引用，不以本报告抹去历史。

## 3. 实现清单与架构边界

- `packages/py/temporal_workflows` 实现 `DigitalEmployeeTaskWorkflow`、`HumanApprovalWorkflow`、`ScheduledEmployeeWorkflow`，与 M0 Smoke 分开。Workflow 保存等待/步骤/取消/补偿权威，Activity 执行真实鉴权、数据库与文件操作。
- `packages/py/domain`、`application`、`contracts`、`persistence` 和 `migrations/versions/0010`—`0016` 实现同租户事实/端口、固定版本与执行链、幂等操作、命令/审批/计划回执及排序/构建证据。没有数据库业务定时器、第二套工作流或任意改执行状态接口。
- `workers/agent`、`tool`、`artifact`、`dispatcher`、`event_publisher` 注册正式队列/Activity、固定命令传输和可信事实对账，并具备有界重试、健康/排空和可观测证据。对账不决定下一业务步骤。
- `apps/api` 提供受 OIDC/IAM/租户组织空间/CSRF 保护的任务、补参、审批、计划、取消/恢复及成果读取；生成 OpenAPI/TS 契约保持一致。
- `apps/web/src/TaskExecution.tsx`、`TaskReview.tsx`、`ScheduleManagement.tsx` 是最小真实执行验收界面，不是 M4 完整任务中心。S7 增加真实创建、执行引用/时间线、取消回执、结果字节/Evidence 查看与刷新/重登录闭环。
- S7 的 `execution_inspector.py` 为既有执行链读取补只读 Temporal Query：授权先于 Query，锁定 namespace/current Run/代际，3 秒 Query 上限；实时来源/时间与持久化投影分开，不可用显式显示，不改事实、不以 Query 序列授权命令、不改 Workflow History。
- `scripts/verify_m2.py` 及编排模块完成源码快照、新克隆、frozen 安装、源/恢复/浏览器门禁和精确资源核对；严格拒绝缺用例、skip、unexpected、flaky、隐藏重试、错项目/非空恢复目标及资源残留。既有 M1 专属环境防护未放宽。
- 仅执行 ADR-012 已批准的开发/验收最小运行快照；不自动激活员工、不实现完整发布/装配、Agent Runtime、模型、业务 Skill、客户系统或生产控制。Temporal 是唯一执行权威；没有新增/升级外部依赖。

## 4. 本次统一实跑与真实门禁

入口：`.venv/bin/python scripts/gridcrew.py verify-m2 --resume-owned-attempt <本次原前置构建失败的私有回执目录>`。仍强制重新快照、新克隆和 frozen 安装，未复用旧通过结果。私有新克隆 `gridcrew-m2-fresh-kuprsobk/checkout`，统一回执 `gridcrew-m2-acceptance-23q0xw73`；确切路径与 SHA 见最终引用。

原源项目 `gridcrew-m2-verify-339c252606c4` 是**本次统一验收从独立空卷创建**的专属前置源，不是用户栈或旧业务环境。第二次构建失败前没有开始业务。第五次接续严格核对原失败/日志、迁移/Compose/锁文件、7 个基础服务健康/零重启/归属/回环端口、全局资源不变；实际只读确认 56 个业务表为空，原 Workflow/Schedule 均 0。沿用最初创建前 52/61/13 基线，不把带前置资源的 59/63/14 当新基线。构建当前镜像后，用当前 API 镜像迁移并执行完整业务门禁。

锁定版本：Temporal Server 1.31.2 / Python SDK 1.30.0、PostgreSQL 18.4、Python 3.13.14、Node 24.18.0、pnpm 11.17.0、uv 0.12.16。镜像仅使用已批准同版本/同摘要别名，不改锁定版本或摘要。`pnpm-lock.yaml` SHA 为 `dfcafc0290ac21dfa93225504fa72b5924ef97b219066556c01efd8144ce1663`；`uv.lock` 为 `f7540288cf2460b78d6a8291f7af149c6e4a661aa1e73df3aa08b990f49e3752`。

| 实际门禁 | 结果 | 边界 |
| --- | --- | --- |
| 新克隆 / pnpm frozen / uv frozen | 均 exit 0；0.457 / 2.223 / 2.501 秒 | 独立 checkout/运行时；不是借开发机业务数据 |
| 官方时间跳跃服务前置 | exit 0；5.950 秒 | 本次克隆内实际下载/启动/RPC/关闭；不自动重试 |
| 完整工程 `check` | exit 0；56.746 秒 | 624 Python 软件、19 TS/前端；Ruff 405、mypy 316、契约/构建、架构、安全/许可证、严格资料基线均过 |
| M0/M1 平台集成 | 26 passed | 18 文件，真实 OIDC、双租户/多角色、事实/文件/证据/审计和回归 |
| M2 执行集成 | 70 passed | 21 文件，启动、迁移、故障/补偿、消息/续 Run、计划、Replay/跨构建、Trace/健康/退出 |
| 浏览器宿主集成 | 19 passed | 17 补参/审批/取消场景 + 真实创建/交付 1 项 + 计划综合 1 项；不是 19 个网页脚本 |
| 平台源浏览器 | 3 passed | 健康、真实登录/退出、Artifact/授权闭环 |
| M1 平台恢复 + 恢复后浏览器 | 各 1 passed | 仅平台恢复，不能代替 Temporal 业务恢复 |
| Temporal 四库存储/ACL/原技术 Run 恢复 | 1 passed | 技术子门禁，0 业务 Task；不冒称四状态业务恢复 |
| 四状态原业务 Task 恢复 + 恢复后浏览器 | 各 1 passed | HTTP/SDK 续跑原等待/补偿任务；浏览器随后读取原任务与成果 |
| 原资源清理核对 | 精确相等，新项目资源剩余 0 | 原 52 容器 / 61 卷 / 13 网络逐项身份、状态/网络保持 |

统一内部门禁总计 1290.203 秒，外层已安装执行 1295.553 秒；所有记录的命令 exit 0。Python 真实验收集成总计 **118** 项（26+70+19+3 恢复），软件门禁中的 119 个排除项并非跳过：其中 118 项转入真实环境门禁，另 1 个 `test_m2_retained_persistence_cut.py` 是固定历史失败切点诊断，不属于新克隆验收。全量必需浏览器注册清单 10 个不同 spec 均实际执行，0 skip/0 unexpected/0 flaky、forbidOnly、retries=0；Trace 另有真实浏览器链路验证。历史诊断未冒充本次验收。

文档收口后的完整工程 `check` 再次 exit 0，41.731 秒：624 Python、19 TS/前端、Ruff 406、mypy 316、安全 551 源、380 Node/69 Python 许可证及严格资料基线通过，0 skip/0 unexpected。实际日志 SHA `424b6bd00a35913138482831c803eedc7c4df337f591a6579fbed518a00e346b`、完整软件结果及检查回执 SHA 在最终引用中。随后只补这些回执文字/字段，再复核资料/安全/差异边界，不再改实现或启动新 Docker 栈。

冻结前逐一重新解析 45 个登记验收文件的真实结果、平台/恢复浏览器、私有证据 SHA 与 S0→S6 精确父提交链；M2-01—20 表行齐全。实跑后差异严格限定于 20 个报告/证据/文档状态文件，其余 531 个原验证文件 SHA/执行位不变，清单摘要 `b5fa4f43821f3a8f52265178a12dae85c08ac236e2a8108a0daf44cfda15f113`。首次临时矩阵提取正则转义错误导致断言失败，按实际表行编号解析后通过，未改变验收标准、产品或测试。

## 5. M2-01—20 实施证据映射

以下“通过”仅为 S7 实施结论，须由 S8 独立重新验收。机器引用包含所有实际 case ID；表列可定位的产品和测试文件，不用用例数量代替语义检查。

| 编号 | 实施结论 | 本次可核对证据与反例 |
| --- | --- | --- |
| M2-01 基线/范围 | 通过 | ADR-012、三 Workflow/固定队列注册；完整架构/依赖边界/严格基线；无 M3 或第二执行内核 |
| M2-02 模型/迁移 | 通过 | `test_m2_migrations.py`、`test_m2_execution_facts.py`、`test_m2_s6_migrations.py`；空库/M1 往返、model drift、既有事实保护、快照不可变/同租户/production 拒绝 |
| M2-03 唯一启动 | 通过 | `test_m2_task_delivery.py` 的事务失败、已提交未启动、start 后丢回执/超时/竞态及同键异参；原唯一 Workflow/Run/操作/交付数量一致 |
| M2-04 正式交付 | 通过 | 同文件交付用例及 `test_m2_s7_task_browser.py`；真实输入计算、输出字节 SHA、Evidence、SQL 与原生 Completed History/严格 Replay 一致 |
| M2-05 消息回执 | 通过 | SDK 消息探针、`test_m2_approval_delivery.py`、`test_m2_continue_as_new.py`、Query 授权/只读 API 单测；接收/处理分开，拒绝/并发/超时/跨 Run 原命令去重 |
| M2-06 多轮补参 | 通过 | 审批宿主的退回、多轮、旧轮次、权限撤销、超时竞态/重启；S7 双用户网页真实追加 revision 并再次审批；恢复后原 input 命令续跑 |
| M2-07 人工审批 | 通过 | 17 场景中的批准/条件/驳回/退回/超时升级、并发/迟到、自审批/撤销/副作用前再鉴权/父子取消；父子 History 与真实决定关联 |
| M2-08 定时 | 通过 | `test_m2_schedule_sdk_probe.py` 10 项与 `test_m2_schedule_create.py` 综合；原生触发、Skip/BufferOne、DST/有效期/catch-up/有限补跑、重复发生、管理竞态及员工/服务权限撤销 |
| M2-09 Activity | 通过 | `test_m2_worker_fault.py`、交付/补偿；实际 Worker/DB/S3 中断、重试/Heartbeat/取消/迟到 attempt、已提交丢回执，History 核验预算与副作用唯一 |
| M2-10 取消补偿 | 通过 | `test_m2_task_compensation.py` 6 项、审批父子取消和真实取消网页；已落地成果追加 abandoned/补偿事实，6 次失败后受控恢复/再失败/丢回执，不删除 Evidence |
| M2-11 接管 | 通过 | 补参/审批及恢复命令带 reason/auth/receipt；补偿与恢复拒绝越权、`mark_completed`/任意动作，拒绝与重复命令无事实副作用 |
| M2-12 投影 | 通过 | `test_m2_projection_order.py`、fairness、Continue-As-New、dispatcher/publisher lifecycle；重复/乱序/旧 Run/多轮同状态、DB 中断、Completed/Cancelled/Terminate 原生关闭事实对账 |
| M2-13 安全隔离 | 通过 | M1 双租户四角色/范围矩阵与 M2 任务/命令/审批/计划/成果反例；查询先授权，范围外 404/禁止 403，无事实副作用；生产身份缺失 fail closed，普通 API 无 Terminate/Reset |
| M2-14 成果/审计 | 通过 | 平台 Artifact/Evidence/事务/append-only 权限、M2 交付/审批/补偿/恢复；输出字节、来源/决定/回执/审计/Outbox 一致，异租户不可下载，历史不覆盖 |
| M2-15 可观测部署 | 通过 | `test_m2_trace_delivery.py` 5 项、fault privacy 9 项、health 6 项、dispatcher/publisher/fatal；真实浏览器→API→命令→Workflow→Activity→成果关联、指标/告警、脱敏/排空/崩溃非零退出 |
| M2-16 历史兼容 | 通过 | Continue-As-New 3 项、Worker upgrade 2 项、S5 legacy 原生 Replay、软件 corpus 18+3 项及真实时间跳跃；S4 旧 patch 分支/跨 Run 去重/旧任务同 Run 续跑，不关确定性检查 |
| M2-17 协调恢复 | 通过 | 四库存储子门禁及 `test_m2_business_restore.py`；原完成/补参/审批/待补偿与计划任务、原 History/ACL/S3/版本，源停止/目标隔离/计划暂停、0 丢失/重复，实际时长见第 6 节 |
| M2-18 API/浏览器 | 通过 | OpenAPI/TS 可重生；10 必需真实 spec，OIDC 多用户补参/重审/取消/计划管理、创建/下载/Evidence、刷新/退出/新会话及恢复后读取；没有页面 Mock 或浏览器直连 Temporal/DB |
| M2-19 全回归 | 实施通过，S8 仍须复验 | 当前精确 549 文件快照的全新克隆/frozen 安装、M0/M1/M2、质量、安全/许可/架构、三恢复与浏览器全过；本报告之后只有文档/证据差异 |
| M2-20 独立收口 | **未执行；准备输入** | 本报告/机器引用/冻结候选、History corpus/私有备份与资源核对交接；独立反例、候选新克隆/空卷复验和独立报告由 S8 完成 |

## 6. 恢复、资源与可复核边界

业务恢复源/目标为 `gridcrew-m2-s6-dr-e97e00b1d771-source` / `gridcrew-m2-s6-dr-e97e00b1d771-restore`。四库内容/ACL、对象字节、原 namespace UUID、8 个原 native Run 的完整事件/摘要保持；继续后严格 Replay 9 个 Run。5 个原 Task/父 Run 不替换，原事实保留；等待补参和审批分别经新真实人类 OIDC 会话继续，待补偿经允许恢复命令完成。未授权批准/恢复及任意完成动作被拒绝，重复恢复不产生额外事实。

实测协调切点 **2.688610 秒**，持久层恢复 **11.149800 秒**（含原生成员退役等待 7.855462 秒），随后业务恢复阶段 **42.103477 秒**。不能相加或改称生产 RTO/SLA。丢失原 Task/交付 0，重复 Task/交付 0；源未变且保持停止，正式 Schedule 保持暂停/1 个原发生，没有源目标双跑。恢复后浏览器读取这 5 个原 Task/Run，下载 4 个成果核对 SHA，核验原待补偿成果 abandoned/不可下载且 Evidence 保留；**不声称浏览器执行了 HTTP/SDK 恢复步骤**。

M1 平台恢复、技术 Temporal 恢复和上述业务恢复分层独立验证。原子回执中的 `s6_passed=false`、`s7_started=false` 或 `browser_e2e_proof=false` 是子门禁不自授整阶段结论的声明，不改写原回执；完整合取及另行浏览器机器结果证明各自范围。

成功后精确清理本次 6 个明确归属 Compose 项目：源 `gridcrew-m2-verify-339c252606c4`、平台恢复目标 `gridcrew-m2-platform-restore-14b32cb616a3`、技术恢复源/目标 `gridcrew-m2-s6-dr-36a664db5f52-{source,restore}` 和业务恢复源/目标 `gridcrew-m2-s6-dr-e97e00b1d771-{source,restore}`。其测试容器/专属卷/网络均移除，测试运行态不再保留；需复跑时从候选重新生成隔离环境，敏感原备份/日志/执行引用仍在私有介质。没有全局 prune，没有动 `round3a` 或其它既有用户项目。

最终全局清单精确等于最初创建前 **52 容器、61 卷、13 网络**；随后额外只读复核仍逐项相等。此前旧失败栈属于原基线，不在此次成功清理中擅自删除。临时克隆、原日志和备份作为 S8 证据受控留存，并不声称所有临时文件已删除。

## 7. 失败、决策与非阻断项

- 统一入口先后四次失败：mypy 泛型句柄错误；锁定 Linux 依赖构建 900 秒超时；官方时间跳跃服务下载使首个软件用例失败；官方服务前置准备 50.408 秒失败。原日志/退出码/源码 SHA 保留在[统一入口历史引用](evidence/m2_s7_unified_probe_references.json)。后续单独诊断或通过不覆盖这些失败。
- 构建顺序修正为当前镜像先构建、再创建支持资源、再用当前镜像迁移；BuildKit 仅缓存锁定 uv 依赖。原前置源接续必须通过空业务/资源归属保护，不因观察超时重启或创建重复栈。
- 双浏览器探针先暴露持久化状态缺实时等待阶段，产品补只读 Query；其后暴露验收 API 专属地址缺失、旧夹具少 lifecycle Activity、真实 SSO 无用户名框。分别修正实际原因，没有关闭断言、改状态或隐藏重试。历次失败与最终开发 2 项子集通过见[补参与取消引用](evidence/m2_s7_commands_probe_references.json)；该子集不是本次完整门禁。
- 旧历史外层文本扫描不能证明 patch 缺失，改核原生 base64 patch Payload；补 S4 精确源码的四份真实历史并保留 S5/S6 样本。新增可选内部字段为空时不序列化以保持旧 DTO 兼容，不改旧 History，见[兼容引用](evidence/m2_s7_legacy_probe_references.json)。
- 没有扩大 M2 范围、改变架构/依赖版本或引入新 ADR。生产 mTLS/细粒度服务 ACL、生产灾备认证和客户/高风险执行未完成且不在此本地验收结论中。
- **远程 CI 未运行**：本仓库没有配置 Git remote；本地等价完整门禁通过，不能包装为绿色 CI。S8 应核对这一限制。
- 保留非阻断告警：Starlette/anyio 上游弃用提示、真实浏览器链路的 websockets 弃用提示、Vite 948.76 kB 单包体积提示。Vite 预览容器不具备 Worker 的优雅退出承诺；曾见 exit137/非 OOM，不作为 Worker 排空成功证据。API/三个 Worker/dispatcher/publisher 的真实退出门禁单独核验。
- S7 报告生成审计首次把所有命令都视为具有 `timed_out` 字段而遇到 KeyError；Compose 成功回执只有真实 exit 0/时长。只改本轮证据提取，不改测试或原回执，随后核对 40 份存在的命令日志 SHA。

## 8. S8 交接与停止

交接对象为冻结标签解析的确切 S7 提交、本报告、最终机器引用、[实施计划](GridCrew_M2_实施计划.md)、架构/权限矩阵及运行手册、`tests/fixtures/m2_history` / `m2_legacy_history` corpus，以及最终引用指向的私有原日志、备份和完整文件清单。

S8 需独立新克隆/空卷运行全部门禁、进行权限/回执/竞态/旧 Run/补偿/双跑/架构反向审查，并在独立报告记录候选 SHA、实际结果及清理。当前 M2-20 尚未验收，不能由本执行上下文自授通过。若独立验收发现问题，须经授权整改成新候选再独立复验。

本轮到 S7 冻结后停止；不启动 S8、不自动创建或消息发送到其它任务，不编写或实施 M3。
