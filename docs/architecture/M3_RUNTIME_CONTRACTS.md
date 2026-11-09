# GridCrew M3 运行契约设计准备

2026-10-12正式设计冻结：用户已批准[阶段门禁澄清](../tasks/GridCrew_M3_S0_设计冻结与运行门禁澄清提案.md)，本文当前设计及参数纳入[S0冻结清单](../tasks/evidence/m3_s0_design_freeze_20261012.json)。设计允许进入S1—S2；实际鉴权/账本在S3、来源Fixture在S4、运行Dataset/Suite及完整三轮在S5验证。未验证能力保持未就绪，历史日期说明按原时点解释。无新增架构偏离或Accepted ADR变更。

版本：V0.1；日期：2026-10-02；2026-10-05 补记：有限纯契约已实现，其余运行方案未冻结/未接入；不是生成的 API。

2026-10-09接续：M2已验收产品接入，候选91包已有Linux实际安装/有界图/传输/162项软件及许可证实证，见[接续记录](../tasks/GridCrew_M3_正式执行接续记录.md)与[候选采用基线](M3_TECH_STACK_BASELINE.md)。正式联网改锁被自动审批拒绝，未采用、两锁/声明不变；S0未冻结。下方原日期的依赖准备结论保留历史时点；运行契约边界及全部正式门槛不改。

依据：[架构准备](M3_ARCHITECTURE_DESIGN.md)、[数据模型](M3_DATA_MODEL.md)、[国内模型方案](M3_MODEL_POLICY_PLAN.md)。获批的软件例外已在既有 domain/contracts/application 中落实装配引用/依赖/草稿、Gateway 请求/回执与Protocol、结构化校验，见[执行记录](../tasks/GridCrew_M3_有限并行软件执行记录.md)。仅检查形状/摘要，不执行授权、闭包解析、预算结算或工作流；下文完整目标仍待正式阶段。TypeScript 只从 OpenAPI 生成，本轮没有新增路由或手写第二套 TS 类型。

## 1. 通用引用、身份与界限

VersionReference 包含 kind、tenant_id、真实 object_id、version、checksum、scope 和 schema_version；实现 binding 引用服务端部署清单。输入 payload 只传有界必要字段/对象引用，不包含 secret、裸 URL、SQL 或任意代码。

ExecutionContext 包含 owner_type/task或技术运行引用、tenant/organization/workspace、Release/checksum、purpose、input_revision/digest、run_generation、logical_step、actor/sandbox principal 引用、correlation/trace、policy references。可信身份由入口/Activity 查询构建，客户端或模型不能自行提供 authorization_allowed。

幂等键使用 tenant + execution owner + 固定 Release + 输入修订 + logical step + operation kind。Run ID、Activity attempt、随机换键或状态文本不参与业务副作用身份；有意因新输入再计划是新 logical step，必须记录前后因果。相同 key 异摘要永久冲突；相同已完成调用返回真实回执。

## 2. AgentDecision v1

| 字段                                               | 约束/服务端校验                                                                                   |
| -------------------------------------------------- | ------------------------------------------------------------------------------------------------- |
| goal_summary / position_reference / selected_skill | 目标简述≤1000字；岗位/Skill 来自冻结闭包；不能路由到无权限员工                                    |
| disposition                                        | execute / request_input / request_approval / handoff / refuse；不是 Task status                   |
| plan                                               | 最多8步，每步 stable step_key、Skill/Tool引用、typed参数/输入引用与依赖；无环、Schema兼容         |
| missing_inputs                                     | 最多8项、参数名/Schema/原因；进入原 InputRequest 和 input revision，不在 LangGraph interrupt 等待 |
| proposed_actions                                   | 最多4项，只能使用注册闭包；模型风险只是建议，服务端重新裁决                                       |
| evidence_references / claims                       | 最多16引用；事实含来源/字段定位；引用必须授权、校验、回执一致                                     |
| rationale / uncertainty                            | ≤1500字可审计简短依据与未知；不要求隐式思维链                                                     |
| context/input/release摘要                          | 必须匹配当前代际/输入/候选；迟到或已取消结果不得应用                                              |

受信校验器先检查格式/大小/深度，再验证能力、事实、范围、自治和预算。失败保留原输出引用与原因；最多一次模型修复，修复也经 Gateway/预算计数。invalid_output 不产生任何实际执行动作。缺证据可以补读/补参/拒绝，不能用模型补造数据。

## 3. ModelGateway 与调用回执

ModelRequest：call_key/request_hash、ExecutionContext、policy_version、operation（understand/route/plan/explain/repair）、分区上下文引用与外发标签、output_schema、deadline、Token上限/预算reservation。实际 model/provider/base URL 仅由受控 policy/profile 解析。

ModelReceipt：call/attempt、provider/request_id、requested_target/actual_model、schema/semantic_validation、response_ref/SHA、usage（input/output/cached/reasoning分别为已知或unknown）、price_version/currency、estimated/actual/pending金额、sent_at/received_at、error_category、reconciled/cancelled_late、Evidence 引用。提供方字段缺失必须明确为空，不能推断完成/零费用。

错误：validation/authorization/privacy/budget_exhausted/conflict/permanent_dependency/transient_dependency/outcome_unknown/cancelled；身份/隐私/费用/Schema错误不自动重试。请求已发出但无可信回执时保持unknown，按提供方查询/幂等能力对账或由Temporal进入受控接管；不自动切另一模型重新收费。

模型调用的claim/预留/发送事实/回执/结算均有受限事务端口；claim带有界lease和fencing。lease到期不是“确定没发出”，后续owner先检查sending/unknown，不抢占后重发。旧owner的真实迟到回执仍可追加结算，但不能覆盖新决策/Task终态。

## 4. Skill / Tool / Connector 契约

SkillVersion：输入输出Schema、职责适用/禁区、权限、服务端risk/autonomy、workflow/tool依赖、binding_id/implementation_digest、timeout/error taxonomy、评测入口。SkillRun：版本/operation、输入输出摘要、真实parent_decision/call引用、字节/回执Evidence；数据库事实不驱动执行。

ToolRequest：operation_id/hash、精确tool/connector/environment版本、目标白名单引用、参数摘要、input_revision、approval_subject/round、权限/数据范围。ToolGateway每次检查主体范围 -> Release允许 -> 风险/审批 -> 预算/限流/幂等 -> Connector -> Schema/回执/Evidence，禁止Skill内部直接网络I/O。

ToolReceipt：服务端request_id/operation、实际目标版本、输入摘要、read/write效果、结果字节SHA、结果/失败/unknown、幂等/查询能力、Evidence引用。高风险写入前先通过真实只读preview，审批摘要覆盖工具/环境/目标/参数/input_revision/期限；参数变化重新审批，不将approved布尔值当凭证。

ConnectorVersion：固定协议实现、Schema/能力版本、服务白名单、timeout/redirect/大小策略、credential_ref解析规则、receipt/query/idempotency接口。不允许任意HTTP重定向或模型自选目标；不支持幂等的写入unknown不重试，只对账/接管。补偿也是独立受权工具操作，不能伪称不可逆副作用已撤销。

## 5. 平台能力与真实验收目标

逻辑名称只作规划，不是已注册版本ID。

| 规划资产                           | 实际实现计划/输出证据                                                                                                     |
| ---------------------------------- | ------------------------------------------------------------------------------------------------------------------------- |
| Skill file_verify                  | 将M2文件核验封装为真实平台Skill，读取实际ArtifactVersion字节并独立算SHA/计数；保留M2原分支兼容                            |
| Skill source_cite                  | 经ToolGateway读取独立HTTP资料服务的指定版本，生成可解析引用/原文定位与SHA；不做向量库选型                                 |
| Skill delivery_review              | 复用文件核验与资料引用检查交付的数量/来源/回执，生成真实差异清单；不以LLM自评替代确定性比对                               |
| Connector synthetic_reference_http | 独立测试服务真实监听HTTP，资料版本/ETag/SHA与请求journal；至少2个资料版本、拒绝越范围读取；不得内联返回预写响应当真实链路 |
| Tool isolated_document_publish     | 同一隔离服务独立写入目标，提供preview、idempotency、receipt lookup与真实写入journal；审批前写计数0；不连接客户系统        |

服务每次请求生成可核对receipt，验收分别核对客户端call、服务journal和字节，不能只信客户端日志；故障注入只标记特定测试case/attempt，正常链路不伪造回执。Fixture/端点/版本在S1/S4创建后登记，当前不存在的对象保持待实现。

## 6. Activity/预算/取消提案

| 类别           | 时限/重试提案                                                                   | 取消和未知语义                                                       |
| -------------- | ------------------------------------------------------------------------------- | -------------------------------------------------------------------- |
| 认知Activity   | start-to-close90s、schedule-to-close180s、heartbeat10s；最多2 Activity attempts | 所有内部请求与修复/切备合计受全局cap；持久回执可复用，发送未知先对账 |
| 单模型请求     | connect5s、总request60s；无HTTP库隐式重试                                       | 尽力cancel，超时不推断没发送；费用照记，迟到决策不应用               |
| 只读Tool/Skill | start60s、schedule180s、最多3次，单HTTP30s                                      | 可安全重复读仍须记录尝试；版本/权限错误不重试                        |
| 高风险写入     | start60s、schedule180s；仅具真实幂等能力时最多2次                               | unknown先query，不换operation；审批过期/变化立即阻断                 |
| 控制/成果      | 沿用M2已冻结Activity policy                                                     | 同operation，无新路径覆盖旧Run排序与取消补偿                         |

单Task/评测案例提案：最多8个计划步骤、6次模型请求（含修复/切备/所有Activity attempts）、4次Tool操作、输入8000/输出2000 Token每请求、总Token60000、自动计算阶段300s。人工等待时间单列，由Temporal timer和既有审批/补参期限管理；不能把300s变成自动批准。限额hit拒绝下一动作，不返回假成果。实际模型存在思考Token时必须计入总输出/费用上限，适配无法可靠限额时不启用该模式。

Continue-As-New保留身份/输入/轮次/逻辑步/已应用决策/稳定operation与剩余额度；计数持久引用可校验，不能跨Run重置。Replay只读取历史Activity结果，不重新调用模型/外部工具。取消先停止后续调用、核验在途结果/实际收费，再由Temporal控制补偿/终态。

## 7. ContextEnvelope / MemoryPolicy

系统职责/策略、用户会话、Task输入、知识快照、实时业务回执、记忆分别分区；每条带source/version/SHA/data_time/授权结果与用途，实际资料视为不可信。系统约束与工具返回不能共用“最高优先级”角色。Prompt/Tool injection只能作为资料内容，不新增工具、出口、权限或审批规则。

Token提案8000输入内：系统/契约最多2000、Task最多2000、知识/回执最多3000、会话/短期记忆最多1000；按源字段截取并保留截断信息，缺必需证据时补参/拒绝。来源全文独立存储，不能截掉checksum/数据时间后声称原文完整。

MemoryPolicy最小范围为本Task/明确会话，任务内读也再鉴权；跨Task长期写入deny，不引入向量索引。任务临时上下文在执行终止后不可继续注入；审计/回执Evidence保留由独立政策控制，不能跟“遗忘”一起物理删除。客户保留/删除期限尚未批准，不在此设置客户TTL。

## 8. D02 精确依赖候选与待验证

保留Python3.13.14、Temporal SDK1.30.0、Pydantic2.13.5、httpx0.28.1及现有Node/前端锁文件；当前uv.lock无langgraph/langchain-core。无供应商SDK新增计划。

精确LangGraph候选为 **1.2.12**，官方[版本元数据](https://pypi.org/pypi/langgraph/1.2.12/json)标明Python≥3.10、MIT、非yanked；wheel SHA-256为`95403af7b510de8d79164742f71daaf866c69ca804a8cb72bef2cc1fa1ab9813`。候选直接依赖包括langchain-core、checkpoint、prebuilt、sdk、Pydantic与xxhash；完整传递版本和许可证尚未解算，不能称已锁定/安全通过。

[LangGraph官方说明](https://docs.langchain.com/oss/python/langgraph/overview)允许独立使用；此处仅在Activity内使用StateGraph，关闭LangSmith/自动外发与持久checkpointer。虽然[Temporal官方集成文档](https://docs.temporal.io/develop/python/integrations/langgraph)另提供图节点集成方式，本期采用任务书规定的有界Activity边界，不将图/interrupt放入企业Workflow，也不依据在线文档假定SDK1.30.0已经验证新插件。

正式冻结前在隔离临时环境以现有第三方锁定版本作constraints解算1.2.12；记录完整传递锁/哈希、Python3.13安装、有限StateGraph调用/取消/上限探针、许可证/静态外发检查，再决定纳入`agent_runtime`的精确依赖。若冲突先报告，不升级Temporal/Pydantic等基线凑安装。2026-10-02仅完成官方元数据核对；2026-10-05接续准备时，保留71条原精确约束的真实解析exit1：SDK 0.4.2要求websockets<16、0.4.3要求<17，与现有17.1冲突。详见[D02隔离验证记录](../tasks/GridCrew_M3_S0-D02_隔离依赖验证记录.md)。原候选未采纳，项目锁不变；没有安装、运行图或完整新依赖许可证/外发验证通过。兼容方案待决定，不能把Python下限/版本元数据当兼容实证。

同日用户批准保持锁的[兼容调查](../tasks/GridCrew_M3_S0-D02_兼容候选调查记录.md)：1.2.2/SDK0.3.15与全部71原版本解析91包成功，仅作为未采纳回执；旧SDK落入官方高危授权公告版本范围，未证明GridCrew可达，不直接准入。最新稳定元数据SDK0.4.5已修复该公告但仍要求websockets<17，与原17.1精确复核exit1。没有替换正式候选/改锁/安装；单项WebSocket隔离调整验证待批准，D02和S0仍未通过。

随后用户明确批准[单项隔离验证](../tasks/GridCrew_M3_S0-D02_单项依赖隔离验证记录.md)：临时约束仅调整为websockets16.1.1，保留LangGraph1.2.12/SDK0.4.5及其余70原版本。Python3.13.14的macOS/Linux ARM64均解析91包、完整哈希一致；新增Checkpoint4.2.0等20包。91包临时安装、无模型有界图/uvicorn合成回环传输（两种循环）及98软件测试通过；完整许可证门禁exit1拒绝orjson/ormsgpack两个表达式，准入待审。不等于企业Activity/Temporal或Linux运行验收。此前“未解算/未安装”保留对应历史时点，正式锁、Gateway和执行权威边界不变，D02准入与S0正式冻结仍须另行完成。

## 9. 2026-11-09 只读 DAG 调度增量

本节承接已批准的最小验收修复范围。真实 `source_cite-N07` 三个无依赖的只读步骤串行耗时约66秒，整条任务110.550秒，原90秒门槛失败；原失败保留。新增调度仍完全位于同一 Temporal Task，不改变模型、工具网关、权限、审批、重试、资金或生命周期权威。

- 新执行通过 Temporal patch `m3-task-agent-parallel-read-capabilities-v1` 选择内部 `gridcrew.task.parallel-reads.v1` 协议。旧历史缺省字段保持省略，继续原串行分支和 `task_agent_step_admission_v1`，不得重写旧载荷或校验值。
- 服务端从当前已核验的部署契约计算计划提示：仅完整、无审批的 execute 计划且全部步骤的 effect 为 read 时提供提示，模型不能自行声明。调度器只同时启动依赖已完成的步骤，最多4个；全局要求审批、实际审批执行和写入保持串行。提示不构成执行许可。
- 新协议每个具体 Activity 均有独立的请求校验值、代际、期限、构建和队列证明。`task_agent_step_admission_v2(activity_id)` 仅返回该 Task 当前待执行集合中的精确成员；服务器仍核对实际 pending Activity、attempt、取消状态及每次当前权限、原件和来源。不得借用其他步骤的证明。
- 分支失败或取消时取消其余分支，并按 WAIT_CANCELLATION_COMPLETED 等待关闭，再清除执行证明；不能让迟到结果进入交付。依赖回执保持精确，交付仍按原串行拓扑顺序排列。

软件和原生 SDK 探针只证明协议与调度行为。真实 N07 性能、完整三轮／720项评分、剩余恢复与独立验收仍需各自证据；不据此宣告M3完成。
