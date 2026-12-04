# GridCrew M1 API 与权限矩阵

状态：M1 第 0 轮冻结  
日期：2026-09-20

路由以 `/api/v1` 为业务前缀。第 2—6 轮可在不删除能力、不放宽权限且同步 OpenAPI/测试的前提下统一路径参数名。所有业务响应携带 correlation 标识；所有非 2xx 使用统一 ErrorEnvelope。

## 1. 公开和会话入口

| 方法与路径 | 动作 | 公开性与保护 |
|---|---|---|
| `GET /health/live`、`GET /health/ready` | 健康检查 | 公开；只返回最小状态，不泄露配置或凭据 |
| `GET /auth/login` | 发起 OIDC code+PKCE | 公开；目标 return path 只允许站内 allowlist |
| `GET /auth/callback` | 完成登录 | 公开回调；必须消费一次性 state/browser binding/nonce |
| `POST /auth/logout` | 撤销会话并尝试 IdP logout | 需有效 Session + CSRF；幂等 |
| `GET /api/v1/me` | 当前主体、选中租户、CSRF | 需 Session；no-store |
| `GET /api/v1/me/tenants` | 当前主体可进入租户 | 需 Session；只列启用 membership |
| `PUT /api/v1/me/selected-tenant` | 选择租户 | 需 Session + CSRF；重新验证 membership |

现有 `/api/v1/system/*` 和 Smoke 在 M1 仍保留开发运维用途，但除健康检查外必须认证，并受环境开关及 `system:diagnose` 权限保护。生产默认禁用 Smoke。

## 2. 资源接口

列表统一使用不透明 cursor 与有上限的 `limit`；响应 total 只计算授权范围。更新要求 `If-Match` 或请求中的 expected_version；冲突返回 409。创建/发布/上传等可重试写操作要求 Idempotency-Key。

| 资源前缀 | 最小方法 | 权限动作 |
|---|---|---|
| `/tenants/{tenant_id}` | GET, PATCH | `tenant:read`, `tenant:update` |
| `/organizations` | GET list, POST；`/{id}` GET, PATCH | `organization:read/create/update` |
| `/organizations/{id}/members` | GET, POST；`/{principal_id}` PATCH(停用/恢复) | `organization_membership:read/manage` |
| `/workspaces` | GET list, POST；`/{id}` GET, PATCH | `workspace:read/create/update` |
| `/workspaces/{id}/members` | GET, POST；`/{principal_id}` PATCH(停用/恢复) | `workspace_membership:read/manage` |
| `/principals`、`/users` | GET list/detail；受控 PATCH | `identity:read/update` |
| `/service-identities` | GET list/detail, POST, PATCH(disable/scope) | `service_identity:read/manage`；不返回 secret |
| `/access-roles` | GET list/detail, POST, PATCH | `role:read/manage` + grant-subset 检查 |
| `/permission-policies` | GET list/detail/versions, POST；POST version | `policy:read/manage` + 固定 Schema/提权检查 |
| `/role-assignments` | GET, POST；`/{id}` PATCH(撤销) | `role_assignment:read/manage` + grant-subset/范围检查 |
| `/position-templates` | GET list/detail/versions, POST；POST version | `position_template:read/manage`；不影响权限 |
| `/positions` | GET list/detail, POST, PATCH | `position:read/manage` |
| `/digital-employees` | GET list/detail, POST, PATCH(disable/owner/position) | `digital_employee:read/manage`；无发布动作 |
| `/artifacts` | GET list, POST；`/{id}` GET | `artifact:read/create` |
| `/artifacts/{id}/versions` | GET, POST multipart | `artifact:read/create_version` + workspace scope |
| `/artifacts/{id}/versions/{version}/content` | GET | `artifact:download`；每次重新授权 |
| `/evidence` | GET list, POST；`/{id}` GET | `evidence:read/create` |
| `/artifact-evidence-links` | POST；`/{id}` PATCH 追加撤销状态 | `artifact_evidence:link/unlink`，分别校验两端读权限 |
| `/audit-events` | GET list/detail | `audit:read`；无业务写/删接口 |

Tenant 创建、平台级 Tenant 列表、租户所有权转移、同级管理员授予、全量导出、任意 Outbox/Inbox/Projection 写入没有公共 API。开发/测试初始租户通过显式受控命令建立，并被生产环境守卫拒绝。

AccessRole 创建时必须显式锁定一个或多个不可变 PolicyVersion；M1 的角色 PATCH 只允许名称和启停，不原地替换权限绑定。策略新增版本只推进策略的 `current_version`，既有角色仍锁定原版本；采用新策略版本需要创建新的受限角色。`tenant_admin` 授予、系统基线角色/策略修改、自授权，以及委派 `role:manage`、`policy:manage`、`role_assignment:manage` 的公共入口全部关闭。角色、策略和授权变更必须提交非空 reason，成功事务将 reason 写入 AuditEvent。

## 3. 角色基线

以下是每个租户初始化的可重复基线，实际权限由不可变 PolicyVersion 定义。

| 角色 | 允许 | 明确不允许 |
|---|---|---|
| `tenant_admin` | 当前租户基础对象、成员、角色/策略、服务身份、岗位/员工、Artifact/Evidence 管理；审计读取 | 跨租户、所有权转移、创建同级/更高管理员、覆盖审计/证据、发布员工、正式任务/审批 |
| `member` | 范围内组织/空间/岗位/员工读取；按 scope 创建和读取 Artifact/Evidence；读取自身会话 | IAM/角色/策略管理、成员扩权、审计全量读取、其他 scope 文件下载 |
| `audit_reader` | 指定 tenant/org/workspace 范围内 Audit 和 Evidence 元数据只读 | 任何修改；Artifact 内容下载除非另有 `artifact:download`；查看凭据或 Token |
| `service_subject` | 只允许显式绑定的 action 和 scope；通常为机器创建/读取 Artifact 或技术投递 | 浏览器会话、IAM 管理、自授角色、未绑定 action、跨租户 |

Position、PositionTemplate 和 Keycloak role 均不隐式获得上述 AccessRole。

## 4. ABAC 固定条件

| 条件 | 输入来源 | 失败语义 |
|---|---|---|
| tenant equality | ActorContext + 数据库资源 | 不同或缺失即拒绝 |
| organization contains | RoleAssignment scope + 组织树投影 | 不在授权子树或投影不可用即拒绝 |
| workspace equality | RoleAssignment scope + resource.workspace_id | 不匹配即拒绝 |
| actor type | 已验证 Principal | 类型未知/不允许即拒绝 |
| resource owner | 数据库 owner_principal_id | 未加载资源时拒绝，不信请求体 |
| resource status | 数据库状态 | 停用/归档动作不允许即拒绝 |

显式 deny 优先于 allow。多个 allow assignment 可合并范围，但不能合并成未授权的新范围。PolicyVersion checksum 不一致、未知运算符或无法解析一律拒绝并产生安全审计。

## 5. HTTP 与错误语义

| 场景 | 状态 | error_code 族 |
|---|---:|---|
| 无有效认证 | 401 | `GC-AUTH-*` |
| 已认证但无权限 | 403；跨租户目标按资源类型可统一为 404 | `GC-AUTHZ-*` / `GC-RESOURCE-NOT-FOUND` |
| 资源不存在 | 404 | `GC-RESOURCE-NOT-FOUND` |
| 乐观锁、幂等键内容冲突 | 409 | `GC-CONFLICT-*` |
| 字段/策略/文件校验失败 | 422 | `GC-VALIDATION-*` |
| 未支持媒体类型 | 415 | `GC-ARTIFACT-MEDIA-TYPE` |
| 请求/文件超限 | 413 | `GC-ARTIFACT-TOO-LARGE` |
| IdP、S3 等依赖暂不可用 | 503 | `GC-DEPENDENCY-*` |

跨租户不存在/禁止响应不得泄露 title、filename、owner、checksum、计数或 timing 可区分的额外字段。幂等命中结果返回前重新认证授权；缓存键绑定 tenant、principal、action 和规范化请求摘要。

## 6. 必须覆盖的反例

- Tenant A 主体使用 Tenant B UUID 访问 detail、list filter、cursor、count、nested relation、role assignment 和 file content；
- 成员给自己绑定 tenant_admin、创建等价高权角色、扩大 Policy scope 或给 ServiceIdentity 提权；
- audit_reader 通过 Evidence link 获取未授权 Artifact 文件；
- 已禁用用户/成员/服务主体继续使用现有 Session/Token；
- Cookie 请求无 CSRF、错误 CSRF、跨 origin 或退出后重放；
- 相同 Idempotency-Key 跨 tenant/principal 或不同 payload 复用；
- 客户端提交 tenant_id、created_by、owner、storage key、published/status 等系统字段；
- 列表 count 或下一页 cursor 暗示未授权数据存在。
