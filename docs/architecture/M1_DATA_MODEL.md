# GridCrew M1 数据模型冻结

状态：M1 第 0 轮冻结  
日期：2026-09-20

第 1 轮实现注记：为落实已冻结 API 矩阵中的“按链接 ID 追加撤销状态”，`artifact_evidence_links` 增加稳定 `id` 及 `status/revoked_by/revoked_at`；关系事实与两端租户约束不变，不提供物理删除。

本文件定义第 1 轮迁移必须实现的最小表、关键约束和延后对象。字段名可在迁移评审时做不改变语义的统一；删除对象、放宽租户或把版本对象改为原地覆盖属于范围变化。

## 1. 通用规则

- 主键使用 UUID；对外稳定查找另设 `business_key`，租户对象的业务键唯一约束包含 `tenant_id`。
- 时间均为 PostgreSQL `timestamptz`、UTC；可变聚合具有从 1 开始的 `version`，更新使用 compare-and-swap。
- 租户对象 `tenant_id NOT NULL`，并以 `(tenant_id, id)` 唯一键支撑复合外键。
- 创建/更新字段引用 Principal；初始化阶段确实无 Principal 时使用显式 system actor，不使用全零 UUID。
- 历史、版本、Audit、Evidence、Outbox 和 Inbox 无业务更新/删除 API。
- JSON 字段必须有 schema_version 与应用层 Pydantic/固定 Schema 校验；不得存放可执行表达式。

## 2. 身份、租户与空间

| 表/聚合 | 关键字段 | 关键约束 |
|---|---|---|
| `tenants` | id, business_key, name, status, version | 唯一全局 business_key；根对象无 tenant_id；无租户内枚举全部 Tenant 的 API |
| `principals` | id, actor_type, status, display_name, version | 全局可审计主体；actor_type 为 human/service/digital_employee/system |
| `user_profiles` | principal_id, email/display 属性 | 一对一 human Principal；email 可变且非身份键 |
| `external_identities` | id, issuer, subject, principal_id, last_authenticated_at | `(issuer, subject)` 全局唯一；issuer 规范化；一个外部身份只映射一个 Principal |
| `service_identities` | tenant_id, principal_id, business_key, credential_ref, purpose, status, version | Principal 类型必须为 service；凭据只存引用；同租户 business_key 唯一 |
| `tenant_memberships` | tenant_id, principal_id, status, version | `(tenant_id, principal_id)` 唯一；Principal 可加入多个 Tenant |
| `organizations` | tenant_id, id, business_key, parent_id, name, status, version | parent 复合外键同租户；禁止自环及祖先环；根节点 parent 为空 |
| `organization_memberships` | tenant_id, organization_id, principal_id, status, version | 成员必须同时是启用 TenantMembership；三者组合唯一；version 用于状态更新乐观锁 |
| `workspaces` | tenant_id, id, organization_id, business_key, name, status, version | Organization 复合外键同租户；M1 不含 Channel/Message |
| `workspace_memberships` | tenant_id, workspace_id, principal_id, status, version | 主体必须是启用 TenantMembership；组合唯一；version 用于状态更新乐观锁 |
| `browser_login_transactions` | state_hash, browser_binding_hash, nonce, pkce_verifier, expires_at, consumed_at | 短期一次性；无 Token；消费使用原子更新；定期受控清理 |
| `browser_sessions` | id, session_hash, principal_id, selected_tenant_id, csrf_hash, idle/absolute expiry, revoked_at | 原始 Cookie/CSRF 不入库；selected tenant 必须有有效 membership |

`principals` 和 `external_identities` 是显式全局例外，因为同一人可跨 Tenant；它们本身不赋予任何租户数据访问权。ServiceIdentity 和 DigitalEmployee 的领域记录仍为 tenant-scoped。

## 3. 权限、岗位与数字员工

| 表/聚合 | 关键字段 | 关键约束 |
|---|---|---|
| `access_roles` | tenant_id, id, business_key, name, status, version | 与 Position 分离；系统角色也按租户初始化 |
| `permission_policies` | tenant_id, id, business_key, current_version | 稳定身份；current_version 只指向同策略不可变版本 |
| `permission_policy_versions` | tenant_id, policy_id, version, effect, actions, conditions, checksum | `(tenant_id, policy_id, version)` 唯一；发布后不可改；固定条件 Schema |
| `role_policy_bindings` | tenant_id, role_id, policy_id, policy_version | 显式锁定策略版本；全部复合外键同租户 |
| `role_assignments` | tenant_id, principal_id, role_id, scope_type, organization_id, workspace_id, status, version | scope CHECK 确保仅对应字段出现；同一主体/角色/有效范围组合唯一且 NULL 不区分；范围引用同租户；不得自提权；version 用于撤销/恢复乐观锁 |
| `position_templates` | tenant_id, id, business_key, current_version, status | M1 只实现租户模板；不预置行业岗位包 |
| `position_template_versions` | tenant_id, template_id, version, name, responsibility fields, checksum | 不可变；不包含 AccessRole 或权限策略 |
| `positions` | tenant_id, id, organization_id, template_id/version, business_key, status, version | 实例锁定模板版本；不自动授予权限 |
| `digital_employees` | tenant_id, id, principal_id, owner_principal_id, position_id, active_release_id, status, version | principal 类型为 digital_employee；owner 为有效 human；M1 active_release_id 必须为 NULL |

M1 最小策略条件只允许：tenant、organization、workspace、actor_type、resource_owner、resource_status 与显式 scope contains 判断。设备、金额、风险、时间窗等完整 ABAC 条件留至相应业务对象和 M6，不以自由 JSON 表达式占位。

## 4. Artifact 与 Evidence

| 表/聚合 | 关键字段 | 关键约束 |
|---|---|---|
| `artifacts` | tenant_id, id, workspace_id, business_key, title, status, current_version, version | 稳定成果身份；current_version 同租户同 Artifact |
| `artifact_uploads` | tenant_id, id, operation_id, artifact_id, requested metadata, staging_key, state, checksum, size | `(tenant_id, actor, operation_id)` 唯一；有限技术状态；不代表 Task |
| `artifact_versions` | tenant_id, artifact_id, version, object_key, checksum, size, media_type, storage_status, created_by | 不可变；最终 object_key 唯一；available 前不可下载 |
| `evidence` | tenant_id, id, source/source_kind, request_id, service_or_model_version, data_time, checksum, verification_status, actor, trace/correlation | 追加写；用户声明与系统验证字段分离；M1 无虚假 Task/Run 引用 |
| `artifact_evidence_links` | id, tenant_id, artifact_id/version, evidence_id, relation_type, status/revoked_by/at | 双方同租户；关系组合唯一；只追加撤销状态、不物理删除；链接不扩大访问范围 |

`artifact_uploads.state` 仅为 `received/validated/staged/pending_storage/committed/failed/aborted` 的文件提交状态。迁移中用 CHECK 固定集合；正式业务生命周期不得复用该状态。

## 5. 审计、事件与投影

| 表/聚合 | 关键字段 | 关键约束 |
|---|---|---|
| `audit_events` | tenant_id, optional organization_id/workspace_id, id, actor, action, object type/id, before/after摘要, reason, result, policy_version, correlation/trace, occurred_at | 追加写；范围字段使用同租户复合外键并支持授权裁剪；敏感值禁止；应用角色无 UPDATE/DELETE |
| `security_audit_events` | id, optional tenant/principal, category, result, source fingerprint, correlation/trace, occurred_at | 可记录身份未知的失败；限流、防日志注入；与失败事务独立 |
| `outbox_events` | tenant_id, event_id, envelope fields, aggregate_id/version, payload, status, attempt/lease fields | event_id 唯一；payload/schema 发布后不可改；状态只表示投递 |
| `inbox_receipts` | tenant_id, consumer_name, event_id, processed_at, result | 组合主键防重复消费；与投影更新同事务 |
| `projection_checkpoints` | tenant_id, projector_name, aggregate_id, applied_version, updated_at | 旧版本与重复版本不覆盖新版本 |

Event Envelope 必须使用 EVENT_CATALOG 的完整字段。业务事件 tenant_id、actor_id/type 不得为空；只有明确的 M0 system 技术事件允许空业务范围。

## 6. 冻结契约但不建业务表

| 对象 | M1 只冻结 | 禁止事项 |
|---|---|---|
| EmployeeRelease | ID、tenant、version、immutable executable snapshot 语义 | 不建虚假 release；DigitalEmployee.active_release_id 保持空 |
| TaskContract | tenant、task ID、employee release/version、目标/输入/风险/交付引用 | 不建 Task CRUD 或数据库任务状态机 |
| WorkflowExecutionReference | namespace、workflow_id、run_id、workflow_type、task_queue | 不生成伪 Run ID；不通过 HTTP 推进执行状态 |
| ApprovalContract | approval ID、round、risk、decision/conditions、execution authorization | 不实现审批等待或审批中心 |
| Skill/Workflow/Tool/Connector/ModelPolicy reference | 稳定 ID + 不可变 version | 不建 Registry、不调用客户系统或模型 |

这些对象以领域值对象/契约测试存在；M2/M3 根据正式任务书建立表和业务行为。

## 7. 迁移与数据库身份

- M1 使用按功能分组但线性的 Alembic revision；每个 revision 都有 downgrade，只在隔离库执行破坏性回退。
- 验证空库→head、M0 revision→M1 head、M1 head→M0→M1；回退报告明确 M1 数据会丢失，生产采用前向修复。
- GridCrew 应用数据库身份只拥有业务 schema 必要 DML；迁移身份独立。Keycloak 使用独立 database/user，不能读取 GridCrew schema。
- 复合 FK、CHECK、唯一约束和不可变触发/数据库权限由 PostgreSQL 集成测试验证，SQLite 或 Mock 不能替代。
- 索引至少覆盖 `(tenant_id, business_key)`、租户列表排序/游标、外部身份 `(issuer, subject)`、Outbox claim、Inbox 去重、审计时间和 Artifact/Evidence 关联。
