# GridCrew M3 架构设计准备

2026-10-12正式设计冻结：用户已批准[阶段门禁澄清](../tasks/GridCrew_M3_S0_设计冻结与运行门禁澄清提案.md)，本文当前设计及参数纳入[S0冻结清单](../tasks/evidence/m3_s0_design_freeze_20261012.json)。设计允许进入S1—S2；实际鉴权/账本在S3、来源Fixture在S4、运行Dataset/Suite及完整三轮在S5验证。未验证能力保持未就绪，历史日期说明按原时点解释。无新增架构偏离或Accepted ADR变更。

版本：V0.1；日期：2026-10-02；2026-10-05 补记：S0 未正式冻结，仅获批有限纯软件已实现。

依据：[M3 正式任务书 V1.2](../tasks/GridCrew_M3_数字员工装配与Agent运行时正式任务书.md)、[实施计划](../tasks/GridCrew_M3_实施计划.md)、ADR-001—009/011/012。S0 准备及§3.1有限软件例外已分别授权。M2 未正式收口，M3-01 未通过；S1—S8 整阶段未通过，执行接入不启动。本文细化既有架构，无新增 Accepted ADR。纯软件映射见[执行记录](../tasks/GridCrew_M3_有限并行软件执行记录.md)，下列输入差异为2026-10-02历史快照。

## 1. 输入基线与实际缺口

本轮输入 HEAD 为 `0895be60943ec3435a8d15bc82a586033eaba6ae`；工作区初始干净。M2 注释标签 peel 为 `f760b29495c85ced3139e5da41c81c38d8ba1738`，tree 为 `7ecba391d9878e6c61de931a25b52877fa3f0289`。HEAD 相对候选的 apps/packages/workers/migrations/infra/scripts/tests/两锁文件差异为空。这是准备参考，不能替代未来 M2 正式收口提交。M2 若整改，S0 必须重新做差异和接口核对。

| 已核对的现有代码                                                    | 事实与 M3 增量位置                                                                                                |
| ------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------- |
| `gridcrew_domain/execution.py`、`gridcrew_application/execution.py` | Release 只接受 acceptance_import；同一解析端口增加明确用途检查，保留旧摘要算法和导入守卫                          |
| `0010_m2_employee_releases_tasks.py`                                | 来源 CHECK 和不可变触发器；新迁移扩展来源，绝不原地修改旧快照                                                     |
| `0003_m1_access_governance.py`                                      | `ck_digital_employees_no_m1_release` 仍限制 active_release_id 为空；S1 准备同员工关联约束，S5 才允许正式激活      |
| `gridcrew_application/tasks.py`                                     | 当前创建只支持固定文件 Artifact 输入与内置 Workflow；保留 v1 输入，通过有版本契约增加 Agent 任务输入              |
| `workers/agent/.../main.py`                                         | 只注册确定性 Workflow；另一个有界认知 Activity poller，不能把模型调用放进 Workflow                                |
| `workers/tool/.../main.py`                                          | 控制 Activity；外部 Tool Gateway 使用独立队列和并发额度，防止占满审批/补参控制槽                                  |
| `tests/architecture/test_import_boundaries.py`                      | 目前所有核心包禁 LangGraph；S4 仅对 agent_runtime 明确允许，继续禁止 domain/application/temporal_workflows 依赖它 |

现有 Gateway/Registry/评测不是可用能力；本设计不把规划端口当实现。M2 的权限缺证和计划范围疑点继续留在其原验收报告，不在本次代跑或代签。

## 2. 模块与权威

| 模块                                  | 拟增量职责                                                              | 不承担的权威                            |
| ------------------------------------- | ----------------------------------------------------------------------- | --------------------------------------- |
| domain / contracts / application      | 版本、草稿、资格、权限、预算与发布用例；Pydantic/OpenAPI 单一契约源     | 供应商 SDK、网络 I/O、执行调度          |
| agent_runtime                         | LangGraph 有界 StateGraph；理解、路由、计划、补参、解释；只调用网关端口 | Task 终态、人工等待、审批批准、计时重跑 |
| model_gateway                         | 适配、路由、结构化校验、预算与回执；适配器独立于领域                    | Task 推进或审批                         |
| skill_sdk / tool_gateway / connectors | 可信注册绑定、能力执行、逐次授权与真实协议回执                          | 任意代码、URL、SQL 解释执行             |
| temporal_workflows                    | 现有任务内核增量分支、评测与发布编排，确定性等待/重试/取消/恢复         | 直接模型/HTTP/DB/文件访问               |
| persistence / object_store            | 事实、追加回执、投影、依赖/资料/评测文件、Artifact/Evidence             | 扫表决定业务下一步                      |

新包名称承接开发计划第 4 节，首期仍为模块化 API 和既有三类业务 Worker，Gateway 是逻辑模块，不默认新增微服务、Redis、向量库或 LangGraph Server。event publisher/dispatcher 继续只投递已确定事件/命令，不新增“评测调度器”。所有事件复用 Event Envelope，业务事实/Audit/Outbox 同事务写入。

## 3. 执行链与队列提案

```text
八步草稿 -> 同一 EmployeeRelease 不可变候选
  -> Temporal EvaluationWorkflow -> 隔离 Task/Agent/Skill -> 三轮真实结果
  -> Temporal EmployeePublicationWorkflow -> 门禁重验 -> 发布事实/激活事务
  -> 原 TaskService/dispatch -> DigitalEmployeeTaskWorkflow
       -> 认知 Activity -> Model Gateway -> 结构化决策
       -> 控制 Activity 校验 -> 补参/审批/Skill Activity
       -> Tool Gateway -> Connector -> 真回执
       -> Artifact Worker -> 成果/Evidence -> 原投影/终态对账
```

新增 EvaluationWorkflow / EmployeePublicationWorkflow 是同一个 Temporal 内核内的技术流程；运行状态仅为原生执行投影，数据库不维护可以自行推进的发布状态机。人类业务执行仍使用已有 Task 与审批内核；评测 Task 标记用途并以隔离身份运行，不能从 evaluation 提升为 formal。

| 队列                              | Worker / 类型       | 提案限制                                                                        |
| --------------------------------- | ------------------- | ------------------------------------------------------------------------------- |
| `gridcrew.execution.workflow.v1`  | Agent / Workflow    | 保留旧三类 Workflow；新增技术 Workflow；不注册网络 Activity 到此 poller         |
| `gridcrew.execution.cognition.v1` | Agent / Activity    | 最多 2 个并发；异步 HTTP；LangGraph 单次认知步骤；不持久 interrupt/checkpointer |
| `gridcrew.execution.control.v1`   | Tool / Activity     | 保留 M2 注册与独立槽位，不被外部请求占满                                        |
| `gridcrew.execution.tool.v1`      | Tool / Activity     | 最多 4 个并发，写入最多 1 个；内部 Skill 编排只通过网关访问外部                 |
| `gridcrew.execution.artifact.v1`  | Artifact / Activity | 复用字节读取、核验、成果与证据存储                                              |

并发和时限是待可用主备模型实测确认的设计值，见[运行契约](M3_RUNTIME_CONTRACTS.md)。Workflow/认知 Activity 采用各自 Worker 实例和槽位，认知阻塞不得影响 Workflow poller；启动/探针/优雅关闭复用既有 Worker lifecycle。若实测须拆进程，仍限于 Agent Worker 类别，记录理由，不默认扩为业务服务。

## 4. 候选、发布资格与激活

Release 只有一份正文、一套版本序号和 checksum。M2 acceptance_import 永久保留来源；M3 新建 assembly 来源，不改名旧版本。沙箱与正式资格从服务端用途、来源、撤销、评测/发布事实及范围共同解析；任何单个 status、active_release_id 或前端“通过”都不足以获得正式执行资格。具体约束见[数据模型](M3_DATA_MODEL.md)。

候选依赖冻结之后才允许真实评测。候选正文不得晋级时改写；发布追加事实，既有 checksum 不变。默认版本是员工级建议指针；每个 workspace 的显式 activation 才是新 Task 的版本选择权威。选择和 Task 写入共享数据库事务/锁；禁止先读“最新版”再异步创建 Task。

已建立的 Task / Schedule 继续锁原 Release。停用/撤销/权限收紧会阻断下一实际调用，并交回 Temporal 等待/接管；不得重绑到新版本。显式修改未来 Schedule 版本必须重新授权、审计并走既有修订协议，不能随默认版本漂移。

## 5. 八步与最小产品界面

1. 模板：选择有版本和职责的模板；不授予 AccessRole。
2. 身份：保存真实员工/岗位/组织/责任人；不同于草稿身份。
3. 职责：保存可接任务、禁区、升级路径与 Prompt 版本。
4. 能力：解析 Skill/Workflow 版本及真实受信实现。
5. 资料/工具：知识快照、DataScope、Connector 环境引用；凭据不可在普通文本输入。
6. 治理：自治、风险、权限子集、预算；授予者本身须有资格。
7. 沙箱：候选摘要、真实轮次/失败/门禁；S3—S5 未就绪时服务端拒绝启动对应动作。
8. 发布：发布/入职/空间激活分开显示真实回执；202 只表示命令已持久化。

所有步骤 CAS 保存/续编；冲突返回当前修订提示，不能覆盖他人的修改。花名册/详情显示草稿、候选、评测、正式版本、空间激活事实。最小页面承接 V3.1 员工配置页签，M4 频道、消息与任务中心六页签不进入 M3。

## 6. 数据、权限、恢复和观测

采用[逐路径权限矩阵](M3_API_PERMISSION_MATRIX.md)，创建动作先解析真实目标组织/空间再授权，并核对每个关联资源；资源 ID 尚不存在不能变成范围通行证。实时调用采用“发起者仍有效 + 员工/沙箱主体 + Release 能力 + 当前范围策略”交集，不把 Worker 服务权限当员工权限。

上下文按任务/会话/知识/实时资料/记忆分区，来源内容不可信；跨任务记忆写入关闭。每次读和外发重新检查权限/隐私，不能通过旧 Evidence 引用持续读取已撤销资料。History 仅保存引用、摘要和有界决策；原始文件/大响应存受控对象存储，日志不打印 Prompt。

故障与灾备承接 M2 四库/S3/Temporal 一致切点，新增版本、评测、调用及费用账本；恢复默认禁止模型/工具外发且 Schedule paused。Replay 不执行 Activity I/O。未知回执先查询/对账，缺幂等能力不能承诺 exactly-once，不能因为模型生成“无业务写入”而忽略重复收费。

Trace：Task/技术执行 -> AgentRun -> 决策 -> SkillRun -> ModelCall/ToolCall -> Approval -> Artifact/Evidence；各事实带 correlation/causation。metrics 仅用模型策略类别、动作类别、结果原因等有界标签，调用/租户/Task ID 放 Trace 或受控日志。

## 7. 设计决定与冻结条件

- D01：用户已委托国内模型规划，给出千问日期版主/方舟豆包备提案；账户实际双目标、凭据引用、外发/费用授权仍未落实，不调用模型。
- D02：保留当前锁定栈；LangGraph 仅有精确候选和官方资料核对，尚无完整解算/许可证/运行实证，见[运行契约](M3_RUNTIME_CONTRACTS.md)。
- D03：按任务书落实最小上下文与默认禁长期写入；客户保留/向量架构不代决。
- D04：三个岗位、60 案例计划、评分与非费用上限提案已给出；实际模型/费用/延迟配置未齐，不声称 Dataset/Suite 已正式冻结。

只有 M2 正式收口、授权范围满足、D01—D04 和依赖实证齐备，并完成当前代码重新核对后，才能把本文改为“S0 冻结”并进入 S1。重要架构偏离必须先提出 ADR；准备期间没有修改 ARCHITECTURE_BASELINE 或现有 Accepted ADR。
