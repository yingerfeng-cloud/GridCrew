# GridCrew Project Status

Current Release: R1
Current Milestone: M2 (S0-S6 Gates Passed; S6 Stage Commit Pending; S7 Not Started)
M-1: Completed
M-1C: Completed
M0: Independently Accepted (2026-09-20)
M1: Independently Accepted (2026-09-22)
M2: S0-S7 Authorized; S5 Committed 701b19b; S6 Gate Passed, Commit Pending; S8/M3 Not Authorized (2026-09-29)
Git Baseline: Committed on main

## 已冻结决策

- Temporal 是正式执行权威；PostgreSQL 保存业务事实和查询投影，不构成第二套状态机。
- Position/AccessRole、DigitalEmployee/EmployeeRelease、Artifact/Evidence 均为不同语义对象。
- Model Gateway 和 Tool Gateway 是外部调用的统一边界；Agent Runtime 不拥有企业任务生命周期。
- 统一事件 Envelope、Outbox 发布链路、幂等与审计语义已在 M-1C 冻结。
- ADR-012 已获用户批准：M2 仅前置最小不可变员工运行快照及开发/验收受控导入，完整员工装配与发布仍属 M3；用户后续已单独授权 S0—S7 实施，不包括 S8/M3。

## 权威与阶段边界

用户提供的 [M0 正式任务书](docs/tasks/GridCrew_M0_终局架构冻结与工程骨架正式任务书.md) 是 M0 唯一执行依据，已原样归档并完成第 0—8 轮执行。历史 [M0 范围摘要](docs/tasks/archive/GridCrew_M0_范围摘要_V0.1_已废止.md) 已废止。原型 V2.2 保留历史权威链，V3.1 作为最新批准的交互参考纳入基线。

2026-09-20，M0 经独立反例审查、整改和全新环境复验通过，证据见 [M0 独立验收报告](docs/tasks/GridCrew_M0_独立验收报告.md)。M1 随后按 [正式任务书 V1.0](docs/tasks/GridCrew_M1_平台基础与核心领域模型正式任务书.md)完成第 0—7 轮：领域与迁移、真实人类/服务身份、租户授权与审计、技术事件、Artifact/Evidence、最小界面与运维以及最终验收均已收口。实施证据见 [M1 执行与验收报告](docs/tasks/GridCrew_M1_执行与验收报告.md)。

2026-09-22，提交 `18d74d2` 在全新克隆、独立 Compose project 和空卷中完成独立复验：144 项非集成 Python、8 项前端/TypeScript、26 项真实集成、1 项备份恢复集成与 4 项 Playwright 全部通过，0 skip；真实 OIDC、M0 Smoke、Worker 恢复、数据库/S3、可观测性及恢复后浏览器闭环均通过。临时资源已清理，用户既有容器和卷未变。证据见 [M1 独立验收报告](docs/tasks/GridCrew_M1_独立验收报告.md)。M1 已独立验收通过，收口提交为 `2e7e458`；未获得 M2 开工授权。

## M2 实施状态

[M2：Temporal 可靠执行内核正式任务书](docs/tasks/GridCrew_M2_Temporal可靠执行内核正式任务书.md) V1.0 与[阶段拆分与验收标准](docs/tasks/GridCrew_M2_阶段拆分与验收标准.md)已编制：S0—S7 实施、S8 独立验收，共 20 项正式验收门禁。覆盖三类 Workflow、可靠命令、补参/审批、Schedule、取消/补偿、投影、历史兼容与包含 Temporal 的恢复演练。

M2-D01 已由用户明确批准并记入 [ADR-012](docs/architecture/adr/ADR-012-m2-minimal-executable-release.md)。S0 `e4a9358`、S1 `2ee3b56`、S2 `1f384f3`、S3 `822dbff`、S4 `1094834`、S5 `701b19b` 已分别通过阶段门禁并提交；S6 门禁已通过、待单独提交，S7 未开始。详细修改、失败/修复、验证证据和剩余问题见 [M2 实施计划](docs/tasks/GridCrew_M2_实施计划.md)第 12—13 节。S7 后必须冻结候选并停止，S8 独立验收另行执行，不进入 M3；当前不能宣称 M2 正式验收通过。

S6 接续子门禁已验证真实连续续 Run、S5 源代码到 S6 的原等待补参/审批任务跨构建续跑、独立原生 Worker 构建观测、空临时库迁移/受控降级保护、四类真实脱敏 History 归档/离线 Replay，以及新 Run 尚无 Worker 处理时保持未知的物理边界。三类 Worker 双队列自有就绪、低基数真实 Collector、并发上限、正常信号/在途 drain 与启动异常清理已验证；实际 API/审批浏览器、递送、三个独立 Worker、operation/Artifact/Evidence/Audit/Outbox Trace 与 command link、原生 attempt/retry 指标子门禁通过。续 Run 和无客户端追踪头的原生 Schedule 实际关联也已验证；服务身份撤销后真实拒绝交付、零成果 Evidence。完整故障追踪脱敏、其余指标/告警、运行中 fatal/递送保障和包含 Temporal 的空目标协调灾备仍未完成；S6 不提前提交、不进入 S7。

2026-09-28 续 Run/Schedule 追踪增量：最后全仓工程门禁通过（324 项 Python、15 项前端及格式/类型/安全/许可证/文档基线）；追踪/健康/旧源升级/续 Run 组合 16 项通过（110.84 秒），既有成果/审批/Schedule/身份回归 36 项通过（193.07 秒），均零跳过。实际高风险定时交付修复从当前同租户身份解析 requester 类型，仍独立复核服务身份及人工审批权限，不增加授权。只读核验76个自有Task全部113个原生Run及9个包装Run均关闭、SQL一致，9个自有Schedule仍暂停，六个既有服务健康，测试进程无遗留。失败原因、修复、原失败 Task 的保留、运行引用及最终资源/工程复核写入实施计划第 13 节；[新增引用](docs/tasks/evidence/m2_s6_run_schedule_trace_references.json)不是 History 归档或冻结候选。不能据此宣称 S6 整体或 M2 正式验收通过。

2026-09-29 SDK故障隐私与致命退出增量：异常导出只读视图、安全标准/structlog与官方Core日志转发保留真实异常传播和native History，启动配置不输出完整输入环境。修正未启动SDK同伴shutdown竞态及致命异常帧保留导致的解释器退出阻断；不延长原40秒、吞错或强制成功exit。完整故障/正常追踪/健康/旧源/续Run组合25项通过（125.87秒）、零跳过，含真实Update失败/validator拒绝和已启动Activity取消。17项隐私软件边界只作软件实证；[新运行引用](docs/tasks/evidence/m2_s6_fault_trace_references.json)区分基础设施探针与四个真实交付、一个真实撤权拒绝Task，保留第一次失败Run。既有36项与当前最终全仓正在复跑；其余指标/告警、运行中fatal/递送保障及协调灾备仍缺失，不提前提交S6或进入S7/S8/M3。

2026-09-29最终补记（替代前述本日待复跑状态）：扩展组合25项、既有业务/浏览器回归36项均零跳过通过；当前全仓346 Python、15前端及类型/安全/许可证/严格基线通过。只读核验86个自有Task的128个Run与11个包装Run均关闭、SQL一致，11个Schedule暂停，44个基础设施故障Run均关闭；34个trace库与原失败记录保留，六服务健康、无本轮测试进程遗留。早期半初始化库只读权限42501通过已有迁移身份的只读事务核验，未改权限/事实。S6仍未提交，下一步为其余真实指标/告警、运行中fatal/递送保障和协调灾备。

2026-09-29执行观测接续：新增只读 SQL 与严格 native Describe/Query 的有限 Gauge/本地诊断告警；失败/超限/旧 Query 缺字段明确未知，不增添任务执行状态机。五条真实追踪/交付路径5项通过、零跳过（108.62秒），包含60.825752秒实际pending告警、唯一Agent停后2.153481秒读取未知与原Run恢复、审批等待、40.456298秒原生Schedule名义迟发与实际overlap skip、投影落后/对账清除；原成果/Replay/撤权拒绝仍核验。Collector元数据首次被拒绝的失败保留，已增加精确有限服务/scope与实例格式验证，测试只接受本次实际进程的数据。独立dispatcher运行/停止正在验证，尚未代表S6合取通过；真实重试/补参/补偿/失败及unknown/quarantine告警、运行中fatal/publisher保障与协调灾备仍待补齐。详见[执行观测手册](docs/runbooks/M2_EXECUTION_OBSERVATION.md)，HEAD仍S5、S6未提交，S7/S8/M3不进入。

上述dispatcher子门禁最终1项通过、零跳过（31.71秒），服务端READ ONLY、实际四组件采集、SIGTERM自然exit0和同一进程可用性撤销均通过，空库仍无Task/dispatch；不当交付或完整运行保障。针对软件93项与严格类型265源通过，最新五个trace库5原Task/6Run全部关闭且SQL一致，2个Schedule暂停、各1 action/1 overlap skip。[当前引用](docs/tasks/evidence/m2_s6_execution_observation_references.json)已落盘，最新完整check随后执行；S6剩余门禁及停止边界不变。

当前完整代码check最终exit0：396 Python（常规109 integration/e2e排除）、15前端、Ruff353文件、mypy265源、安全474源、锁定许可证和严格资料基线通过；6项实际观测/交付子门禁另行零skip。Agent未知2.153481秒为读取与Collector断言总窗，不是单独RPC或生产SLA。最后仅本增量文档/引用格式与资料核验，不重造已完成任务；S6未提交、当前剩余见实施计划，S7/S8/M3未进入。

2026-09-29补参/补偿/未知/隔离观测接续：五条真实追踪含waiting_input与Failed告警通过；全部六种补偿复验零skip（160.68秒），实际retry/待补偿/unknown告警触发并经原任务授权恢复清除。真实身份冲突由正式递送五次重试进入quarantined，子门禁1项零skip（17.09秒），关闭自有冲突probe不自动解除隔离，Task无执行链或成果；首次断言/查询失败及原Task均保留。当前工程门禁396 Python/15前端、266源严格类型、安全与资料基线通过；新12项完整真实组合与资源审计待补记。修改清单、决定、证据和剩余问题已写入实施计划第13节与[新引用](docs/tasks/evidence/m2_s6_compensation_observation_references.json)。运行中fatal、publisher/dispatcher完整保障及协调灾备仍待完成，S6未提交、不进入S7/S8/M3。

本接续最终补记：12项完整真实组合零失败/零skip/零deselected通过（291.35秒），含unknown最早创建年龄20.053235秒的实际Collector精确比对与告警清除。只读审计26个精确自有库的25业务Run均关闭、SQL一致，4个Schedule暂停且各1 action/1 skip；3个冲突probe均终止，3个未启动Task及pending/quarantined事实保留，不假称交付完成。六服务健康、无本轮验证进程遗留，代码SHA/首次失败/原引用和剩余门禁已落盘。未提交S6、不进入S7/S8/M3；下一步先做运行中fatal/publisher保障，再做包含Temporal的协调灾备。

2026-09-29 publisher/运行期SDKfatal接续：补齐publisher独立入口正常信号、当前批次排空与启动失败清理，dispatcher复用纯信号辅助，Compose显式70秒hard stop边界但未重建保留容器。真实publisher两项零skip通过（5.42秒），含实际锁阻塞下SIGTERM与Inbox已提交/ACK未确认的强杀重启，Inbox/checkpoint单次、事件/Task事实SHA不变，未执行业务Task。真正SDK运行期线程执行器fatal子门禁零skip通过（10.98秒），兄弟已STARTED Activity完成、两个SDKshutdown、同一RuntimeError/BrokenThreadPool因果链、当前Collector ready1→0、自然exit1与原Failed/Completed History严格Replay。首轮软件/fixture/缓存失败和原资源均保留，80项针对软件与全仓406 Python/15前端、272源类型/安全/许可证/严格资料门禁通过。10项四文件实际完整组合及原范围资源审计待最终补记；详细修改/决定/失败/验证/剩余见实施计划第13节。dispatcher实际在途正式递送停止与协调灾备仍缺，S6未提交/未整体通过，S7/S8/M3未进入。

本接续最终补记：四文件10项真实完整组合零失败/零skip/零deselected通过（79.94秒），当前代码14个SHA与原运行引用/失败/资源审计已写入[进程生命周期引用](docs/tasks/evidence/m2_s6_process_lifecycle_references.json)。只读复核六个publisher库与一个精确观测库的8 Task仍未执行业务，5条技术事件已递送/Inbox单次、3条刻意未认领；三个SDK namespace的6原探针Run关闭（2 Failed/2 Completed/首次失败2 Terminated）。六服务健康、无本轮入口进程遗留，失败库/History和用户既有资源保留。S6剩余为dispatcher实际在途正式递送停止与包含Temporal主/Visibility的协调灾备，不提前阶段提交、不进入S7/S8/M3。

2026-09-29在途dispatcher补记（替代前述该项未验状态）：实际Server已接受的原启动回包暂扣后SIGTERM，正式入口完成当前ACK自然exit0、第二Task仍pending/attempt0；三类正式Worker续跑原Task/Run，真实文件hash/Artifact/Evidence/Completed与严格Replay通过。首次1项零skip（4.71秒）；最新五文件11项完整真实组合零skip通过（74.39秒），全仓406 Python/15前端、273源类型、安全/许可证/严格资料门禁通过。精确12库15 Task中仅两业务原Run实际完成且SQL一致，13刻意未启动事实保留；四SDK namespace的8辅助Run关闭，六服务健康、无本轮进程遗留。修改、决定、原引用、7个当前代码SHA与资源审计见[在途递送引用](docs/tasks/evidence/m2_s6_dispatcher_drain_references.json)。下一步直接含Temporal主/Visibility的同切点协调灾备与空目标恢复/RTO；S6合取未过、不提交，S7/S8/M3未进入。

2026-09-29四库持久层灾备接续（S6部分门禁）：新增M2协调备份/空目标工具、独立真实验证入口及仅自有项目端口override，M1行为不变。GridCrew/Keycloak/Temporal主与Visibility四库原始事实/序列/有效ACL和实际S3字节在停写切点/空目标核验；保留原namespace UUID/Run/History，目标新发服务OIDC原主体、原等待技术Run续跑及严格Replay、Schedule暂停/0发生、非空拒绝、源未变均通过。首个目标继承额外UPDATE的ACL失败、首次Matching未知和实际ringpop Fatal/重启失败原环境全部保留；收窄空目标导入前默认授权、等待原生旧心跳自然退役并观察原队列唯一poller后，当前全新门禁1项零skip通过（35.71秒），Server零重启。切点3.03秒、持久层恢复/校验16.03秒含退役等待，不是业务RTO。全仓437 Python/15前端、281源类型、安全/许可证/严格资料门禁通过；九项目各业务执行表0、四源原快照/S3未变，原22容器与用户round3a保留/健康，本轮进程0。修改、决定、失败、当前源码SHA和实际引用见实施计划第13节、[持久层引用](docs/tasks/evidence/m2_s6_persistence_restore_references.json)与[协调恢复手册](docs/runbooks/M2_COORDINATED_RESTORE.md)。四类原业务Task/正式Schedule恢复、人类授权和业务RTO仍待实施，不能以本技术探针代替M2-17；S6未通过/未阶段提交，S7/S8/M3未进入。

## M1 验收结果

- 身份与权限：真实 Keycloak OIDC code+PKCE、client credentials、服务端 Session/CSRF、双租户多主体和默认拒绝 RBAC+ABAC 已完成。
- 平台事实：Tenant、Organization、Workspace、Principal、Role/Policy、Position、DigitalEmployee、Artifact/Evidence、Audit/Outbox/Inbox 已完成；没有 Task、Approval 或 EmployeeRelease 发布表。
- 可靠性：同事务事实/Audit/Outbox、独立 publisher、幂等投影、真实 S3 文件流水线、协调备份与空隔离目标恢复已完成。
- 验收：144 项非集成 Python、8 项前端/TypeScript、26 项真实集成、1 项备份恢复集成和 4 项 Playwright 全部通过，0 skip；远程 CI 未运行。
- 独立抽查：实际库无 Task/Approval/EmployeeRelease 发布表；应用角色无 CREATE、DELETE 或 TRUNCATE 权限；匿名 S3 为 403；核心服务非 root；SeaweedFS `-volume.max=100` 生效。

## M0 实施历史

以下为各轮当时的实施记录；历史“进入下一轮”及“等待独立验收”描述不代表当前状态，当前状态以上节和独立验收报告为准。

M0 第 0 轮已完成：本机工具链、Docker、Git、指定依赖主版本和关键镜像摘要均已核查，[技术栈基线](docs/architecture/TECH_STACK_BASELINE.md) 已冻结。

M0 第 1 轮已完成：pnpm 与 uv workspace、版本文件、锁文件、共享检查配置、统一命令、空 Web/API/Worker 包及 Python/TypeScript 依赖边界测试均已建立并通过门禁。

M0 第 2 轮已完成：PostgreSQL、Temporal、SeaweedFS、OpenTelemetry Collector、Jaeger 及应用容器拓扑已建立；镜像 Tag 与 Digest、回环端口、健康检查、数据库最小权限以及 S3 鉴权边界均经真实运行验证。当前进入第 3 轮 API、Contracts、迁移与基础设施适配器建设。

M0 第 3 轮已完成：统一 Settings、公共错误与健康契约、PostgreSQL/S3 适配器、JSON 日志及 OTLP 基础、FastAPI 生命周期和真实依赖探针均已实现；唯一技术表已完成空库升级、降级和再次升级验证，API 容器以非 root 用户真实启动并通过就绪检查。当前进入第 4 轮 Temporal 平台烟雾链路建设。

M0 第 4 轮已完成：`GridCrewPlatformSmokeWorkflow` 通过独立 Agent、Tool、Artifact Task Queue 跨 Worker 执行，真实完成 Activity 失败重试、PostgreSQL 探针、S3 写读校验与清理；相同 `request_id` 返回相同 Run ID，Temporal Test Environment 重放通过，Worker 停止期间启动的 Workflow 在 Worker 恢复后继续完成。当前进入第 5 轮 Web 健康工作台建设。

M0 第 5 轮已完成：GridCrew 品牌壳层、基础路由、404、全局错误边界和响应式健康页已建立；页面通过 TanStack Query 真实读取 API、PostgreSQL、Temporal、S3、OTel 与三个 Worker 状态，并可触发和保存最近一次真实烟雾测试结果。Vitest 组件测试、生产构建、Compose Web 容器和本机 Chrome Playwright 端到端测试均已通过。当前进入第 6 轮 Contracts、可观测性与安全基础建设。

M0 第 6 轮已完成：FastAPI OpenAPI 已成为 TypeScript Contracts 的单一生成源，生成文件可重复且漂移门禁已接入；Event、Error、Health 与 Smoke 契约均纳入统一文档。浏览器请求、API、Temporal Workflow、Tool/Artifact Activities 的真实 Trace 已在 Jaeger 验证，Collector 同时暴露 API 与三个 Worker 指标。Secret 扫描、许可证白名单与机器报告已建立并通过，当前进入第 7 轮 CI、测试与文档建设。

M0 第 7 轮已完成：GitHub Actions 已建立 baseline-docs、frontend、python、architecture、contracts、integration-smoke、security-and-license 七类独立门禁；真实集成测试覆盖迁移升降级、跨 Worker 重试与幂等、S3 checksum、浏览器健康页和 Worker 停止后恢复。README、开发指南、模块边界与运行手册已补齐，当前进入第 8 轮干净环境重建与最终验收。

M0 第 8 轮已完成：在全新临时克隆和全新 Compose 数据卷中，从锁文件完成依赖同步、镜像构建、服务启动、迁移、Temporal 全链路冒烟、真实集成、浏览器端到端、Worker 恢复、Trace/指标、安全与许可证核验；全部正式命令通过，Git 清洁。实施证据见 [M0 执行与验收报告](docs/tasks/GridCrew_M0_执行与验收报告.md)。当前已停止开发，等待 M0 独立验收，不进入 M1。

## 待确认问题

当前 M2/S6 网络授权已解决，原第九专属环境四状态业务恢复已真实通过（1项零skip、108.29秒）：5原Task/父Run、原成果/不可变事实、补参/审批/受控补偿、人类重新OIDC登录、权限拒绝、9个严格native Replay及暂停计划不双跑。目标专用 `10.250.0.0/24` 已经Docker网络/主机路由冲突检查，目标身份/执行服务均零重启，保守业务恢复总窗53.361192秒。已按授权归档26份完整日志后移除四个空失败源的26个停止容器和4个空网络；数据卷、原私有配置、当前恢复源/目标及其余135个容器状态不变，网络剩29个。网络/前置复用与既有备份边界53项、严格类型289源通过；最新完整工程469 Python/15前端及安全、契约、资料基线通过，当前源码12文件真实S6合取41项零skip通过（432.34秒）、离线历史18项零skip通过（2.23秒）。当前仍S5 HEAD、S6门禁已通过/待单独提交、候选null，S7/S8/M3不进入；详情见实施计划末尾及业务接续引用。

本次接续仅只读复核同一授权停点：未收到明确批准，源四服务健康且零重启、业务库仍空、目标容器0、网络32/自有灾备22，exit0。未新增业务尝试或实现/环境变更；证据和剩余问题已更新到上述仓库记录。本次为同一阻点第二个目标轮，目标仍 active，S6/S7边界不变，不能把“接续任务”当作子网授权。

第三个连续目标轮补记：最新只读复核仍为源四服务健康/零重启、空业务库、目标容器0和网络32/自有灾备22，exit0。用户关于容器的提问未批准清理或配置子网；没有实现或资源变更。达到同一阻点三轮门槛后，目标状态实际更新为 `blocked`（等待授权），替代前一轮 active 状态。S6未通过/未提交，S7/S8/M3未进入；明确批准仅本次指定恢复目标的经冲突检查本地子网后方可继续。

2026-09-29 业务灾备接续仍未通过 S6：新增服务端默认关闭的停写模式及人类 OIDC/三类实际 SDK Worker 四状态恢复夹具。首次实跑漏关闭对账，原 Completed/Failed 与两个待审批任务均保留，备份尚未发生；第二次前置身份服务 unhealthy 后自动重启3次，不能当作通过。仅新专属验证环境限制身份服务内存并核验启动零重启，未重建保留/用户服务。最新修改、真实失败、软件446项/维护与架构定向22项的实际范围和剩余问题已写入实施计划与[业务恢复接续引用](docs/tasks/evidence/m2_s6_business_restore_references.json)。完整业务恢复、不可变事实/授权/原Run证据与S6合取仍待完成；HEAD仍S5、S6未提交、候选未冻结，S7/S8/M3不进入。

详见 [docs/architecture/OPEN_QUESTIONS.md](docs/architecture/OPEN_QUESTIONS.md)。首批真实 Skill、Connector 和客户业务场景未被本轮决定。
