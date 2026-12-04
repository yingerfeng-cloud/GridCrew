# 身份、权限与范围运维

## 权威边界

Keycloak 只提供外部身份认证；租户、成员状态、角色、策略和范围的权威事实位于 GridCrew PostgreSQL。不得通过 Keycloak role/group 绕过 GridCrew 授权，也不得直接修改数据库为主体提权。

Web 的“当前范围”来自 `GET /api/v1/me/authorization-scope`，只表示当前不可变策略版本下的动作候选和组织/空间范围。每次资源读写仍由服务端结合实际资源、主体状态与显式 deny 重新判定；前端隐藏按钮不是安全控制。

## 日常检查

1. 通过 `/api/v1/me` 确认当前 Principal 和选中租户；Token 不应出现在响应或浏览器存储。
2. 通过 `/api/v1/me/authorization-scope` 核对 action candidates、组织/空间范围和 policy version 引用。
3. 使用只读 Audit API 按 actor、action、对象和时间窗检索成功变更。
4. 授权拒绝进入独立 SecurityAudit；运维指标只按 `result` 和 `actor_type` 聚合，不带主体或租户 ID。

成员停用、角色授权与撤销必须使用受保护 API，提交非空 reason、`Idempotency-Key` 和预期版本。M1 公共入口关闭自授权、同级管理员授予、租户所有权转移及 `role/policy/role_assignment:manage` 再委派。出现 403 时先检查成员状态、角色绑定、作用域与策略摘要；不得临时放宽服务端规则。

## 故障处置

- 已登录用户突然无权：核对 Principal、TenantMembership、RoleAssignment 和 AccessRole 是否仍为 active，再检查锁定的 PolicyVersion；不要依赖旧 Session 中的权限缓存。
- 外部身份能登录 IdP 但不能进入 GridCrew：确认 `(issuer, subject)` 已映射到正确 Principal，且目标租户成员仍启用。
- 服务身份被拒绝：确认 client credentials Token 的 issuer/audience/用途及映射的 ServiceIdentity、TenantMembership；Token 内 role/tenant 不构成授权事实。
- 可疑提权请求：保留 correlation/trace ID，从 SecurityAudit 和结构化日志检索；日志中不得复制 Token、Cookie 或完整身份声明。

开发 fixture 只允许由 `scripts/bootstrap_local_identity.py` 在非生产测试 IdP 模式建立。脚本创建的组织和空间名称带 `Local Test`，不能作为客户数据或已发布资产使用。

M3 可显式选择[本地初始权限](M3_LOCAL_INITIALIZATION.md)：只在已迁移空库中为原本地管理员建立固定 39 项的独立角色，身份／权限／Audit／Outbox 同事务。选项默认不启用，不能补权既有数据库或恢复停用权限；真实 PostgreSQL 用例尚未执行，当前没有实际初始化或启动授权。
