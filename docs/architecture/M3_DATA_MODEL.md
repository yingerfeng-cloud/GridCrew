# GridCrew M3 数据与迁移设计准备

2026-10-12正式设计冻结：用户已批准[阶段门禁澄清](../tasks/GridCrew_M3_S0_设计冻结与运行门禁澄清提案.md)，本文当前设计及参数纳入[S0冻结清单](../tasks/evidence/m3_s0_design_freeze_20261012.json)。设计允许进入S1—S2；实际鉴权/账本在S3、来源Fixture在S4、运行Dataset/Suite及完整三轮在S5验证。未验证能力保持未就绪，历史日期说明按原时点解释。无新增架构偏离或Accepted ADR变更。

版本：V0.1；日期：2026-10-02；状态：方案准备，尚无迁移/ORM/业务数据变更。

承接[架构设计](M3_ARCHITECTURE_DESIGN.md)与当前 Alembic head `0016_m2_worker_build_scope`。M2 若形成新正式基线，以下迁移编号须顺延，不能分叉或重写 0001—0016。

## 1. 通用约束

租户对象具有 `tenant_id NOT NULL`、`(tenant_id,id)` 唯一键；组织、空间、责任人、员工、Release、资料、调用、评测、审批均通过同租户复合 FK 和应用授权校验。需要保证同一员工/Task/候选的关联采用包含该身份的复合 FK，不能仅满足同租户。

版本正文、引用闭包、input revision、决策、回执、评测结果、发布事实、Evidence、Audit 追加且不可 UPDATE/DELETE；稳定对象的启停、草稿和当前指针使用 CAS revision。依赖状态与不可变正文分离；撤销不删除历史。权限拒绝最多追加安全审计，不创建业务对象/dispatch、不占预算、不访问外部。

JSON 使用固定 schema_version、有限深度/大小与严格字段；金额使用整数计价单位 + 明确 scale/currency/price_version（如百万分之一元），保留原账单精度，不能逐调用先四舍五入到分而丢失微小费用；预算/预留统一 scale、预留向上取整，Token 使用非负整数；未知成本为 null + pending，不用 0。对象存储引用必须记录字节 SHA-256、大小、媒体类型、来源与授权范围，不能暴露裸 S3 key。

## 2. 既有 EmployeeRelease 增量

`employee_releases` 是唯一快照表。保持 `id/tenant_id/digital_employee_id/release_version/snapshot/checksum/dependency_manifest` 与旧 Task/Schedule FK。租户/员工版本序号唯一；草稿候选消耗一个版本，失败/废弃不回收序号。

| 部分       | 设计                                                                                                                                                                     |
| ---------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| 来源       | 保留 acceptance_import；新增 assembly。来源永远不可覆盖；发布不把 assembly 改成另一来源，也不转换旧验收快照                                                              |
| 原导入字段 | acceptance_import 的 imported_by/at 原值不变；新增 assembled_by/at、draft_id、draft_revision；assembly 行 imported_by/at 为空，用来源 CHECK 保证两类 provenance 互斥完整 |
| status     | 保留 executable/revoked 及单向撤销；executable 仅表示未撤销，不能单独表示正式资格。assembly 插入即不可变，评测资格另行检查                                               |
| 正文保护   | 既有保护逻辑增量纳入 assembled/draft 字段；既有 M2 正文及 checksum 算法不改；新正文 schema v2 独立校验                                                                   |
| 工作流绑定 | M2 固定文件核验 v1；assembly 引用 Registry 中受信任的 Workflow 类型/构建/契约；不得客户端指定任意类型/队列                                                               |
| 用途解析   | 必传 formal/evaluation/acceptance；没有隐含默认。formal 只接受 assembly + 发布事实 + 合法 activation；evaluation 要匹配隔离上下文；acceptance 仍仅 development/test      |

新增 `employee_release_publications` 是正式资格的追加事实：`tenant_id,id,employee_id,release_id,candidate_checksum,dependency_checksum,evaluation_gate_id,published_by,published_at,operation_id,request_hash`，每 Release 至多一次。只有受控发布 repository 能写；不能从客户端直接写“passed”。此表没有快照正文、不独立解析版本，不是第二套发布内核。

新增 `employee_release_revocations` 记录追加原因、主体、operation 与时间；原 status/revocation 字段继续支持旧读取。新旧撤销同事务一致，历史已撤销快照不得再次解禁。数据库禁止新增 publication 指向 acceptance_import。

新增 `employee_workspace_activations`：同租户/员工/空间唯一、`release_id,revision,enabled,updated_by,updated_at`；`employee_activation_events` 保存每次 activate/rollout/disable/rollback 的旧新引用、操作摘要和审计关联。activation Release 必须同员工且有正式资格。多空间变更在一个锁定事务内全部成功或全部回滚；相同 operation 返回原回执、异参冲突。

替换 `ck_digital_employees_no_m1_release` 时建立 `(tenant_id,id,active_release_id)` 到 Release `(tenant_id,digital_employee_id,id)` 的复合 FK；activation 同样使用该关系。`active_release_id` 仅为正式已发布默认建议，不能覆盖空间映射；无空间激活的新 Task 拒绝，不自动回退到默认。默认指针的已撤销版本仍保留历史引用，但新使用资格检查拒绝。

## 3. 草稿、策略与四类 Registry

| 对象/拟表                                                                                                 | 最小字段与约束                                                                                                                                |
| --------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------- |
| employee_assembly_drafts / draft_revisions                                                                | employee/organization/owner、current_revision；每次八步保存追加正文，If-Match；snapshot 校验失败也保留当前草稿，候选只能从已验证修订生成      |
| position_template_versions / position_versions                                                            | 复用 M1 稳定对象及版本；职责/禁区/升级/能力适用条件；模板不带权限授权                                                                         |
| model_policy_versions                                                                                     | 主备 target reference、privacy、price version、预算/结构化/尝试上限；无凭据正文；D01 齐备才生成真实版本                                       |
| autonomy_policy_versions / memory_policy_versions / data_scope_policy_versions / prompt_template_versions | 独立稳定对象/版本，引用已有 PermissionPolicy；默认长期写入拒绝；所有影响执行/外发的字段进入依赖摘要                                           |
| skills / skill_versions                                                                                   | 稳定 ID、scope/owner/status；版本含 Schema、适用条件、风险、依赖、可信 binding_id 与实现摘要                                                  |
| workflow_definitions / workflow_definition_versions                                                       | 独立 ID、版本、固定 Temporal type/build/contract、输入输出；实际部署目录交叉校验                                                              |
| tools / tool_versions                                                                                     | 独立 ID、版本、Schema、权限、风险、审批、超时/幂等/回执契约与 Connector 依赖                                                                  |
| connectors / connector_versions                                                                           | 协议/Schema/能力、可信实现与网络出口规则；不保存凭据值                                                                                        |
| connector_environment_bindings                                                                            | 同租户/环境/组织/空间、connector_version、endpoint allowlist digest、credential_ref；配置版本不可漂移，轮换只改变受控 secret 解析事实并留审计 |
| knowledge_snapshots / knowledge_snapshot_items                                                            | 同范围来源版本、原件 Artifact/Evidence 引用、SHA、时间、读取用途；来源不存在或权限不符不能生成假知识快照                                      |

四种资产不能合并成一个无语义 `asset` JSON 表。平台模板发布通过受控产品来源复制成租户内有 provenance 的版本，运行引用仍带 tenant_id；共享模板不共享资料/凭据/调用结果。Registry 版本的真实绑定必须能在部署清单中解析；当前仅定义设计，不填虚假 UUID 或 executable=true。

`release_dependency_references` 每条保存 `kind,object_id,version,checksum,scope,binding/build_contract` 和父边；对具体类型建立各自外键引用表或受检约束，禁止无约束多态 UUID。闭包验证同范围、循环、Schema 兼容、部署可用性及版本摘要。规范化输入以确定字段排序和 UTF-8 JSON SHA-256；禁止浮点费用、NaN、无序集合及可变 latest。旧 M2 序列化保持原算法，新 v2 有 golden bytes 测试。

## 4. 运行、调用和费用事实

| 拟表                                                       | 稳定身份/事实                                                                                                                             |
| ---------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------- |
| agent_runs / agent_decisions                               | 同 Task/Release、purpose、generation/input_revision、logical_step；决策/attempt 追加；简短依据，无隐式思维链；Task 终态仍来自 Temporal    |
| skill_runs / skill_attempts                                | 锁定 skill_version、parent_decision、输入/输出摘要、operation；重复 Activity 返回原事实，attempt 不生成新副作用键                         |
| model_calls / model_call_attempts / model_call_receipts    | tenant/Task/Release/评测、call_key/request_hash、policy、目标/实际模型、发送事实、usage/cost/source、unknown/cancelled-late；receipt 追加 |
| tool_calls / tool_call_attempts / tool_call_receipts       | 稳定 operation、工具/环境版本/目标/参数、input_revision、approval_round、真实服务回执、Evidence；业务 Task 与审批必须匹配                 |
| budget_accounts / budget_reservations / budget_settlements | 租户/员工/Task/评测账户；固定顺序加锁后原子预留全部相关账户；每调用/结算唯一；费用上限与币种一致                                          |
| call_reconciliation_events                                 | 查询能力/人工事实、原调用、回执出处、差异/取消费用；只追加事实，后续动作由 Temporal 接收，不扫 unknown 自动重发                           |

原 `activity_operations` 的幂等语义继续存在，调用 operation 作为有类型外键关联，不另建独立调度表。Task 的本体不新增可由 API 设置的执行状态。调用状态只表达发送/回执事实，不拥有 Task 生命周期。

预算：available = limit - settled - held；未知回执保留 held，确认实际收费后一次结算，多余释放；超出预留仍如实记账/告警并阻断后续，不篡改 actual。发送前取消可以释放；发送后取消或无 usage 保留 pending。结算更新账户与追加账目/Audit/Outbox 同事务，重复回执不重复收费入账；外部重复收费的真实回执仍记录异常，不能被去重掩盖。

## 5. 评测与发布技术流程

`evaluation_datasets/dataset_versions/cases`、`evaluation_suites/suite_versions` 保存案例原件、切片、期望/断言、评分器、SHA 与版本；`evaluation_runs/case_results/attempts` 关联候选/依赖/模型策略、轮次、环境、原生 execution reference、原失败、用量、来源字节；`evaluation_gate_decisions` 追加冻结规则下的逐轮/逐岗位判定。

运行状态为 Temporal 来源投影，不能在数据库中通过 ready/running/passed 轮询推进。gate 是已核验评分事实；publication workflow 必须重查其候选/策略/规则摘要、当前授权和依赖可用性。候选变更创建新 Release；评分器/模型策略/数据集变更使旧门禁不适用。

评测隔离上下文通过同租户同 workspace 的 scope、sandbox principal、purpose 和预算显式持久化；evaluation Task FK 到该上下文。formal Task 不允许关联 evaluation-only release。现有 M2 Task 保持原类型与输入字段，新增版本化 input envelope 不回填或覆盖旧 input_digest。

技术运行通过唯一 execution owner 关联：Task、evaluation run 或publication operation 必须恰好一类，不能使用不存在的 task_id。旧审批若强制 Task FK，发布审批须在同一内核内增加受检 owner 类型/同范围约束并保留旧字段兼容；不得造假 Task 以绕过外键。实现前以 M2 最终代码核定这一增量。

## 6. 拟线性迁移与验证

| 拟顺序    | 内容                                                                               | 必需反例/升级证据                                                         |
| --------- | ---------------------------------------------------------------------------------- | ------------------------------------------------------------------------- |
| 0017 / S1 | Registry/独立策略/环境绑定/知识引用                                                | 空库与 M2 升级、同租户与范围、正文不可改、真实绑定/假引用/循环拒绝        |
| 0018 / S1 | 草稿、assembly Release provenance、依赖引用、publication/activation 表与受控写权限 | 导入守卫不变、旧正文 SHA 不变、候选 formal 拒绝、跨员工激活拒绝、序号并发 |
| 0019 / S3 | 调用/回执/预算与受限结算端口                                                       | 并发多账户、同键异参、未知/迟到结算、权限拒绝零预算占用                   |
| 0020 / S4 | Agent/Skill、用途与执行 owner 增量                                                 | 原 Task/Run 身份不变、审批精确绑定、旧投影排序/命令语义回归               |
| 0021 / S5 | Dataset/Suite/评测与发布资格约束完善                                               | 篡改/漏轮/跨候选门禁拒绝、原子发布/灰度/回滚、旧 Schedule 不漂移          |

上述是依赖顺序提案，不是已创建 revision。S1 若先建立 publication 的 gate 外键，必须同时建立最小 gate 身份/候选约束表，S5 再线性扩展评分事实；不能引用不存在的表。发布端口必须关闭，直到 S5 有真实 gate。空库、带 M2 原数据升级、受限 DB 身份绕写拒绝、旧 History/业务事实完整性均须测试。downgrade 仅在隔离空库允许；已有 M3 历史/发布/在途执行时拒绝破坏降级，备份后前向修复。迁移不得调用 Temporal 或模型执行业务。
