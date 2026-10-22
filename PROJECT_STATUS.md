# GridCrew Project Status

## 当前状态（2026-10-22）

Current Release: R1
Current Milestone: M3 S5 Implementation and Runtime Verification
Active Branch: codex/m3-limited-parallel-20261004
M0 / M1 / M2: Independently Accepted
M3 S0: Design and Authorized Configuration Frozen (2026-10-12)
M3 S1-S5: Implementation Progress Recorded; Complete Runtime Gates Not Yet Passed
M3 S6-S7: Full Reliability, Recovery and Unified Acceptance Pending
M3 S8: Separate User Authorization Required

2026-10-22 [独立执行身份真实登记与权限核验](docs/tasks/GridCrew_M3_S3_独立执行身份真实登记与权限核验执行记录.md)已按明确许可完成五项：原客户端仅创建一次，修正 Keycloak 关闭默认项回读后沿原计划和请求键接续；四份 Audit／Outbox、实际四动作／组织空间与 SQL 身份映射通过。当前 253 项软件、mypy 1322 源及格式通过，原失败保留。最新校准只读预检已识别真实执行身份，仅缺原预算登记和单一来源；原资金 GET 404、Task／模型／预算各表为 0。五项不再待确认，资金、模型／校准、Worker、前端继续关闭；下方待确认描述保留历史时点。

2026-10-22 [校准运行包与真实前置核对准备](docs/tasks/GridCrew_M3_S3_校准运行包与真实前置核对准备执行记录.md)已接通默认离线、原身份／资金／私有桶预检及关闭的显式诊断运行入口；129 项软件、6 项临时本机 Temporal 软件／Replay、mypy 1322 源及格式通过。真实预检私有桶认证／匿名边界通过，独立执行回执、原预算和单一来源仍缺；无模型 Key 读取、严格 RunPlan、Task 或应用 Worker 启动。原五项范围／请求不变，原确认待回复；模型／校准、Worker、前端和资金登记继续关闭。

2026-10-22 [原资金来源与登记接续准备](docs/tasks/GridCrew_M3_S3_原资金来源与登记接续准备执行记录.md)已实现默认离线／只读及关闭的明确登记／原键恢复；150 项相关软件、mypy 1318 源和 Ruff／格式通过。真实只读核对原数据库身份、Pool／账户／预留／绑定／登记 Audit／Outbox 前后全为空，GET 404，未绑定来源或登记。原五项范围／请求及关闭项保持，当前来源计划已离线接续，仍等待原确认；模型／校准、Worker、前端和资金登记关闭。

2026-10-22 [独立执行身份登记与原请求恢复准备](docs/tasks/GridCrew_M3_S3_独立执行身份登记与原请求恢复准备执行记录.md)已实现默认离线、固定五项登记及显式原键恢复；114 项相关软件、mypy 1315 源及 Ruff／格式通过。原 API／IdP／资源真实只读核对通过，执行客户端仍不存在；原资金 GET 404，原持久库预算池／账户／预留／绑定／登记回执均为 0。五项具体计划已离线审阅，实际写入待本次许可；原七项资产不重复登记，模型／校准、Worker、前端和资金登记保持关闭。

2026-10-22 [独立执行身份与原资金只读准备](docs/tasks/GridCrew_M3_S3_独立执行身份与原资金只读准备执行记录.md)已实现两项默认离线入口及 32 项新软件检查，连同原应用准备共 70 项通过，mypy 1311 源文件通过。真实预检确认原资源／身份／关联 Release 和实际 API 契约匹配，拟建 IdP 执行客户端不存在、原资金 GET 仍为 404；真实认证会话已退出，没有身份／IAM／资金写入。原 API 沿历史来源运行，当前源码新计划仅预检、未重启。继续受控身份登记实现及原资金来源核对，模型／校准、Worker、前端与资金登记关闭。

2026-10-22 [采集权限与校准关联资产登记](docs/tasks/GridCrew_M3_S3_采集权限与校准关联资产登记执行记录.md)已按用户明确许可执行：七项 API 均返回 201，七份 Audit／七份主体绑定 Outbox 与原响应独立只读核对通过；真实服务可读新 M2 关联 Release，组织内四项读取生效、租户范围及模型／执行／发布权限拒绝。原脚本最终按明文前缀查 Outbox 的断言失败已保留，没有重复登记；原七项基础资源与源码保持。真实采集／关联引用已固定，后续准备独立执行身份和唯一原预算；资金、模型／校准、Worker、前端继续关闭。下方七项“待批准／未执行”是上一轮时点。

2026-10-22 [单 API 真实登录与受保护资产核对](docs/tasks/GridCrew_M3_S3_单API真实登录与受保护资产核对执行记录.md)已按本次许可执行：原单 API 在 `127.0.0.1:36556` 运行，真实人类 OIDC／退出、服务映射／未映射拒绝、私有桶及现有采集引用的真实 SQL 解析通过；原基础资源保持。健康为 HTTP 200／degraded，三类 Worker 不可用。原资金 GET 为 404、Release 为 0，未登记新资金或新增资产。自动审批拒绝四项组织读取权限及校准关联对象的持久化登记，七项具体变更已形成[待批准方案](docs/tasks/GridCrew_M3_S3_受保护采集与校准关联资产登记方案.md)；其后只读核验通过，没有绕过。模型／校准、Worker、前端保持关闭；下一步获准后登记资产，并继续核对唯一原预算和独立执行身份。下方“API 未启动／待确认”为各准备轮历史。

2026-10-22 [应用入口与原持久环境接续准备](docs/tasks/GridCrew_M3_S3_应用入口与原持久环境接续准备执行记录.md)已补齐当前来源绑定、原初始化／原生快照引用、封闭环境和单 API 前台入口；38 项新检查加原范围共 203 项软件通过，mypy 1308 源文件通过。具体应用包离线加载及原七项基础服务／SQL 初始化的真实只读观察通过，原数据未重建。API 尚未启动，待本次具体应用范围确认；模型／校准、Worker 与前端继续关闭。下一步真实登录、私有桶及受保护 M3 资产；旧数据库／完整软件结果保持原来源。

2026-10-22 [数据库复验与基础服务初始化](docs/tasks/GridCrew_M3_S3_数据库复验与基础服务初始化执行记录.md)已按本次单独授权完成：0052／147 项真实 PostgreSQL 全部通过、专用测试资源清理；原七项基础服务实际就绪，首次固定权限初始化和原 Audit／Outbox／身份回读通过。首次测试配置和 Compose／资源观察失败均保留，兼容修正后 165 项软件、mypy 1304 源文件及同一原生资源读取通过；全新两步启动尚未另建资源执行。当前四项长期服务健康、三个一次性任务退出 0，模型／校准、API／应用 Worker／前端保持关闭。下一步准备真实 OIDC、独立采集、原存储／Release／资金的受控应用资产；完整计量和 S6—S8 仍待完成。各来源与范围分别见记录，下方“启动待授权／147 项未执行”为当轮历史。

2026-10-22 [基础运行包与首次初始化准备](docs/tasks/GridCrew_M3_S3_基础运行包与首次初始化准备执行记录.md)已接通独立数据库复验、七项基础服务、首次固定权限／原回执回读与保留卷的停止；当前具体私有包已离线核对。160 项相关软件、mypy 1304 源文件、Ruff／格式及 S0 冻结来源通过；当前 21 模块／147 项 PostgreSQL 仅发现，实际运行仍为零。准备工作已形成可审阅启动方案，真实复验和首次初始化待相应启动授权；模型／校准、Docker、API／应用 Worker／前端均未启动。以下记录保留各轮实际范围，不替代本段当前结论。

2026-10-22 [原资金登记只读恢复](docs/tasks/GridCrew_M3_S3_原资金登记只读恢复执行记录.md)已接通私有 GET、当前租户范围权限和原 Pool／Outbox 核对，读取不重建登记或余额。184 项相关软件、mypy 1295 源文件、生成契约与 TypeScript 类型检查通过；新增 5 项 PostgreSQL 用例，当前 21 模块／142 项仅发现、未执行。继续实际身份、原持久资金、存储及受控运行包，模型、Docker、预览保持关闭；下方 137 项为上一轮准备范围。

2026-10-22 [本地初始权限与数据库验证准备](docs/tasks/GridCrew_M3_S3_本地初始权限与数据库验证准备执行记录.md)已把首次空库的固定 M3 角色接入原初始化脚本，默认不启用，原自动权限基线不扩大。168 项软件检查及 mypy 1293 源文件通过；新增 6 项 PostgreSQL 用例纳入当前 20 模块／137 项必需范围，新计划离线核对通过。未执行数据库或实际赋权；继续实际执行／采集身份、既有 Release、原资金及存储运行包，模型、Docker、预览关闭。下方较早的“初始化候选仅私有准备”已由本记录接续。

2026-10-22 用户已批准[首轮有界校准](docs/tasks/GridCrew_M3_S3_首轮模型校准与计量来源澄清提案.md)仅设计与实现，并明确保持关闭；[默认关闭入口](docs/tasks/GridCrew_M3_S3_有界模型校准入口实现记录.md)已接通专用契约、共享预算、真实 Task 事实与原件、Model Gateway 和 Temporal。相关软件／本机原生验证见记录，0052 尚未在 PostgreSQL 执行；生产回执缺少聊天封装解释时仍停止为未核验。实际模型、Docker 和前端启动未获本次授权，正式运行门禁不变。

最新[完整软件通过与报告核验](docs/tasks/GridCrew_M3_S7_完整软件通过与报告核验执行记录.md)确认提交 `0d65f9f` 的完整 6113 项 Python 软件范围全部通过，零失败／跳过／unexpected，pytest 退出 0；原包装器因报告超出 M2 的 5 MB 上限退出 1，原错误保留。独立审计已交叉核对全部原件，新增 M3 有界读取器实际核验通过，40 项新检查与原 M2 兼容检查合计 64 项通过，mypy 1291 个源文件通过。新增读取器后的源码没有再次作完整全量运行；此前[三项失败与断言修正](docs/tasks/GridCrew_M3_S7_完整软件复验与断言接续记录.md)、沙箱权限失败及[1800 秒中断](docs/tasks/GridCrew_M3_S7_软件回归检查与原件保护准备记录.md)保持历史。受控初始化候选仅私有准备、未授予实际权限；模型、Docker、预览保持关闭，S7 和完整运行门禁仍待完成。

最新运行观测增量为[预算拒绝与核验费用观测](docs/tasks/GridCrew_M3_S3_预算拒绝与核验费用观测执行记录.md)：原账本的四维拒绝及成功提交后的核验费用进入有限私有指标／Trace，未知、回滚和幂等不会补计；366 项相关回归及两项本机 Temporal／Replay 通过。指标不是精确账本，完整 CLI／真实计量、主备、费用、评测及浏览器门禁继续待验，模型和预览未启动。

最新可靠性增量为[审批原生观察有界恢复](docs/tasks/GridCrew_M3_S6_审批原生观察有界恢复执行记录.md)：暂时只读查询故障不再变成永久任务事实／人工拒绝，仍受原五次／60 秒策略和每次当前来源检查约束；319 项相关软件／旧 History、14 项本机原生检查通过。另捕获并修正原生测试的 45 微秒输入时间边界，生产期限不放宽；上一轮偶发失败不倒推唯一原因，完整阶段与运行门禁继续。

最新产品增量为[评测请求刷新与登录恢复](docs/tasks/GridCrew_M3_S5_评测请求刷新与登录恢复执行记录.md)：最小本机引用、发送前保存、同键恢复和回执后的只读查询，配合原生跨页面互斥与身份／候选隔离。503 项前端回归及四项隔离 Chromium 平台检查通过；没有启动 GridCrew 或业务浏览器闭环，精确计量／运行资产和真实门禁继续待验，预览保持关闭。

此前[评测启动准入与界面](docs/tasks/GridCrew_M3_S5_评测启动准入与界面执行记录.md)已接通公开创建、原三轮／180 指派、当前 Worker／两家账户／价格／共享资金及最终授权核对；本轮恢复沿用原 API 和后端幂等，不增加运行资格。

最新准备为[浏览器装配验收入口](docs/tasks/GridCrew_M3_S5_浏览器装配验收入口准备记录.md)：三岗位保存／续编、并发冲突和候选回读脚本、私有引用及真实会话加载已补齐，19 项配置软件检查及类型／lint／用例发现通过。实际浏览器执行为零，预览保持关闭，界面与完整运行验收仍待完成。

最近产品增量为[模型物理交换观测](docs/tasks/GridCrew_M3_S3_模型物理交换观测执行记录.md)：原 Gateway 发送层采集实际尝试／耗时／协议结果和报告用量，未知费用保持未知；观测故障和恢复不会引发重发，默认租户诊断排除跨租户模型汇总。469 项相关软件、四项本机 Temporal 和五项旧 History 验证通过。完整 CLI／真实计量与预算／账单指标仍待落实。

此前[Activity 追踪与指标采集](docs/tasks/GridCrew_M3_S4_Activity追踪与指标采集执行记录.md)、[Worker 采集身份引用](docs/tasks/GridCrew_M3_S4_Worker采集身份引用执行记录.md)、[原决策只读装配](docs/tasks/GridCrew_M3_S4_原决策只读资产装配执行记录.md)、[连接器运行凭据统一](docs/tasks/GridCrew_M3_S4_连接器运行凭据统一执行记录.md)及 [Schedule 未决控制安全停止](docs/tasks/GridCrew_M3_S5_Schedule未决控制安全停止执行记录.md)保持。用户已恢复本次独立数据库复验，[实际执行记录](docs/tasks/GridCrew_M3_S5_独立数据库复验执行记录.md)确认：空库、M2 数据升级及 18 个模块的 129 个真实 PostgreSQL 用例全部通过，0 skip / 0 unexpected；本次专用容器、网络和卷已清理。

默认 `bridge` 变化的本次原因已由 Docker 本机日志定位：休眠时返回盘点缓存，启动 PostgreSQL 唤醒 VM 后重新生成空默认网络。原失败记录保留，接续没有再次启动 Docker 资源；其余既有资源未变，唤醒后的严格盘点与清理后完全一致。详见[运行手册](docs/runbooks/M3_DATABASE_VALIDATION.md)。

当前待办是真实主备模型/计量/账单、完整三轮及版本对比、浏览器闭环和 S6-S7 全量门禁。本次授权仅恢复这一次独立数据库复验；前端预览和其他 Docker 启动仍遵守原限制，模型生成调用保持关闭。

此前补齐[进程运行模式与队列就绪](docs/tasks/GridCrew_M3_S4_进程运行模式与队列就绪执行记录.md)：M3 模式缺少必需绑定时提前拒绝启动，API 核对十个队列/类型和对应角色的新鲜实际轮询；166 项软件及 1 项独立本机 Temporal 通过。完整资产加载、消息计量与账户来源仍待落实；首轮校准设计／实现现已获准，实际运行及生成开关继续关闭。此前[输入计量交叉核验](docs/tasks/GridCrew_M3_S3_输入计量上界交叉核验执行记录.md)和[账单来源导入](docs/tasks/GridCrew_M3_S3_原始账单来源导入执行记录.md)保留；用户无需预先导出尚未产生的生成账单。

实施细项以 [M3 实施计划](docs/tasks/GridCrew_M3_实施计划.md)和各次执行证据为准。以下为各日期的历史记录，不能作为当前阶段、凭据缺项或重复开工的判断依据。

## 历史执行记录

2026-10-17 M3 S4 最终交付发布器已实现：原生完整来源/实际聚合经 M1 上传与回读，专用 Evidence/TaskDeliverable/稳定操作/Audit/Outbox 原子发布；补审收紧原目标输入绑定，2703 软件、8 HTTP 通过，0044 只离线准备。成果 Worker、原 Task 结果/补偿和真实部署继续实施，Docker/数据库与前端预览仍暂缓。见[执行记录](docs/tasks/GridCrew_M3_S4_最终成果与交付事实发布执行记录.md)。

2026-10-17 M3 S4 最终交付内容聚合已实现：完整实际结果图到四类有界事实/原回执/规范化字节；2673 软件、5 项真实本机 HTTP、类型/冻结/两包构建通过，保留沙箱失败。正式 Artifact/Evidence/TaskDeliverable、结果投影/补偿及实际部署继续实施；Docker/数据库与前端预览仍暂缓。见[执行记录](docs/tasks/GridCrew_M3_S4_最终交付内容聚合执行记录.md)。

2026-10-16 M3 继续执行，M2 基线对应已明确：已验收产品通过 `e9304f5` 内容接入，M2 标签/历史保留；两份过程资料与权限矩阵从验收收口提交原字节补齐。见[基线对应记录](docs/baseline/M2_M3_BASELINE_HANDOFF.md)。不以 Git 合并为继续开发门槛；Docker/数据库与前端预览仍暂缓，M3 最终验收尚未完成。

2026-10-09 用户明确批准正式依赖、合成非敏感验收外发和 CNY 500/100/30/1 元总/日/轮/任务上限。正式声明、哈希锁与 frozen 安装已落实，主备北京端点及专用凭据引用已配置；实际账号 Key、目标/价表核验与 D04 仍待完成，S0 未冻结。本次修改/实际回归/失败与剩余条件见[采用记录](docs/tasks/GridCrew_M3_S0_正式依赖采用与模型配置记录.md)。下方各日期保留历史状态，原自动审批拒绝已由明确批准解除。

2026-10-05 接续已授权S0依赖准备，真实隔离解析发现LangGraph1.2.12的SDK WebSocket上界与现有17.1冲突；默认DNS失败与获准联网后的版本无解分别保留，见[D02记录](docs/tasks/GridCrew_M3_S0-D02_隔离依赖验证记录.md)。未安装/执行图或修改两锁、业务代码、M2候选；原候选未采纳、D02兼容方向待决定。这是新的准备结果，不是被冻结的依赖选择或M2缺陷。

用户随后批准保持锁的兼容调查：1.2.2/SDK0.3.15解析91包成功、原71版本全保持，但SDK命中官方高危公告版本范围，不直接采纳；已修复SDK0.4.5仍与17.1解析冲突。见[兼容调查](docs/tasks/GridCrew_M3_S0-D02_兼容候选调查记录.md)。没有安装/漏洞实证，下一步单项WebSocket隔离调整验证待批准，S0未冻结。

其后用户明确回复“允许”，开展[单项WebSocket隔离验证](docs/tasks/GridCrew_M3_S0-D02_单项依赖隔离验证记录.md)。1.2.12/SDK0.4.5/WebSocket16.1.1在macOS/Linux ARM64均解析91包成功，其余70原版本全保持；91包隔离安装、两循环图/传输和98项软件测试通过，但完整许可证门禁exit1拒绝两个表达式。不改正式锁/业务代码/M2候选，不以准备性探针签D02准入或S0冻结。以上兼容调查的“待批准/未安装”保留原时点含义。

2026-10-06 用户明确批准两项许可证的准入条件与门禁修改；仅新增两个完整表达式并验证，不省略 MPL 条件或放行其他组合。见[许可证准入记录](docs/compliance/M3_S0_D02_LICENSE_ADMISSION.md)。原 exit1 材料保留，后续复验另记；正式锁/安装集合/业务代码不改，D02 整体、S0 冻结与 M2 正式收口仍未通过，不进入 M3 业务实现或客户分发。

## 已冻结决策

- Temporal 是正式执行权威；PostgreSQL 保存业务事实和查询投影，不构成第二套状态机。
- Position/AccessRole、DigitalEmployee/EmployeeRelease、Artifact/Evidence 均为不同语义对象。
- Model Gateway 和 Tool Gateway 是外部调用的统一边界；Agent Runtime 不拥有企业任务生命周期。
- 统一事件 Envelope、Outbox 发布链路、幂等与审计语义已在 M-1C 冻结。
- ADR-012 已获用户批准：M2 仅前置最小不可变员工运行快照及开发/验收受控导入，完整员工装配与发布仍属 M3；用户先授权 S0—S7，后另行批准 S8 及限定M2整改/新候选复验；本任务不进入M3。

## 权威与阶段边界

用户提供的 [M0 正式任务书](docs/tasks/GridCrew_M0_终局架构冻结与工程骨架正式任务书.md) 是 M0 唯一执行依据，已原样归档并完成第 0—8 轮执行。历史 [M0 范围摘要](docs/tasks/archive/GridCrew_M0_范围摘要_V0.1_已废止.md) 已废止。原型 V2.2 保留历史权威链，V3.1 作为最新批准的交互参考纳入基线。

2026-09-20，M0 经独立反例审查、整改和全新环境复验通过，证据见 [M0 独立验收报告](docs/tasks/GridCrew_M0_独立验收报告.md)。M1 随后按 [正式任务书 V1.0](docs/tasks/GridCrew_M1_平台基础与核心领域模型正式任务书.md)完成第 0—7 轮：领域与迁移、真实人类/服务身份、租户授权与审计、技术事件、Artifact/Evidence、最小界面与运维以及最终验收均已收口。实施证据见 [M1 执行与验收报告](docs/tasks/GridCrew_M1_执行与验收报告.md)。

2026-09-22，提交 `18d74d2` 在全新克隆、独立 Compose project 和空卷中完成独立复验：144 项非集成 Python、8 项前端/TypeScript、26 项真实集成、1 项备份恢复集成与 4 项 Playwright 全部通过，0 skip；真实 OIDC、M0 Smoke、Worker 恢复、数据库/S3、可观测性及恢复后浏览器闭环均通过。临时资源已清理，用户既有容器和卷未变。证据见 [M1 独立验收报告](docs/tasks/GridCrew_M1_独立验收报告.md)。M1 已独立验收通过，收口提交为 `2e7e458`；未获得 M2 开工授权。

## M3 当前执行状态

2026-10-04 用户明确同意 [有限并行方案](docs/tasks/GridCrew_M2_收口推进单.md#项目有限并行方案已批准)。2026-10-05 在独立分支完成纯装配/依赖/Schema 契约、Gateway 接口与结构化校验、60合成案例/20本地原件与评分软件；新增98项测试及明确排除运行用例后的718项软件回归通过，见[执行记录](docs/tasks/GridCrew_M3_有限并行软件执行记录.md)。正式任务书/阶段标准 V1.2、实施计划 V0.2 已记录例外。M2 未收口，S0 未正式冻结，真实执行接入/付费调用/迁移/API/发布仍受原条件控制；24 项最终验收标准不变。以下保留设计准备历史时点。

2026-10-02 用户明确允许 S0 设计准备先行并要求开始执行任务书，后续委托国内模型/OpenAI 兼容或火山模型规划。已形成 [M3 实施计划](docs/tasks/GridCrew_M3_实施计划.md)、架构/数据/逐接口权限/运行/模型费用/评测方案及 60 案例规格，实际验证见 [S0 准备执行记录](docs/tasks/GridCrew_M3_S0_设计准备执行记录.md)。任务书/阶段文件 V1.1 只前移准备进入时点，24 项正式门禁不变。M2 未收口，D01 实际双目标/凭据/外发/费用、D02 依赖实证、D04 真实评测冻结尚缺；S0 未正式冻结，S1—S8 未启动，无业务/模型/运行环境变更，S8 另行授权。

## M3 编制历史（保留原时点结论）

2026-10-01，按用户当前明确要求提前编制 [M3：数字员工装配与Agent运行时正式任务书](docs/tasks/GridCrew_M3_数字员工装配与Agent运行时正式任务书.md)及[阶段拆分与验收标准](docs/tasks/GridCrew_M3_阶段拆分与验收标准.md)。覆盖八步装配、四类 Registry、Model/Tool Gateway、LangGraph/Agent Runtime、岗位 Golden Dataset、正式发布/入职/灰度/回滚；划分 S0—S7 实施与 S8 独立验收，定义 M3-01—24 门禁。当前只编制文档，所有阶段未启动；不修改业务实现、M2 冻结候选或独立结论，不调用模型、不创建验证环境或派发实施任务。M2 独立验收正式收口与 M3 明确实施授权仍是开工前置条件。真实模型/费用授权、精确依赖和评测预算在获准后的 S0 冻结，客户场景及长期记忆选择未被代决。

## M2 实施状态

2026-10-09 正式收口：M2-01—20 已由原独立验收代理全部核验通过。受验产品候选 `fd7bd4e8bc42fb8b2f63b99bdbd3c43a10cf49c2`；docs-only 收口提交 `15c3df75a4223525bc4a0dacff168b0fbc0ffa86`，由 `refs/tags/codex/m2-s8-accepted-20261008` 定位。完整结论及最终独立签署见[独立验收报告](docs/tasks/GridCrew_M2_独立验收报告.md#9-m2-s8-正式独立验收与收口2026-10-09)。本次只收口 M2，不进入 M3；主工作区既有 M3 改动保留，未自动合入已验收 M2 代码。无 Git remote，远程 CI 未运行。

下方为各历史时点记录，不覆盖本段最终签署。

2026-10-01 本轮明确停点：当前冻结候选 `f760b29` **不能签署验收通过**；M2-13 的组织/工作区全入口拒绝及无副作用证据不足，M2-20 的独立终局判断未完成。用户要求尽快完成后，实际向原独立代理派发了纯既有材料只读审查，收到进展但又被平台中断；累计 3 次，不再循环重试。总控已写入 20 项既有证据分类与最小缺项，不能冒称独立终局报告。已有完整复验实际 21 分 43 秒通过，并非持续测试了 24 小时。本轮仅文档更新，无业务测试/新容器/候选整改，冻结标签不变，不进入 M3。详见[报告第 6 节](docs/tasks/GridCrew_M2_独立验收报告.md#6-本轮明确结果当前候选不能签署通过)。下方保留历史时点状态。

2026-10-01 S8 再次接续：用户明确要求继续并完成独立验收/正式收口，推进授权已收到。安全只读核对冻结候选及独立 checkout 未变、原门禁 JSON 和 40 份日志 SHA 一致、专属支持目标资源 0；没有重跑业务或新增容器。现有独立代理仍是先前工具安全限制导致的错误状态，未重试/换代理绕过。M2-13 权限补证及最终独立判定仍缺，S8/M2-20 未通过；正式收口须独立验证能力恢复并实际通过必需项，重复授权不能替代。详见[S8 报告第 5 节](docs/tasks/GridCrew_M2_独立验收报告.md)。以下记录保留各时点结论。

2026-10-01 S8 最新接续：用户已明确授权 S8 及无实施历史的独立子代理。冻结候选 `f760b29495c85ced3139e5da41c81c38d8ba1738` 的新克隆/空卷完整统一复验实际退出 0，1302.988 秒，624 Python/19 前端、118 真实集成及三类恢复通过；私有验证 tree 与候选相同。独立组织/空间逐路径权限补证尚未完成，计划创建范围存在待判定源码疑点、无真实绕权实证，代理连续两回合被工具风控中断。总控只读收尾确认本轮资源 0，原 52 容器/61 卷/13 网络身份、挂接和状态未变（仅规范化一个 Mounts 列表顺序）；无产品/测试/锁/部署修改。仅保存进度提交，S8/M2-20 未通过，M2 未正式收口，不进入 M3。详见[S8 过程报告](docs/tasks/GridCrew_M2_独立验收报告.md)与[进度引用](docs/tasks/evidence/m2_s8_progress_references.json)。下方均为此前阶段的历史状态，不覆盖本段。

2026-10-01 S7 最终合取：私有精确快照 `7c7b08c350bb4fe106ba93b62870aa864e2bf5fb` 的全新克隆/frozen安装与统一入口实际exit0；624 Python软件、19 TS/前端、26平台+70执行+19浏览器宿主+3恢复集成、10必需不同浏览器spec均通过，0skip/0unexpected/0flaky。实际源Task/History/成果字节、双用户补参/重审/取消、计划与三类恢复一致；5原Task恢复0丢失/重复，业务阶段42.103477秒。最初52容器/61卷/13网络创建前与精确清理后逐项相等，新项目资源剩余0；旧资源未动，私有介质留存S8。主实现/测试/锁/部署与已验证快照一致，随后仅补报告/证据/文档状态并检查，随一个S7阶段提交冻结 `refs/tags/codex/m2-s7-candidate-20261001`。见[执行报告](docs/tasks/GridCrew_M2_执行与验收报告.md)和[最终引用](docs/tasks/evidence/m2_s7_final_gate_references.json)。远程CI未运行（没有remote）；M2-20/S8未执行，M2未正式验收，不进入M3。以下为各时点历史记录，不能覆盖本段最终实施状态。

2026-10-01 S7 产品补正：原浏览器取消用例暴露页面仅显示 `validated` 最后持久化状态、缺实时审批等待阶段。已在既有受 Task/read 与 execution:read 授权的执行链接口补只读 Temporal Query，锁定原 namespace/current Run/代际，展示实时来源/时间并与持久化投影分开；不可用明确显示、不改状态、不用 Query sequence 授权命令、未改 Workflow History/patch。API单测50、Web单测16、mypy316、Ruff405、生成契约/前端lint/types通过。原双用例逐次暴露并修正专属API地址缺失、旧S3夹具未注册 lifecycle Activity（原生 NotFoundError）、SSO重登录等待不存在的用户名框，失败均保留。最新真实双用户退回补充→追加输入→第二轮审批及原Task取消/刷新/新OIDC会话重登录 **2 passed/0 skip/0 unexpected（58.32秒，明确排除15项）**，后台父子原History/严格Replay、SQL单次命令/回执、字节/Evidence一致；复用同一原测试栈、新Docker资源0。不是新克隆或S7完整门禁，详见[补参与取消引用](docs/tasks/evidence/m2_s7_commands_probe_references.json)。第四次统一入口官方依赖准备50.408秒真实失败、后续独立SDK诊断成功不覆盖原失败；最终新克隆/恢复/资源合取仍需执行。

最新统一实跑原前置保护通过，但工程601 Python通过/1失败：首个审批时间跳跃测试的官方SDK服务下载请求失败（实际连接等待），后续下载成功不消除首个失败。质量命令exit1、应用构建/集成/恢复未开始、新Docker资源0；失败/私有日志SHA已落盘。官方端点随后只读恢复HTTP200；已将官方依赖下载/真实启动检查前置并有明确120秒期限，不重试测试、不用开发机缓存或更换版本。下一步在纠正后的全新克隆复验，S7未通过/未提交，候选null，S8/M3不执行。

S7专属前置接续保护已接入统一入口，原失败命令/私有日志、锁定迁移/Compose、7服务归属/健康、全局原资源逐项不变均实际复核；只读业务库56表为空、Temporal Workflow/Schedule均0。保留原创建前52容器/61卷/13网络基线，不用当前59/63/14覆盖；复用同一前置源、不重写原配置，仍必须重新克隆/安装/完整验证。针对软件64项通过（首次默认沙箱12项回环绑定拒绝已披露，授权后复跑），全mypy312源通过；真实当前构建/后续集成恢复仍未通过，S7未提交、候选null，S8/M3不执行。

第二次超时后已修正“当前镜像先构建、再创建基础服务、再迁移/启动”的顺序，并为锁定uv依赖添加BuildKit缓存挂载；45项针对软件/完整mypy310源通过，但尚未真实构建，不把此前新克隆584项当这些后续改动的通过证据。保留的本次唯一前置源仍需安全接续入口与空业务事实检查，再执行当前全流程。S7仍未通过/未提交，候选null，S8/M3不执行。

第二次统一新克隆工程check实际通过584 Python/16前端、310源类型及完整安全/许可证/资料门禁；源支持环境初始化通过，但应用构建的Linux锁定依赖下载达到15分钟上限，真实流程退出1。业务集成/恢复尚未开始，S7未通过/未提交、候选null。当前只保留一个专属7容器/2卷/1网络前置源，严格健康/零重启复核通过，构建/验证进程均终态且无遗留，原52/61/13资源逐项未变。已归档真实构建日志及失败，不自动另建项目；下一步处理构建及严格复用该原前置源。详情见[统一入口引用](docs/tasks/evidence/m2_s7_unified_probe_references.json)和实施计划第14节，较早“流程即将实跑”仅为历史时点。

统一入口首次新克隆实跑已完成锁定安装，随后在建容器前被完整mypy的既有dispatcher测试句柄泛型推断错误拒绝；已补显式类型，当前完整mypy310源通过。第一次实跑新增容器/卷/网络0，实际创建前/失败后全局52/61/13资源精确一致；不称S7成功。原回执/失败和修复见[统一入口引用](docs/tasks/evidence/m2_s7_unified_probe_references.json)，纠正后完整流程待实跑。

2026-09-30 S7 统一入口最新实施：`scripts/gridcrew.py verify-m2` 已接入真实源/三类恢复/两类恢复后浏览器/完整资源核对编排；新增原5Task/Run恢复后读取、4成果字节hash和原补偿成果不可下载/Evidence检查。为遵守“门禁后才阶段提交”，只在私有仓库记录精确工作树快照，再独立新克隆/frozen安装，主HEAD/index不改、私有验证提交不是冻结候选。38项针对软件护栏、mypy9源、前端lint/typecheck通过；完整统一流程即将实跑，尚无全流程通过结论。M1/S6原项目限制与权限不放宽，失败保留专属资源、成功才精确清理。本轮不提交S7、不冻结候选、不执行S8/M3；较早“入口未接入”记录保留为历史，当前剩余是实际新克隆全门禁及报告/20项证据收口。

2026-09-30 S7 旧版本兼容最新：纠正外层History JSON漏检base64 patch的错误证明，追加S4精确源码三路径/四份真实历史；内部参数省略为空的新增字段，保留非空序列。原失败和隔离缺陷保留，专属新库复验旧历史/交付/补偿/跨build/续Run20项零例外通过。最终当前完整工程check exit0：551非集成Python（118明确排除）、16 TS/前端、契约、格式/类型、535源安全、380 Node/69 Python许可证及严格资料基线通过；修复现有test/check的插件加载入口。只复用原18容器/2卷/1网络，没有新增容器。完整资源盘点工具已补齐，连续两次只读一致不等于最终清理实证。统一verify-m2、新克隆、完整恢复/恢复后浏览器、20项报告仍未完成，候选null、S7未提交。详见[新兼容引用](docs/tasks/evidence/m2_s7_legacy_probe_references.json)及实施计划第14节；下述接续中/旧归档方案仅代表较早时点。S8/M3不执行。

[M2：Temporal 可靠执行内核正式任务书](docs/tasks/GridCrew_M2_Temporal可靠执行内核正式任务书.md) V1.0 与[阶段拆分与验收标准](docs/tasks/GridCrew_M2_阶段拆分与验收标准.md)已编制：S0—S7 实施、S8 独立验收，共 20 项正式验收门禁。覆盖三类 Workflow、可靠命令、补参/审批、Schedule、取消/补偿、投影、历史兼容与包含 Temporal 的恢复演练。

M2-D01 已由用户明确批准并记入 [ADR-012](docs/architecture/adr/ADR-012-m2-minimal-executable-release.md)。S0 `e4a9358`、S1 `2ee3b56`、S2 `1f384f3`、S3 `822dbff`、S4 `1094834`、S5 `701b19b`、S6 `614c130` 已分别通过阶段门禁并提交；S7 实施中、未通过最终门禁。详细修改、失败/修复、验证证据和剩余问题见 [M2 实施计划](docs/tasks/GridCrew_M2_实施计划.md)第 12—14 节。S7 后必须冻结候选并停止，S8 独立验收另行执行，不进入 M3；当前不能宣称 M2 正式验收通过。

2026-09-30 S7 最新接续：当前 HEAD `614c130`，候选未冻结。验收结果护栏40项与全仓非集成Python509项通过；原有身份及观测容器占用8081/默认追踪端口，S7新项目改用独立动态身份/观测端口。新 UUID 项目的只读资源/端口预检与 Compose 配置解析通过，未创建容器或卷，临时配置已移除。发现网页缺正式任务发起/执行链/取消/交付核验入口，已新增真实 API 驱动的 `TaskExecution` 产品界面并接入平台页；项目锁定Node/pnpm下全仓TS/契约/前端门禁通过（16项测试），Ruff/mypy/安全/许可证/严格资料基线通过，但尚无此界面的真实浏览器结论。统一 `verify-m2`、全新克隆/空卷、M0/M1/M2 全量集成与真实浏览器、恢复后浏览器、20项证据索引和报告均未完成；这些软件检查不代表 S7 总门禁通过。最新决策、命令、失败与剩余见实施计划第14节。下文较早的 S6“待提交”“未进入 S7”仅为当时历史状态。

2026-09-30 S7 网页子门禁补记（替代上段“尚无真实浏览器结论”，不替代最终验收）：同一专属空卷项目真实OIDC浏览器创建文件任务与完成后下载/Evidence闭环通过，Python集成1项、嵌套Playwright2项均0 skip/0 unexpected；实际Temporal关闭History/严格Replay、SQL交付和S3输出字节一致。先前Docker Hub同摘要镜像拉取TLS超时未建容器；首轮网页下拉框超时因夹具仅赋空间角色、快照读取需组织角色，修正验收夹具而未放宽产品权限。健康原项目复用后通过并精确清理该项目容器/卷/网络为0；失败、修正、运行摘要和源码SHA见[网页子门禁引用](docs/tasks/evidence/m2_s7_browser_probe_references.json)。统一 `verify-m2`、全新克隆/空卷、全部M0/M1/M2/恢复后浏览器及20项报告仍未完成，S7未提交/未冻结，S8/M3不执行。

2026-09-30 S7 源编排最新：在同一个新专属 `gridcrew-m2-verify-407d65e3bbc1` 实跑，平台集成26项/真实平台浏览器3项、M0烟雾与Worker恢复通过；M2逐文件00—16共53项通过。Trace首轮在浏览器报告解析处失败、后续3项未执行；隔离JSON与严格零重试结果读取修正后Trace原文件5项通过。仅复用本源，余下Worker及三文件真实浏览器接续中；18容器/2卷/1网络保留。真实ServiceIdentity/迁移临时库/原历史Replay/OTel进程隔离只修验收工具与夹具，未放宽产品权限/断言或改变架构。结果/编排软件30项、Ruff/格式/mypy302源通过；失败、SHA、资源边界见[源子门禁引用](docs/tasks/evidence/m2_s7_source_probe_references.json)与实施计划第14节。此次子门禁无全局创建前资源快照，不能当最终资源不变证明。统一入口、全新克隆/完整恢复及恢复后浏览器、20项报告仍未完成，S7未提交/未冻结，S8/M3不执行。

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
