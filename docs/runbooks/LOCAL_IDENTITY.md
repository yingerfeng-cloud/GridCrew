# 本地身份与 OIDC

本手册只适用于开发和 CI。Keycloak 本地 realm、固定测试用户和 `start-dev` 模式不得用于生产；GridCrew PostgreSQL 仍是租户、成员与服务身份状态的权威。

## 1. 初始化本地 IdP

先按根 README 准备 `.env`，把所有 `change-me` 替换为仅供本机使用的值，然后启动并迁移：

```bash
python scripts/gridcrew.py up
python scripts/gridcrew.py migrate
```

`keycloak-init` 会幂等更新 `gridcrew-local` realm、浏览器客户端、两个 client-credentials 客户端和两个测试用户。再次运行不会创建重复对象：

```bash
docker compose --env-file .env -f infra/compose/compose.yaml run --rm keycloak-init
```

命令末尾输出 `gridcrew-local-service` 的 service-account-user JSON；其中 `id` 是受控引导所需的服务主体 `sub`。它不是密钥，可以记录为本地验收输入。

## 2. 建立 GridCrew 映射

IdP 主体不会自动获得 GridCrew 租户或权限。使用上一步的服务主体 ID 显式建立本地租户、成员和外部身份映射：

```bash
GRIDCREW_OIDC_ENABLE_TEST_PROVIDER=true \
python scripts/bootstrap_local_identity.py \
  --human '22000000-0000-4000-8000-000000000001=Local Admin=local-admin@gridcrew.invalid' \
  --human '22000000-0000-4000-8000-000000000002=Local Member=local-member@gridcrew.invalid' \
  --service-subject '<service-account-user id>'
```

脚本使用当前 `.env` 中的数据库和 issuer 配置，可重复执行；它同时建立 `tenant_admin`、`member`、`audit_reader`、`service_subject` 四类不可变基线策略，并只给固定本地管理员、普通成员和映射服务主体分配相应角色。为真实浏览器闭环，它还建立名称带 `Local Test` 的测试组织与 Artifact 空间；这些对象明确是开发 fixture，不代表客户数据或已发布资产。生产环境或未启用测试 IdP 时会拒绝运行。未知主体不会即时注册，未映射、禁用或失去成员关系的主体始终拒绝访问。

## 3. 登录与验证

M3 创作权限不属于上述自动基线。[M3 本地初始权限](M3_LOCAL_INITIALIZATION.md)提供显式首次空库选项，普通脚本重跑不会补授该角色。本次专用基础服务已按单独授权完成首次赋权和实际回读，当前非空持久库不能再次初始化。后续使用[本地应用准备入口](M3_APPLICATION_PREPARATION.md)承接原数据与当前来源；单 API 后来已单独获准启动，真实人类／服务登录与未映射拒绝见[执行记录](../tasks/GridCrew_M3_S3_单API真实登录与受保护资产核对执行记录.md)。模型、校准、Worker 和前端预览保持关闭。

根 README 的普通开发栈使用 <http://127.0.0.1:5173/account>，以 `.env` 中的本地管理员用户名和密码完成登录。本次 M3 具体环境按应用计划的独立地址与原受控开发凭据运行，前端尚未启动。登录后应看到 `GridCrew Local` 当前租户；退出会先撤销 GridCrew 服务端 Session，再跳转到 IdP 退出。

浏览器只持有 HttpOnly 不透明 Cookie；Token 不进入浏览器存储。Cookie 状态修改同时要求精确 Web Origin 和 `X-CSRF-Token`。API 结构化日志只记录 route template，不记录 OIDC 回调查询串。

## 4. 真实回归

认证集成测试要求显式的隔离数据库；迁移身份与应用身份必须分开：

- `GRIDCREW_TEST_DATABASE_URL`：`gridcrew_test*` 数据库的迁移身份。
- `GRIDCREW_TEST_APP_DATABASE_URL`：同一隔离数据库的最小权限应用身份。
- `GRIDCREW_TEST_MIGRATION_DATABASE_URL`：OIDC fixture 建表与清理身份。
- `GRIDCREW_TEST_KEYCLOAK_URL` 及各本地测试 client/user secret：真实 Keycloak 输入。

测试会拒绝非 `gridcrew_test*` 数据库，并只清理由自身创建或固定本地引导 ID 标识的数据。浏览器测试还需显式设置 `GRIDCREW_E2E_AUTH=true`；否则按环境前置条件跳过，不可计作 M1 身份验收通过。
