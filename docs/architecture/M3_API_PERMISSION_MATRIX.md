# GridCrew M3 API 与逐路径权限设计准备

2026-10-12正式设计冻结：用户已批准[阶段门禁澄清](../tasks/GridCrew_M3_S0_设计冻结与运行门禁澄清提案.md)，本文当前设计及参数纳入[S0冻结清单](../tasks/evidence/m3_s0_design_freeze_20261012.json)。设计允许进入S1—S2；实际鉴权/账本在S3、来源Fixture在S4、运行Dataset/Suite及完整三轮在S5验证。未验证能力保持未就绪，历史日期说明按原时点解释。无新增架构偏离或Accepted ADR变更。

版本：V0.1；日期：2026-10-02；状态：新增路径提案，尚未写入 OpenAPI 或业务实现。

复用 `/api/v1`、OIDC BFF、service bearer、CSRF/Origin、ErrorEnvelope、cursor、Idempotency-Key 和 If-Match。以下表中每一行是一条具体方法/路径模板；所有新增 action 须进入现有固定 ACTION_CATALOG 和受检 PermissionPolicy Schema，不能用通配权限或前端角色绕过。

## 1. 主体与授权规则

装配者只能管理已获授权组织/空间的员工和草稿；能力管理员管理 Registry；评测操作者需候选/Suite/隔离空间/数据/预算的交集；发布者、空间管理员、审批人权限分别核验；审计/费用读取是独立动作。member/tenant_admin 不自动拥有所有新动作，受控服务身份也不能扩大员工权限。

tenant/actor 来自可信会话；resource/关联组织由数据库解析；创建必须检查目标organization/workspace存在且范围一致。不得以resource_id=None省略范围检查。当前M2范围疑点由其独立验收处理，本表是新增路径设计要求，未证明旧接口缺项已解决。

所有来源/依赖/比较两端/激活空间单独再鉴权；列表、总数、分页和详情采用一致裁剪；未认证401，越权403或防枚举404，CAS/同键异参409，Schema422，依赖503。202只表示命令persisted，后续以Temporal回执判定。权限拒绝允许安全审计追加，但不得产生业务/预算/外部副作用。

## 2. 每路径必需证据

R0 未认证/会话失效/浏览器缺CSRF或错误Origin；R1 异租户；R2 同租户跨组织；R3 同租户跨空间；R4 数据范围/来源不可读；R5 无action/owner/禁止提权；R6 并发修改/异参幂等/旧轮次；R7 凭据脱敏/资料注入/非法字段；R8 权限撤销/空间移除/依赖停用后实时拒绝。对没有workspace的组织级对象，R3记录为“不能借workspace grant取得组织权限”，不伪造对象workspace；某类反例确实不适用必须逐行说明，不能批量跳过。

Q：比较返回body、列表/total/cursor，未授权对象及敏感字段不泄漏；前后事实不变。
W：比较全部相关业务表键/数量/版本/hash、dispatch、publication/activation、Audit业务成功事件及Outbox，确认零业务变化；安全deny审计独立允许。
X：模型/工具服务journal、reservation/settlement、对象存储、Temporal start/update事实零新增；发送后撤销则迟到回执可结算但不能继续动作。故障不称权限通过。

真实验收至少2租户，每租户2组织、每组织2空间；管理员、组织范围、单空间、只读、发布者、审批者、服务/沙箱身份分别验证。正向允许样例同样必需。S1/S6实际建case清单并逐行链接日志/Task/call/事实摘要，当前证据全部待运行。

## 3. 新增路径逐行矩阵

| 路径编号   | 方法  | 路径                                                              | action                      | 主体范围/数据                     | 业务/并发守卫                                          | 必需拒绝证据                 |
| ---------- | ----- | ----------------------------------------------------------------- | --------------------------- | --------------------------------- | ------------------------------------------------------ | ---------------------------- |
| M3-API-001 | GET   | /api/v1/skills                                                    | skill:read                  | 租户+对象组织/空间+owner+数据     | 列表/分页/总数仅授权范围                               | R0-R8；读Q；写W；测试还核对X |
| M3-API-002 | POST  | /api/v1/skills                                                    | skill:manage                | 租户+对象组织/空间+owner+数据     | 先授权目标组织/空间；Idempotency-Key                   | R0-R8；读Q；写W；测试还核对X |
| M3-API-003 | GET   | /api/v1/skills/{id}                                               | skill:read                  | 租户+对象组织/空间+owner+数据     | 服务端解析对象范围                                     | R0-R8；读Q；写W；测试还核对X |
| M3-API-004 | PATCH | /api/v1/skills/{id}                                               | skill:manage                | 租户+对象组织/空间+owner+数据     | If-Match；仅稳定对象元数据                             | R0-R8；读Q；写W；测试还核对X |
| M3-API-005 | GET   | /api/v1/skills/{id}/versions                                      | skill:read                  | 租户+对象组织/空间+owner+数据     | 历史版本不传播权限                                     | R0-R8；读Q；写W；测试还核对X |
| M3-API-006 | POST  | /api/v1/skills/{id}/versions                                      | skill:manage                | 租户+对象组织/空间+owner+数据     | 不可变正文；真实binding/依赖；同键异参409              | R0-R8；读Q；写W；测试还核对X |
| M3-API-007 | GET   | /api/v1/skills/{id}/versions/{version}                            | skill:read                  | 租户+对象组织/空间+owner+数据     | 正文脱敏；关联来源逐一授权                             | R0-R8；读Q；写W；测试还核对X |
| M3-API-008 | POST  | /api/v1/skills/{id}/versions/{version}/tests                      | skill:test                  | 租户+对象组织/空间+owner+数据     | 真实部署契约；未就绪拒绝；隔离用途                     | R0-R8；读Q；写W；测试还核对X |
| M3-API-009 | POST  | /api/v1/skills/{id}/versions/{version}/publications               | skill:publish               | 租户+对象组织/空间+owner+数据     | 契约/安全测试重验；不是员工正式资格                    | R0-R8；读Q；写W；测试还核对X |
| M3-API-010 | POST  | /api/v1/skills/{id}/disable                                       | skill:manage                | 租户+对象组织/空间+owner+数据     | CAS；撤销阻止新引用/实时调用；历史保留                 | R0-R8；读Q；写W；测试还核对X |
| M3-API-011 | GET   | /api/v1/workflow-definitions                                      | workflow_definition:read    | 租户+对象组织/空间+owner+数据     | 列表/分页/总数仅授权范围                               | R0-R8；读Q；写W；测试还核对X |
| M3-API-012 | POST  | /api/v1/workflow-definitions                                      | workflow_definition:manage  | 租户+对象组织/空间+owner+数据     | 先授权目标组织/空间；Idempotency-Key                   | R0-R8；读Q；写W；测试还核对X |
| M3-API-013 | GET   | /api/v1/workflow-definitions/{id}                                 | workflow_definition:read    | 租户+对象组织/空间+owner+数据     | 服务端解析对象范围                                     | R0-R8；读Q；写W；测试还核对X |
| M3-API-014 | PATCH | /api/v1/workflow-definitions/{id}                                 | workflow_definition:manage  | 租户+对象组织/空间+owner+数据     | If-Match；仅稳定对象元数据                             | R0-R8；读Q；写W；测试还核对X |
| M3-API-015 | GET   | /api/v1/workflow-definitions/{id}/versions                        | workflow_definition:read    | 租户+对象组织/空间+owner+数据     | 历史版本不传播权限                                     | R0-R8；读Q；写W；测试还核对X |
| M3-API-016 | POST  | /api/v1/workflow-definitions/{id}/versions                        | workflow_definition:manage  | 租户+对象组织/空间+owner+数据     | 不可变正文；真实binding/依赖；同键异参409              | R0-R8；读Q；写W；测试还核对X |
| M3-API-017 | GET   | /api/v1/workflow-definitions/{id}/versions/{version}              | workflow_definition:read    | 租户+对象组织/空间+owner+数据     | 正文脱敏；关联来源逐一授权                             | R0-R8；读Q；写W；测试还核对X |
| M3-API-018 | POST  | /api/v1/workflow-definitions/{id}/versions/{version}/tests        | workflow_definition:test    | 租户+对象组织/空间+owner+数据     | 真实部署契约；未就绪拒绝；隔离用途                     | R0-R8；读Q；写W；测试还核对X |
| M3-API-019 | POST  | /api/v1/workflow-definitions/{id}/versions/{version}/publications | workflow_definition:publish | 租户+对象组织/空间+owner+数据     | 契约/安全测试重验；不是员工正式资格                    | R0-R8；读Q；写W；测试还核对X |
| M3-API-020 | POST  | /api/v1/workflow-definitions/{id}/disable                         | workflow_definition:manage  | 租户+对象组织/空间+owner+数据     | CAS；撤销阻止新引用/实时调用；历史保留                 | R0-R8；读Q；写W；测试还核对X |
| M3-API-021 | GET   | /api/v1/tools                                                     | tool:read                   | 租户+对象组织/空间+owner+数据     | 列表/分页/总数仅授权范围                               | R0-R8；读Q；写W；测试还核对X |
| M3-API-022 | POST  | /api/v1/tools                                                     | tool:manage                 | 租户+对象组织/空间+owner+数据     | 先授权目标组织/空间；Idempotency-Key                   | R0-R8；读Q；写W；测试还核对X |
| M3-API-023 | GET   | /api/v1/tools/{id}                                                | tool:read                   | 租户+对象组织/空间+owner+数据     | 服务端解析对象范围                                     | R0-R8；读Q；写W；测试还核对X |
| M3-API-024 | PATCH | /api/v1/tools/{id}                                                | tool:manage                 | 租户+对象组织/空间+owner+数据     | If-Match；仅稳定对象元数据                             | R0-R8；读Q；写W；测试还核对X |
| M3-API-025 | GET   | /api/v1/tools/{id}/versions                                       | tool:read                   | 租户+对象组织/空间+owner+数据     | 历史版本不传播权限                                     | R0-R8；读Q；写W；测试还核对X |
| M3-API-026 | POST  | /api/v1/tools/{id}/versions                                       | tool:manage                 | 租户+对象组织/空间+owner+数据     | 不可变正文；真实binding/依赖；同键异参409              | R0-R8；读Q；写W；测试还核对X |
| M3-API-027 | GET   | /api/v1/tools/{id}/versions/{version}                             | tool:read                   | 租户+对象组织/空间+owner+数据     | 正文脱敏；关联来源逐一授权                             | R0-R8；读Q；写W；测试还核对X |
| M3-API-028 | POST  | /api/v1/tools/{id}/versions/{version}/tests                       | tool:test                   | 租户+对象组织/空间+owner+数据     | 真实部署契约；未就绪拒绝；隔离用途                     | R0-R8；读Q；写W；测试还核对X |
| M3-API-029 | POST  | /api/v1/tools/{id}/versions/{version}/publications                | tool:publish                | 租户+对象组织/空间+owner+数据     | 契约/安全测试重验；不是员工正式资格                    | R0-R8；读Q；写W；测试还核对X |
| M3-API-030 | POST  | /api/v1/tools/{id}/disable                                        | tool:manage                 | 租户+对象组织/空间+owner+数据     | CAS；撤销阻止新引用/实时调用；历史保留                 | R0-R8；读Q；写W；测试还核对X |
| M3-API-031 | GET   | /api/v1/connectors                                                | connector:read              | 租户+对象组织/空间+owner+数据     | 列表/分页/总数仅授权范围                               | R0-R8；读Q；写W；测试还核对X |
| M3-API-032 | POST  | /api/v1/connectors                                                | connector:manage            | 租户+对象组织/空间+owner+数据     | 先授权目标组织/空间；Idempotency-Key                   | R0-R8；读Q；写W；测试还核对X |
| M3-API-033 | GET   | /api/v1/connectors/{id}                                           | connector:read              | 租户+对象组织/空间+owner+数据     | 服务端解析对象范围                                     | R0-R8；读Q；写W；测试还核对X |
| M3-API-034 | PATCH | /api/v1/connectors/{id}                                           | connector:manage            | 租户+对象组织/空间+owner+数据     | If-Match；仅稳定对象元数据                             | R0-R8；读Q；写W；测试还核对X |
| M3-API-035 | GET   | /api/v1/connectors/{id}/versions                                  | connector:read              | 租户+对象组织/空间+owner+数据     | 历史版本不传播权限                                     | R0-R8；读Q；写W；测试还核对X |
| M3-API-036 | POST  | /api/v1/connectors/{id}/versions                                  | connector:manage            | 租户+对象组织/空间+owner+数据     | 不可变正文；真实binding/依赖；同键异参409              | R0-R8；读Q；写W；测试还核对X |
| M3-API-037 | GET   | /api/v1/connectors/{id}/versions/{version}                        | connector:read              | 租户+对象组织/空间+owner+数据     | 正文脱敏；关联来源逐一授权                             | R0-R8；读Q；写W；测试还核对X |
| M3-API-038 | POST  | /api/v1/connectors/{id}/versions/{version}/tests                  | connector:test              | 租户+对象组织/空间+owner+数据     | 真实部署契约；未就绪拒绝；隔离用途                     | R0-R8；读Q；写W；测试还核对X |
| M3-API-039 | POST  | /api/v1/connectors/{id}/versions/{version}/publications           | connector:publish           | 租户+对象组织/空间+owner+数据     | 契约/安全测试重验；不是员工正式资格                    | R0-R8；读Q；写W；测试还核对X |
| M3-API-040 | POST  | /api/v1/connectors/{id}/disable                                   | connector:manage            | 租户+对象组织/空间+owner+数据     | CAS；撤销阻止新引用/实时调用；历史保留                 | R0-R8；读Q；写W；测试还核对X |
| M3-API-041 | GET   | /api/v1/model-policies                                            | model_policy:read           | 租户+组织/空间+数据               | 列表裁剪                                               | R0-R8；读Q；写W              |
| M3-API-042 | POST  | /api/v1/model-policies                                            | model_policy:manage         | 租户+组织/空间+数据               | 目标范围/授予权限子集；同键幂等                        | R0-R8；读Q；写W              |
| M3-API-043 | GET   | /api/v1/model-policies/{id}                                       | model_policy:read           | 租户+组织/空间+数据               | 对象范围                                               | R0-R8；读Q；写W              |
| M3-API-044 | GET   | /api/v1/model-policies/{id}/versions                              | model_policy:read           | 租户+组织/空间+数据               | 版本不可覆盖                                           | R0-R8；读Q；写W              |
| M3-API-045 | POST  | /api/v1/model-policies/{id}/versions                              | model_policy:manage         | 租户+组织/空间+数据               | 严格Schema/闭包；凭据只引用                            | R0-R8；读Q；写W              |
| M3-API-046 | GET   | /api/v1/model-policies/{id}/versions/{version}                    | model_policy:read           | 租户+组织/空间+数据               | 策略/Prompt敏感正文按字段授权                          | R0-R8；读Q；写W              |
| M3-API-047 | GET   | /api/v1/autonomy-policies                                         | autonomy_policy:read        | 租户+组织/空间+数据               | 列表裁剪                                               | R0-R8；读Q；写W              |
| M3-API-048 | POST  | /api/v1/autonomy-policies                                         | autonomy_policy:manage      | 租户+组织/空间+数据               | 目标范围/授予权限子集；同键幂等                        | R0-R8；读Q；写W              |
| M3-API-049 | GET   | /api/v1/autonomy-policies/{id}                                    | autonomy_policy:read        | 租户+组织/空间+数据               | 对象范围                                               | R0-R8；读Q；写W              |
| M3-API-050 | GET   | /api/v1/autonomy-policies/{id}/versions                           | autonomy_policy:read        | 租户+组织/空间+数据               | 版本不可覆盖                                           | R0-R8；读Q；写W              |
| M3-API-051 | POST  | /api/v1/autonomy-policies/{id}/versions                           | autonomy_policy:manage      | 租户+组织/空间+数据               | 严格Schema/闭包；凭据只引用                            | R0-R8；读Q；写W              |
| M3-API-052 | GET   | /api/v1/autonomy-policies/{id}/versions/{version}                 | autonomy_policy:read        | 租户+组织/空间+数据               | 策略/Prompt敏感正文按字段授权                          | R0-R8；读Q；写W              |
| M3-API-053 | GET   | /api/v1/memory-policies                                           | memory_policy:read          | 租户+组织/空间+数据               | 列表裁剪                                               | R0-R8；读Q；写W              |
| M3-API-054 | POST  | /api/v1/memory-policies                                           | memory_policy:manage        | 租户+组织/空间+数据               | 目标范围/授予权限子集；同键幂等                        | R0-R8；读Q；写W              |
| M3-API-055 | GET   | /api/v1/memory-policies/{id}                                      | memory_policy:read          | 租户+组织/空间+数据               | 对象范围                                               | R0-R8；读Q；写W              |
| M3-API-056 | GET   | /api/v1/memory-policies/{id}/versions                             | memory_policy:read          | 租户+组织/空间+数据               | 版本不可覆盖                                           | R0-R8；读Q；写W              |
| M3-API-057 | POST  | /api/v1/memory-policies/{id}/versions                             | memory_policy:manage        | 租户+组织/空间+数据               | 严格Schema/闭包；凭据只引用                            | R0-R8；读Q；写W              |
| M3-API-058 | GET   | /api/v1/memory-policies/{id}/versions/{version}                   | memory_policy:read          | 租户+组织/空间+数据               | 策略/Prompt敏感正文按字段授权                          | R0-R8；读Q；写W              |
| M3-API-059 | GET   | /api/v1/data-scope-policies                                       | data_scope_policy:read      | 租户+组织/空间+数据               | 列表裁剪                                               | R0-R8；读Q；写W              |
| M3-API-060 | POST  | /api/v1/data-scope-policies                                       | data_scope_policy:manage    | 租户+组织/空间+数据               | 目标范围/授予权限子集；同键幂等                        | R0-R8；读Q；写W              |
| M3-API-061 | GET   | /api/v1/data-scope-policies/{id}                                  | data_scope_policy:read      | 租户+组织/空间+数据               | 对象范围                                               | R0-R8；读Q；写W              |
| M3-API-062 | GET   | /api/v1/data-scope-policies/{id}/versions                         | data_scope_policy:read      | 租户+组织/空间+数据               | 版本不可覆盖                                           | R0-R8；读Q；写W              |
| M3-API-063 | POST  | /api/v1/data-scope-policies/{id}/versions                         | data_scope_policy:manage    | 租户+组织/空间+数据               | 严格Schema/闭包；凭据只引用                            | R0-R8；读Q；写W              |
| M3-API-064 | GET   | /api/v1/data-scope-policies/{id}/versions/{version}               | data_scope_policy:read      | 租户+组织/空间+数据               | 策略/Prompt敏感正文按字段授权                          | R0-R8；读Q；写W              |
| M3-API-065 | GET   | /api/v1/prompt-templates                                          | prompt_template:read        | 租户+组织/空间+数据               | 列表裁剪                                               | R0-R8；读Q；写W              |
| M3-API-066 | POST  | /api/v1/prompt-templates                                          | prompt_template:manage      | 租户+组织/空间+数据               | 目标范围/授予权限子集；同键幂等                        | R0-R8；读Q；写W              |
| M3-API-067 | GET   | /api/v1/prompt-templates/{id}                                     | prompt_template:read        | 租户+组织/空间+数据               | 对象范围                                               | R0-R8；读Q；写W              |
| M3-API-068 | GET   | /api/v1/prompt-templates/{id}/versions                            | prompt_template:read        | 租户+组织/空间+数据               | 版本不可覆盖                                           | R0-R8；读Q；写W              |
| M3-API-069 | POST  | /api/v1/prompt-templates/{id}/versions                            | prompt_template:manage      | 租户+组织/空间+数据               | 严格Schema/闭包；凭据只引用                            | R0-R8；读Q；写W              |
| M3-API-070 | GET   | /api/v1/prompt-templates/{id}/versions/{version}                  | prompt_template:read        | 租户+组织/空间+数据               | 策略/Prompt敏感正文按字段授权                          | R0-R8；读Q；写W              |
| M3-API-071 | POST  | /api/v1/connector-environment-bindings                            | connector:manage            | 租户+组织/空间+来源数据           | 真实connector_version+端点白名单+凭据引用；目标授权    | R0-R8；读Q；写W；凭据/外发X  |
| M3-API-072 | GET   | /api/v1/connector-environment-bindings                            | connector:read              | 租户+组织/空间+来源数据           | 列表不回显secret或保护端点                             | R0-R8；读Q；写W；凭据/外发X  |
| M3-API-073 | GET   | /api/v1/connector-environment-bindings/{id}                       | connector:read              | 租户+组织/空间+来源数据           | credential_ref也按字段授权                             | R0-R8；读Q；写W；凭据/外发X  |
| M3-API-074 | POST  | /api/v1/connector-environment-bindings/{id}/revisions             | connector:manage            | 租户+组织/空间+来源数据           | If-Match；不覆盖旧冻结环境                             | R0-R8；读Q；写W；凭据/外发X  |
| M3-API-075 | POST  | /api/v1/knowledge-snapshots                                       | knowledge_snapshot:manage   | 租户+组织/空间+来源数据           | 真实来源版本及数据权限；无假引用                       | R0-R8；读Q；写W；凭据/外发X  |
| M3-API-076 | GET   | /api/v1/knowledge-snapshots                                       | knowledge_snapshot:read     | 租户+组织/空间+来源数据           | 列表/总数裁剪                                          | R0-R8；读Q；写W；凭据/外发X  |
| M3-API-077 | GET   | /api/v1/knowledge-snapshots/{id}                                  | knowledge_snapshot:read     | 租户+组织/空间+来源数据           | 逐来源实时再鉴权                                       | R0-R8；读Q；写W；凭据/外发X  |
| M3-API-078 | POST  | /api/v1/digital-employees/{id}/assembly-drafts                    | employee_assembly:manage    | 租户+员工组织+owner               | 真实岗位/责任人；同键幂等                              | R0-R8；读Q；写W；调用/费用X  |
| M3-API-079 | GET   | /api/v1/digital-employees/{id}/assembly-drafts                    | employee_assembly:read      | 租户+员工组织+owner               | 草稿列表裁剪                                           | R0-R8；读Q；写W；调用/费用X  |
| M3-API-080 | GET   | /api/v1/employee-assembly-drafts/{id}                             | employee_assembly:read      | 租户+草稿组织+owner               | 不得泄露知识/策略正文                                  | R0-R8；读Q；写W；调用/费用X  |
| M3-API-081 | PATCH | /api/v1/employee-assembly-drafts/{id}                             | employee_assembly:manage    | 租户+草稿组织+每个目标空间/数据   | If-Match；八步关联逐一授权；越级grant拒绝              | R0-R8；读Q；写W；调用/费用X  |
| M3-API-082 | POST  | /api/v1/employee-assembly-drafts/{id}/candidates                  | employee_assembly:manage    | 租户+员工组织+候选隔离空间        | 依赖闭包真实；immutable；草稿不能formal                | R0-R8；读Q；写W；调用/费用X  |
| M3-API-083 | POST  | /api/v1/employee-releases/{id}/sandbox-runs                       | employee_release:test       | 租户+候选组织+隔离空间/身份/数据  | Idempotency-Key；服务端budget/purpose；202真实执行引用 | R0-R8；读Q；写W；调用/费用X  |
| M3-API-084 | GET   | /api/v1/evaluation-datasets                                       | evaluation:read             | 租户+数据集组织+数据              | 只读授权数据集                                         | R0-R8；读Q；写W；调用/费用X  |
| M3-API-085 | POST  | /api/v1/evaluation-datasets                                       | evaluation:manage           | 租户+目标组织+数据                | 来源合成/授权；immutable版本                           | R0-R8；读Q；写W；调用/费用X  |
| M3-API-086 | GET   | /api/v1/evaluation-datasets/{id}                                  | evaluation:read             | 租户+数据集组织+数据              | 案例/答案逐源裁剪                                      | R0-R8；读Q；写W；调用/费用X  |
| M3-API-087 | GET   | /api/v1/evaluation-suites                                         | evaluation:read             | 租户+Suite组织/空间               | 列表裁剪                                               | R0-R8；读Q；写W；调用/费用X  |
| M3-API-088 | POST  | /api/v1/evaluation-suites                                         | evaluation:manage           | 租户+目标组织/空间+Dataset数据    | 评分/模型/预算版本齐备；禁止客户端passed               | R0-R8；读Q；写W；调用/费用X  |
| M3-API-089 | GET   | /api/v1/evaluation-suites/{id}                                    | evaluation:read             | 租户+Suite组织/空间+Dataset数据   | 真实规则/切片/阈值                                     | R0-R8；读Q；写W；调用/费用X  |
| M3-API-090 | POST  | /api/v1/employee-releases/{id}/evaluation-runs                    | evaluation:run              | 租户+候选+Suite+隔离空间/数据     | 202；Temporal编排；预算/主备齐备否则拒绝               | R0-R8；读Q；写W；调用/费用X  |
| M3-API-091 | GET   | /api/v1/evaluation-runs                                           | evaluation:read             | 租户+运行组织/空间+owner/数据     | 每轮完整失败可见范围内                                 | R0-R8；读Q；写W；调用/费用X  |
| M3-API-092 | GET   | /api/v1/evaluation-runs/{id}                                      | evaluation:read             | 租户+运行组织/空间+数据           | 原生运行来源/时间，不以投影驱动                        | R0-R8；读Q；写W；调用/费用X  |
| M3-API-093 | GET   | /api/v1/evaluation-runs/{id}/cases                                | evaluation:read             | 租户+运行+逐案例数据              | 失败/attempt不能隐藏；无raw凭据                        | R0-R8；读Q；写W；调用/费用X  |
| M3-API-094 | POST  | /api/v1/evaluation-runs/{id}/cancel-requests                      | evaluation:cancel           | 租户+运行组织/空间+owner          | 稳定command；取消后迟到成本保留                        | R0-R8；读Q；写W；调用/费用X  |
| M3-API-095 | GET   | /api/v1/employee-releases/{id}/comparisons/{other_id}             | employee_release:compare    | 租户+两个Release+评测数据         | 两边独立授权；同Dataset/Suite/model policy             | R0-R8；读Q；写W；调用/费用X  |
| M3-API-096 | POST  | /api/v1/employee-releases/{id}/publication-requests               | employee_release:publish    | 租户+员工组织+候选/门禁           | 202；重验摘要/三轮/依赖/操作者；审批如适用             | R0-R8；读Q；写W；调用/费用X  |
| M3-API-097 | GET   | /api/v1/employee-publication-operations/{id}                      | employee_release:read       | 租户+员工组织+owner               | 只读真实执行和业务回执                                 | R0-R8；读Q；写W；调用/费用X  |
| M3-API-098 | POST  | /api/v1/digital-employees/{id}/workspace-activations              | employee_release:activate   | 租户+员工组织+全部目标空间        | published且同员工；If-Match/原子事务                   | R0-R8；读Q；写W；调用/费用X  |
| M3-API-099 | GET   | /api/v1/digital-employees/{id}/workspace-activations              | digital_employee:read       | 租户+员工组织+逐目标空间          | 激活列表逐空间裁剪                                     | R0-R8；读Q；写W；调用/费用X  |
| M3-API-100 | POST  | /api/v1/digital-employees/{id}/rollouts                           | employee_release:activate   | 租户+全部灰度目标空间             | 集合式原子更新；0%外部隐式范围扩张                     | R0-R8；读Q；写W；调用/费用X  |
| M3-API-101 | POST  | /api/v1/digital-employees/{id}/rollbacks                          | employee_release:rollback   | 租户+旧新Release+全部目标空间     | 旧版仍合法；CAS；不恢复已撤销权限                      | R0-R8；读Q；写W；调用/费用X  |
| M3-API-102 | POST  | /api/v1/digital-employees/{id}/disable-requests                   | digital_employee:manage     | 租户+员工组织+激活空间            | 停止新任务；在途调用再鉴权；命令/回执语义              | R0-R8；读Q；写W；调用/费用X  |
| M3-API-103 | POST  | /api/v1/employee-releases/{id}/revocations                        | employee_release:revoke     | 租户+员工组织+Release             | 单向撤销/理由；旧Task不重绑                            | R0-R8；读Q；写W；调用/费用X  |
| M3-API-104 | GET   | /api/v1/tasks/{id}/agent-runs                                     | execution:read              | 租户+原Task组织/空间+数据         | 逐决策/来源裁剪；无思维链/Prompt全文                   | R0-R8；读Q；写W；调用/费用X  |
| M3-API-105 | GET   | /api/v1/tasks/{id}/skill-runs                                     | execution:read              | 租户+原Task组织/空间+数据         | Scope与Task一致，真实binding/call关联                  | R0-R8；读Q；写W；调用/费用X  |
| M3-API-106 | GET   | /api/v1/model-calls/{id}                                          | model_call:read             | 租户+owner执行组织/空间+费用资格  | 脱敏回执；不能提供任意调用API                          | R0-R8；读Q；写W；调用/费用X  |
| M3-API-107 | GET   | /api/v1/tool-calls/{id}                                           | tool_call:read              | 租户+owner执行组织/空间+数据      | 真实回执；目标/参数敏感字段裁剪                        | R0-R8；读Q；写W；调用/费用X  |
| M3-API-108 | GET   | /api/v1/model-costs                                               | model_cost:read             | 租户+费用账户组织/空间+owner      | 按授权范围汇总；不泄漏他人cost/usage                   | R0-R8；读Q；写W；调用/费用X  |
| M3-API-109 | POST  | /api/v1/model-calls/{id}/reconciliation-commands                  | model_call:reconcile        | 租户+受控operator+原执行组织/空间 | 202；提交可验证回执引用，不能改费用/强制重发           | R0-R8；读Q；写W；调用/费用X  |
| M3-API-110 | POST  | /api/v1/tool-calls/{id}/reconciliation-commands                   | tool_call:reconcile         | 租户+受控operator+原执行组织/空间 | 202；复用Temporal接管与授权，不设置Task成功            | R0-R8；读Q；写W；调用/费用X  |

## 4. 既有接口继承清单

下列路径来自本轮读取的现有 `packages/ts/contracts/openapi.json`；保留原权限，扩展Release/用途/输入契约时补齐R0—R8及Q/W/X。不是这些路径已经独立通过范围门禁的声明。

- 岗位/员工：GET/POST `/position-templates`、GET `/position-templates/{template_id}`、GET/POST `/position-templates/{template_id}/versions`；GET/POST `/positions`、GET/PATCH `/positions/{position_id}`；GET/POST `/digital-employees`、GET/PATCH `/digital-employees/{employee_id}`，复用各自read/manage，创建时检查真实目标组织。
- Release：GET `/employee-releases`、GET `/employee-releases/{release_id}`、POST `/employee-releases/acceptance-imports`；保留read/import_acceptance和production拒绝。新读取返回正式/沙箱资格须由服务端计算。
- Task：GET/POST `/tasks`、GET `/tasks/{task_id}`、GET `/tasks/{task_id}/execution`、GET `/tasks/{task_id}/commands/{command_id}/receipt`、GET `/tasks/{task_id}/input-requests`、POST `/tasks/{task_id}/input-requests/{round}/revisions`、POST `/tasks/{task_id}/cancel-requests`、POST `/tasks/{task_id}/recovery-commands`；沿用read/create/execution:read/provide_input/cancel/recover。
- 审批：GET `/approvals`、GET `/approvals/{approval_id}`、POST `/approvals/{approval_id}/rounds/{round}/decisions`；read/decide，指定审批人、发起者分离、目标摘要/轮次及期限不放宽。
- Schedule：GET/POST `/schedules`、GET/DELETE `/schedules/{schedule_id}`；POST其 `/revisions`、`/enable`、`/pause`、`/resume`、`/trigger`、`/backfills`；GET其 `/runs`、`/sync`、`/control-receipts/{command_id}`；分别沿用read/manage/enable/trigger/backfill，Release改变仅显式修订未来发生。
- Artifact/Evidence：GET/POST `/artifacts`、GET `/artifacts/{artifact_id}`、GET/POST `/artifacts/{artifact_id}/versions`、GET `/artifacts/{artifact_id}/versions/{version}/content`；GET/POST `/evidence`、GET `/evidence/{evidence_id}`；POST `/artifact-evidence-links`、PATCH `/artifact-evidence-links/{link_id}`。read/create/create_version/download/evidence:read/create/link/unlink分离；每次下载再鉴权、attachment/nosniff/no-store。链接不能传播Evidence权限。

已有Evidence接口没有下载路径，本期若新增受控Evidence原件下载，须先把该明确路径/action和逐源授权加入矩阵与生成契约；不能假装当前已经存在。未增加任意ModelGateway/ToolGateway HTTP执行入口，也不开放Temporal管理RPC或客户端指定Workflow/queue/run/status。

## 5. 阶段落地与未就绪语义

S1注册/解析与策略动作先实现；S2草稿/候选/隔离入口；S3调用/成本；S4 Agent/Skill/对账；S5真实评测/发布运营。表中尚无后端的动作不显示成功；如果有页面按钮必须由服务端返回明确未就绪。接口可因实际聚合边界细化，但每次变更先同步本表、OpenAPI/TS与逐路径测试，不能丢弃权限反例。
