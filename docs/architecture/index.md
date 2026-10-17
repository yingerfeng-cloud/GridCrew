# 架构与治理索引

- [M3 缺参计划引用增量](M3_缺参计划引用增量_20261017.md) - 受检步骤/参数与服务器 Schema 摘要、旧 History 的缺省未知；人工输入等待/续办仍待接入。

- [M3 评测原生来源读取增量](M3_评测原生来源读取增量_20261017.md) - 当前权限/原分配、固定物理 Run、完整 History 与跨代际输入/memo；未知标记保留，不签评分/发布。

- [M3 评测运行读取权限增量](M3_评测运行读取权限增量_20261017.md) - 原三轮/180 Task 分配、当前逐案例权限与有界查询投影；不替代真实评分或开启评测/发布。

- [M3 有界结构化修复增量](M3_有界结构化修复增量_20261017.md) - 原失败重验、同调用/预留的一次修复与原生重试/Replay；实际账户、计量、账单及部署仍待验证。

- [M3 明确拒绝与主备切换增量](M3_明确拒绝与主备切换增量_20261017.md) - 原主请求的明确拒绝证明、固定主备有界切换及资金继续占用；真实主备/账单与部署仍待验证。

- [M3 响应实测用量与报价估算增量](M3_响应实测用量与报价估算增量_20261017.md) - 估算与实际费用分离、原响应/报价回读和已报告 Token 超限拒绝；真实账单与部署待落实。

- [M3 模型账单核验与预留释放增量](M3_模型账单核验与预留释放增量_20261017.md) - 原预算端口和独立账单证据；真实账单采集、运行中费用与完整部署待落实。

- [M3 原 Task 结果与补偿控制增量](M3_Task结果与补偿控制增量_20261017.md) - 复用既有队列、执行投影与补偿回执；实际部署和原生数据库待验证。

2026-10-12最新阶段决定：用户明确同意[阶段门禁澄清](../tasks/GridCrew_M3_S0_设计冻结与运行门禁澄清提案.md)，两份正式任务书同步为V1.3，S0设计/获批配置冻结后进入S1—S2。真实主备/预算、来源Fixture及三轮在S3—S5验证；24项最终标准、预算和S8边界保持。当前实证及冻结源SHA见[S0正式记录](../tasks/GridCrew_M3_S0_正式设计冻结记录.md)。下方旧日期状态保留历史。

- [架构基线](ARCHITECTURE_BASELINE.md)
- [领域模型](DOMAIN_MODEL.md)
- [统一事件目录](EVENT_CATALOG.md)
- [安全基线](SECURITY_BASELINE.md)
- [M0 技术栈基线](TECH_STACK_BASELINE.md)
- [M0 模块边界](M0_MODULE_BOUNDARIES.md)
- [M1 技术栈增量基线](M1_TECH_STACK_BASELINE.md)
- [M3 正式依赖采用基线](M3_TECH_STACK_BASELINE.md)
- [M1 平台基础架构设计](M1_ARCHITECTURE_DESIGN.md)
- [M1 数据模型冻结](M1_DATA_MODEL.md)
- [M1 API 与权限矩阵](M1_API_PERMISSION_MATRIX.md)
- [M2 Temporal 可靠执行内核架构设计](M2_ARCHITECTURE_DESIGN.md)
- [M2 数据模型冻结](M2_DATA_MODEL.md)
- [M2 API 与权限矩阵](M2_API_PERMISSION_MATRIX.md)
- [术语表](GLOSSARY.md)
- [开放问题](OPEN_QUESTIONS.md)
- [ADR 索引](adr/index.md)

本目录记录已冻结或待确认的架构治理信息。M0 的技术版本与工程骨架要求以用户提供的正式 M0 任务书为准，实际选择和镜像摘要记录在技术栈基线中。

2026-10-09 用户明确批准正式依赖、合成非敏感验收外发和 CNY 500/100/30/1 元总/日/轮/任务上限。正式声明、哈希锁与 frozen 安装已落实，主备北京端点及专用凭据引用已配置；实际账号 Key、目标/价表核验与 D04 仍待完成，S0 未冻结。见[采用记录](../tasks/GridCrew_M3_S0_正式依赖采用与模型配置记录.md)；原时点准备/拒绝记录保留，架构与 Accepted ADR 不改。

M0 与 M1 均已独立验收通过；证据见 [M1 独立验收报告](../tasks/GridCrew_M1_独立验收报告.md)。M1 第 0—7 轮实现均落实本目录已接受决策，没有形成第二套执行内核。

[M2 正式任务书](../tasks/GridCrew_M2_Temporal可靠执行内核正式任务书.md)于2026-10-09完成S8/20项独立验收，产品候选fd7bd4e、文档收口15c3df7；见[最终报告](../tasks/GridCrew_M2_独立验收报告.md#9-m2-s8-正式独立验收与收口2026-10-09)。ADR-012和Temporal唯一权威不变，未改架构/锁/部署，不进入M3；下方M3准备段落保留原时点状态。

[M3 任务书 V1.2](../tasks/GridCrew_M3_数字员工装配与Agent运行时正式任务书.md)记录 S0 准备授权及 2026-10-04 有限软件实现例外。2026-10-05 纯契约、Gateway 接口/校验及合成评测准备已交付；下列方案仍未正式冻结，不改写架构基线/Accepted ADR，M2 未收口、S1—S8 整阶段未通过。

- [M3 架构设计准备](M3_ARCHITECTURE_DESIGN.md)
- [M3 数据与迁移设计准备](M3_DATA_MODEL.md)
- [M3 API 与逐路径权限设计准备](M3_API_PERMISSION_MATRIX.md)
- [M3 准备接口权限增量](M3_准备接口权限增量_20261016.md) - 固定资金池与案例输入登记；原生范围及副作用验收待运行。
- [M3 能力登记权限增量](M3_能力登记权限增量_20261016.md) - 原生步骤/当前 execution:operate 约束的内部登记；不授予实际执行许可，原生数据库待验证。
- [M3 最终交付发布权限与事实增量](M3_交付发布权限增量_20261017.md) - 独立受控发布主体、既有 M1 权限、稳定操作/原子结果及事件；Task 生命周期仍由 Temporal 控制，0044 与默认 Worker 运行待验证。
- [M3 Agent/Skill/Gateway 运行契约准备](M3_RUNTIME_CONTRACTS.md)
- [M3 国内模型接入与费用方案](M3_MODEL_POLICY_PLAN.md)
- [M3 Flash/Lite公开价格参考（账户未核验）](M3_MODEL_PRICE_REFERENCE.json)
- [M3 岗位/沙箱/评测设计准备](M3_EVALUATION_DESIGN.md)
- [M3 60 案例规格（not_run）](M3_EVALUATION_CASE_PLAN.json)
- [M3 逐候选案例期望（未冻结/not_run）](../../tests/fixtures/m3_parallel/candidate_expectations.json)

阶段、待决和实际验证见 [实施计划](../tasks/GridCrew_M3_实施计划.md)、[S0 准备记录](../tasks/GridCrew_M3_S0_设计准备执行记录.md)与[有限软件执行记录](../tasks/GridCrew_M3_有限并行软件执行记录.md)。重要架构偏离仍须先有获批准 ADR。

2026-10-05 [D02 隔离解析](../tasks/GridCrew_M3_S0-D02_隔离依赖验证记录.md)发现既有 `websockets==17.1` 与 LangGraph 1.2.12 所需 SDK 上界冲突；依赖选择仍待决定，不改锁、安装或启动业务执行。

随后获批的[保持锁兼容调查](../tasks/GridCrew_M3_S0-D02_兼容候选调查记录.md)实证1.2.2/SDK0.3.15可解析，但旧SDK有已知高危公告版本命中，不自动准入；已修复SDK0.4.5仍要求WebSocket<17。没有改变运行拓扑/已接受ADR，拟单项隔离调整验证仍须另行批准。

后续已获批准的[单项隔离验证](../tasks/GridCrew_M3_S0-D02_单项依赖隔离验证记录.md)保留1.2.12/已修复SDK0.4.5，仅在临时约束改WebSocket为16.1.1；两平台解析成功、其余70原版本保持，91包隔离安装、两循环合成图/传输及98软件测试通过，许可证门禁拒绝两个新表达式。正式依赖、架构/Accepted ADR与执行拓扑不改；不签D02正式准入或S0冻结。
