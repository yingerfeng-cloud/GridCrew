# GridCrew M1：平台基础与核心领域模型实施计划

版本：V1.0  
状态：第 0—7 轮完成；实施完成，待独立验收；未进入 M2
开工日期：2026-09-20  
执行基线：`b3a623f`（M1 任务书下发），M0 整改截至 `76f117d`

## 1. 开工结论

- 当前分支为 `main`，开工前工作区干净，M0 独立验收通过且权威源哈希门禁通过。
- 已按 AGENTS.md 顺序复读文档索引、M1 正式任务书、架构基线、相关 ADR、PRD V2.2 第 11—13 章及开发计划 V2.2 第 7.1、8—10 章。
- M1 范围与已接受架构没有冲突，不需要新 ADR。身份会话、租户隔离、技术投递和文件一致性属于任务书授权内的实现设计。
- Keycloak、OIDC/JOSE 和 multipart 依赖已完成版本、许可证、Python 兼容性与供应链核查；精确版本、Python 包哈希和 Keycloak 多平台镜像摘要已冻结。
- 第 0 轮未实现业务实体、迁移、登录或 API；领域与迁移已在第 1 轮按计划完成。

权威执行文件仍是 [M1 正式任务书](GridCrew_M1_平台基础与核心领域模型正式任务书.md)。本计划负责拆解，不缩减任务书范围。

## 2. 冻结设计

| 主题 | 决定 | 设计依据 |
|---|---|---|
| 部署形态 | 继续模块化单体 API + 独立 Worker；增加 application 层和独立技术 event publisher，不拆业务微服务 | [M1 架构设计](../architecture/M1_ARCHITECTURE_DESIGN.md) |
| 浏览器认证 | 服务端 BFF Session；Authorization Code + PKCE；Token 不进入 localStorage/sessionStorage/URL | M1 架构设计第 2 节 |
| 服务认证 | client credentials；固定 issuer/audience/algorithms/JWKS allowlist；映射独立 ServiceIdentity | M1 架构设计第 2.3 节 |
| 身份源 | Keycloak 26.7.4 仅用于开发/CI；GridCrew DB 是 Tenant/成员/权限权威 | [M1 技术栈](../architecture/M1_TECH_STACK_BASELINE.md) |
| 租户隔离 | ActorContext + scoped Repository + PostgreSQL 非空 tenant/复合约束；M1 不启用 RLS | M1 架构设计第 3 节 |
| 权限 | AccessRole + 不可变 PermissionPolicyVersion + 固定 ABAC 条件；Position 不授予权限 | [API/权限矩阵](../architecture/M1_API_PERMISSION_MATRIX.md) |
| 事件 | PostgreSQL Outbox + 独立 publisher + Inbox/投影同事务；at-least-once，无 broker | M1 架构设计第 4 节 |
| 文件 | 10 MiB；txt/json/pdf；受限流式读取、暂存、摘要、元数据提交、最终对象提交与对账 | M1 架构设计第 5 节 |
| 恢复 | 短暂停写协调备份；GridCrew/Keycloak DB + S3 + SHA-256 manifest；只恢复至空隔离目标 | M1 架构设计第 6 节 |
| 数据模型 | 全局 Principal/ExternalIdentity 显式例外；其余业务对象租户化；M1 不建 Task/Release/Approval 表 | [M1 数据模型](../architecture/M1_DATA_MODEL.md) |

## 3. 分轮实施

### 第 0 轮：开工冻结

执行状态：已完成，提交 `100a60f`。

交付本计划、三份 M1 设计基线、技术栈增量基线、依赖锁定、状态与索引更新。门禁：基线、格式、锁定同步、许可证、安全扫描及 M0 非集成回归通过；提交后已进入并完成第 1 轮。

### 第 1 轮：领域与迁移

执行状态：已完成；真实 PostgreSQL、模型漂移和仓库全门禁均通过。

1. 新增 `gridcrew-application` 包与架构依赖测试；扩展纯 `gridcrew-domain`。
2. 按数据模型建立 SQLAlchemy tables、scoped Repository、Unit of Work 和线性 Alembic migrations。
3. 实现全局 Principal/ExternalIdentity 与 tenant-scoped 聚合、复合约束、乐观锁和不可变版本。
4. 冻结但不落业务表的 TaskContract、WorkflowExecutionReference、ApprovalContract、EmployeeRelease 与版本引用值对象。

门禁测试：

- `packages/py/domain/tests/test_m1_domain.py`
- `packages/py/application/tests/test_authorization_contracts.py`
- `tests/integration/test_m1_migrations.py`
- `tests/integration/test_m1_database_constraints.py`
- 架构导入边界与根 `uv sync --frozen`

计划提交：domain/application skeleton → migrations/models → repository/UoW/constraints → round report。

### 第 2 轮：真实身份

执行状态：已完成；真实 Keycloak、PostgreSQL、OIDC Token 与 Chrome 闭环均通过。

1. 为现有 PostgreSQL 初始化独立 Keycloak database/user；Compose 加入 digest 锁定的 Keycloak 与幂等初始化任务。
2. 完成 Settings 安全边界、真实 code+PKCE/state/nonce 登录、服务端 Session、CSRF、退出和当前主体 API。
3. 实现 service bearer 验证、JWKS 缓存/有界刷新、外部身份映射和成员启停检查。
4. 生产门禁拒绝 `start-dev`、测试 realm/主体和匿名回退。

门禁测试：

- `apps/api/tests/test_authentication.py`
- `apps/api/tests/test_session_csrf.py`
- `tests/integration/test_oidc_human_login.py`
- `tests/integration/test_oidc_service_identity.py`
- `tests/e2e/m1-login.spec.ts`

真实反例：签名、算法、issuer、audience、exp/nbf/iat、用途、state/nonce/PKCE、unknown kid、Keycloak 不可用、禁用身份、退出重放。

### 第 3 轮：授权与审计

执行状态：已完成；固定动作、策略校验/摘要、默认拒绝求值、真实 PostgreSQL 授权快照、拒绝安全审计与四角色基线已完成。租户、组织、空间、身份/成员/服务身份、角色/不可变策略版本/授权与撤销、岗位模板/岗位/DigitalEmployee，以及 Audit 范围只读 API 和持久化切片均通过真实数据库与完整授权矩阵门禁。

1. 构建 ActorContext、固定动作目录、PolicyVersion Schema 和默认拒绝授权器。
2. 实现租户、组织、空间、身份、角色/策略、岗位与 DigitalEmployee 用例及 API。
3. 所有成功业务修改同事务写 Audit + Outbox；拒绝使用独立 SecurityAudit。
4. 实现 tenant_admin/member/audit_reader/service_subject 基线和授予子集检查。

门禁测试：

- `packages/py/domain/tests/test_permission_policy.py`
- `tests/integration/test_m1_tenant_isolation.py`
- `tests/integration/test_m1_privilege_escalation.py`
- `tests/integration/test_m1_audit_atomicity.py`
- OpenAPI/TS 生成与错误契约

双租户矩阵覆盖 detail/list/count/cursor/search/nested relation/bulk/update/idempotency；任何遗漏阻止进入第 4 轮。

### 第 4 轮：技术事件

执行状态：已完成；真实 PostgreSQL 重复、乱序、竞争认领、崩溃重投、毒事件隔离和审计重放门禁均通过。

1. 实现 Outbox claim/lease/retry/isolation/replay 与独立 publisher 进程。
2. 实现 InboxReceipt、真实基础对象 projector 和 version checkpoint。
3. 冻结 ExecutionProjectionPort，不实现 Task 状态推进。
4. 增加积压、失败、重放、消费耗时和低基数指标。

门禁测试：`tests/integration/test_m1_outbox_delivery.py`、`test_m1_outbox_crash_recovery.py`、`test_m1_projection_ordering.py`，覆盖 consumer 已提交但 ack 前崩溃、竞争 publisher、重复、乱序、毒事件和审计重放。

### 第 5 轮：Artifact 与 Evidence

执行状态：已完成；真实 PostgreSQL + SeaweedFS 正常流水线、部分失败恢复、受控对账、跨租户与双端授权门禁均通过。

1. 实现 Artifact/Version、Evidence/Link、Upload 操作与同租户复合约束。
2. 实现流式大小限制、内容校验、SHA-256、S3 staging/finalize/reconcile 和不可变版本。
3. 实现逐次授权下载、安全响应头与双端 Evidence 关联授权。
4. 明确 `not_scanned`，不冒充恶意文件扫描。

门禁测试：`tests/integration/test_m1_artifact_pipeline.py`、`test_m1_artifact_failures.py`、`test_m1_evidence_authorization.py`，覆盖超限/空文件/类型伪装/路径穿越/错误摘要、S3 成功 DB 失败、DB 成功 finalize 失败、并发和重试。

### 第 6 轮：可用性与运维

执行状态：已完成；真实浏览器、真实指标/追踪敏感比对，以及独立 Compose 项目空目标恢复和恢复后重新登录均通过。

1. Web 完成登录/退出、租户选择、当前范围、基础对象轻量界面和 Artifact 上传—下载—Evidence 查看。
2. 增加授权、Outbox、Artifact 的 Trace/指标/真实看板查询与敏感值比对检查。
3. 完成开发身份、权限、事件重放、文件对账、备份与恢复手册。
4. 实现协调备份与空目标恢复命令，输出可复核 manifest。

门禁测试：`tests/e2e/m1-platform.spec.ts`、`tests/e2e/m1-restored-environment.spec.ts`、`tests/integration/test_m1_observability.py`、`tests/integration/test_m1_backup_restore.py`；恢复环境必须重新登录、越权拒绝并核验文件摘要。

### 第 7 轮：验收与收口

执行状态：已完成；最终干净克隆验证提交 `1e1eb46`，完整 M1 验收 0 skip，临时 Compose 项目、数据卷和克隆均已清理。

1. 实现 `python scripts/gridcrew.py verify-m1`，缺失真实依赖或出现 skip 必须非零退出。
2. 在全新克隆、全新 Compose project 和空数据卷执行锁定安装、迁移、M0 全量回归、M1-01—12、Worker 恢复、真实浏览器和隔离恢复。
3. 核对原 GridCrew/其他项目数据卷不变，清理本轮临时资源。
4. 形成 `GridCrew_M1_执行与验收报告.md`，更新状态为“实施完成，待独立验收”，然后停止，不进入 M2。

## 4. 验收追踪

| 验收项 | 实现轮次 | 自动化证据 | 人工/运行证据 |
|---|---:|---|---|
| M1-01 权威与架构 | 0—7 | baseline、import boundaries、lock/license | 源哈希与提交链 |
| M1-02 领域与迁移 | 1 | migration/constraint/domain tests | schema 与 downgrade 风险记录 |
| M1-03 人类与服务身份 | 2 | OIDC integration + browser | Keycloak issuer、主体映射回执 |
| M1-04 认证反例 | 2 | auth negative suite | JWKS 轮换/故障记录 |
| M1-05 租户与授权 | 3、5 | tenant/privilege/file isolation matrix | 两租户四角色 fixture 清单 |
| M1-06 审计与事务 | 3 | UoW failure injection | 成功/拒绝审计抽样，不含敏感值 |
| M1-07 投递与投影 | 4 | duplicate/order/crash/poison tests | publisher 重启与积压回执 |
| M1-08 文件与 Evidence | 5 | S3/DB partial failure suite | 对象 Key、checksum、权限回执 |
| M1-09 Web 与 API | 2—6 | contracts + Playwright | 登录到下载的真实闭环 |
| M1-10 可观测与配置 | 2—6 | secret/log/trace assertions | Jaeger/metrics 查询结果 |
| M1-11 备份与恢复 | 6—7 | isolated restore integration | manifest、耗时、恢复核对 |
| M1-12 回归与交付 | 每轮、7 | `check`、Smoke、integration、E2E、verify-m1 | 新克隆环境与清理记录 |

每一项在最终报告记录命令、提交、通过/失败/skip 数量和真实 ID。远程 CI 未实际运行时明确写“未运行”。

## 5. 质量门禁

每轮至少执行受影响单元/架构/集成测试、生成契约检查、Ruff、mypy、前端格式/Lint/类型和 `git diff --check`。每轮结束执行根 `python scripts/gridcrew.py check`；需要真实服务的轮次再执行对应 integration/E2E，不用单元 Mock 替代。

新增依赖必须：

1. 精确出现在所属 package；
2. 由 `uv.lock`/`pnpm-lock.yaml` 记录来源和 hashes；
3. 通过 license gate 和干净 `--frozen` 同步；
4. 有用途，不把未来依赖提前引入其他模块。

## 6. 风险与停止条件

| 风险 | 控制 | 停止条件 |
|---|---|---|
| OIDC issuer 的浏览器/public 与容器/backchannel 地址差异 | 分离受信任 endpoint 配置，只校验 canonical issuer | 必须关闭 issuer/audience 校验才能联通 |
| Authlib 1.8/httpx2 为新组合 | 精确锁定、真实 Keycloak 测试、故障反例 | 依赖不兼容 Python 3.13 或许可证门禁失败 |
| 多租户遗漏查询路径 | scoped Repository + 复合约束 + 自动生成测试矩阵 | 任何业务 API 需要无 scope 查询才能工作 |
| Outbox 演变成任务引擎 | publisher 只技术投递，正式等待/定时永远由 Temporal | 需要 DB polling 推进正式 Task/Approval |
| DB/S3 部分失败 | staging/finalize/reconcile、稳定 operation_id | 无法在不伪造原子性的情况下恢复 |
| 备份覆盖用户数据 | 显式隔离目标、非空拒绝、Compose project 标识 | 目标归属无法确认或会触及现有卷 |

若遇到正式任务书列明的权威冲突、架构变化、权限放宽、许可证不兼容、客户/生产数据风险，停止相应轮次并报告。M1 实施已收口，当前无阻断独立验收的问题。

## 7. 执行记录

### 第 1 轮：领域与迁移（2026-09-20）

- 新增纯 `gridcrew-domain` 实体/值对象及 `gridcrew-application` ActorContext、授权输入和 Repository/UoW 端口；架构测试禁止 Domain/Application 反向依赖适配器或身份 SDK。
- SQLAlchemy metadata 当前包含 M0 技术表和 31 张 M1 平台事实表；`0002`—`0004` 三段线性迁移覆盖身份租户、权限岗位、Artifact/Evidence、审计与技术事件，不建立 Task、Approval、EmployeeRelease 或第二套执行状态表。
- PostgreSQL 复合外键封闭租户关联；组织树触发器加租户级事务锁拒绝祖先环；ORM `version_id_col` 执行 compare-and-swap；策略/岗位模板版本、Evidence、Audit 和 Inbox 追加写，ArtifactVersion 与 Outbox 只开放受限技术字段变化。
- 本地 Compose 初始化分离 `gridcrew_migrator` 与 `gridcrew` 应用身份，新增隔离 `gridcrew_test`；API 不接收迁移凭据，由一次性 `migrate` 服务先完成升级。应用角色没有 DELETE 权限，且不能 UPDATE/DELETE 追加写事实。
- `artifact_evidence_links` 按第 0 轮 API 矩阵补充稳定 ID 和只追加撤销状态；关系事实、版本引用及双方同租户约束保持不变。

验证证据：

- `python scripts/gridcrew.py check`：通过；64 项非集成 Python 测试、7 项前端测试、构建、Ruff、strict mypy、密钥扫描、382 个 Node/69 个 Python 包许可证门禁和严格源基线全部通过。
- 隔离 PostgreSQL 18.4（锁定摘要 `sha256:882236…a382`）执行完整 integration 标记集：8 passed、1 skipped；skip 是未启动完整 API 时既有 M0 跨服务 Smoke 的显式环境前置，不属于第 1 轮数据库门禁。
- `alembic check`：`No new upgrade operations detected`；已实测空库→head、M0→M1、M1→M0→M1，以及跨租户引用、Repository 越界、组织祖先环、服务主体类型、乐观锁、不可变版本和数据库角色权限反例。
- Docker Hub/GCR 首次拉取出现 TLS 超时，改从 AWS 公共缓存取得同一官方镜像摘要后继续；临时数据库使用 tmpfs，验收后容器已删除，未创建或修改现有项目卷。

### 第 2 轮：真实身份（2026-09-20）

- Compose 新增 digest 锁定的 Keycloak 26.7.4、独立 Keycloak database/user 和幂等 `keycloak-init`；realm 模板不保存真实 Secret，初始化任务更新浏览器客户端、映射服务客户端、未映射服务反例客户端及两个测试用户。
- API 实现 Authorization Code + PKCE/state/nonce、一次性登录事务、固定 issuer/audience/algorithm 的 ID/Access Token 验证、有界 JWKS 刷新、服务端 Session、CSRF、精确 Origin/CORS、租户选择和先本地后 IdP 的退出。
- 外部身份只能映射已有 Principal；人类主体和服务主体每次请求均重新检查启用状态与 TenantMembership。受控本地引导脚本显式建立测试映射，生产和未启用测试 IdP 时拒绝运行。
- Web 新增真实身份/租户页面；健康页状态修改使用会话 CSRF。Uvicorn 原始访问日志关闭，结构化日志只记录 route template，避免 OIDC 回调 `code/state` 查询串落盘。
- 集成夹具显式分离 `GRIDCREW_TEST_DATABASE_URL` 迁移身份与 `GRIDCREW_TEST_APP_DATABASE_URL` 应用身份，防止用高权限连接掩盖认证存储权限问题。

验证证据：

- 完整非集成 Python：88 passed、11 deselected；Web 组件：5 passed；Ruff format/check、strict mypy、ESLint、生产构建、密钥扫描和 382 个 Node/69 个 Python 包许可证门禁通过。
- 隔离 Keycloak 初始化连续运行成功；完整 integration 标记集：10 passed、1 skipped。skip 是未启动完整 M0 API/Worker/S3/Temporal 时既有平台 Smoke 的显式前置条件；本轮两项真实 OIDC 集成均执行并通过。
- 人类身份走真实 Keycloak 登录页面、Authorization Code 交换和 PKCE/nonce，随后用最小权限应用连接创建并撤销 Session；服务身份走真实 client credentials，独立且有效但未映射的第二客户端被拒绝，已映射服务被禁用后立即拒绝。
- 本机 Chrome 真实执行登录—当前租户—退出：1 passed；API 日志抽查只含 `/auth/callback` route template，不含授权码或 state。

### 第 3 轮：授权与审计（2026-09-21）

- 已完成固定动作目录、策略结构/摘要/默认拒绝求值器、真实 PostgreSQL 授权快照、独立拒绝 SecurityAudit 和四角色本地基线；平台租户、组织、空间完成授权 CRUD 垂直切片。
- 身份切片新增 Principal/用户查询与租户成员启停、组织/空间成员绑定启停、ServiceIdentity 创建/查询/启停；外部 issuer 只能来自服务配置，租户来自认证主体，响应、Audit 和 Outbox 均不暴露 `credential_ref`。
- `organization_memberships`、`workspace_memberships` 与 `role_assignments` 补齐数据库级版本列、正数约束和 ORM compare-and-swap 配置，使冻结 API 的 `expected_version` 在真实持久化层生效。
- ServiceIdentity 创建在同一事务内按 Principal → TenantMembership → ExternalIdentity/ServiceIdentity 的外键层次显式刷新；创建或禁用后，既有 AuthenticationStore 立即按权威事实接受或拒绝服务主体。
- 平台和身份持久化共用幂等锁、结果重放与 Audit/Outbox 追加写组件；同一幂等键不产生第二份业务事实或技术事件。

当前验证证据：

- `python scripts/gridcrew.py check`：通过；105 项非集成 Python 测试、8 项前端/TypeScript 测试、Ruff、strict mypy（97 个源文件）、OpenAPI/TypeScript 可重复生成、构建、密钥扫描、许可证和严格源基线全部通过。
- 隔离 PostgreSQL 联合执行迁移、约束、双租户平台切片、审计原子性与身份成员切片：10 passed；`alembic check` 返回 `No new upgrade operations detected`。
- 身份真实集成覆盖跨租户 detail/list 拒绝、成员绑定与停用、陈旧版本拒绝、幂等重放、服务身份创建/禁用后认证即时失效、成功变更 Audit/Outbox 数量及敏感凭据不落事件。
- API/契约回归：29 passed；服务身份客户端不能提交 issuer/tenant，响应契约没有 credential 字段，新增端点已经进入 OpenAPI 和 TypeScript 生成物。

角色/策略检查点增量：

- 新增 AccessRole、PermissionPolicy/不可变版本和 RoleAssignment 的授权用例、真实 PostgreSQL 持久化及 API；角色创建锁定明确策略版本，策略推进 `current_version` 不静默改变既有角色权限。
- 公共管理面逐动作、逐范围执行 grant-subset：拒绝组织范围扩大到租户、拒绝授予调用者不具备的动作，并关闭自授权、`tenant_admin` 同级授权、系统基线修改及 `role/policy/role_assignment:manage` 再委派。
- 权限变更请求强制非空 reason；成功事实、Audit 与 Outbox 同事务写入，提权拒绝进入独立 SecurityAudit。RoleAssignment 的主体/角色/有效范围使用 `UNIQUE NULLS NOT DISTINCT` 防止不同幂等键创建重复授权。
- `python scripts/gridcrew.py check`：通过；108 项非集成 Python 测试、8 项前端/TypeScript 测试、Ruff、strict mypy（102 个源文件）、OpenAPI/TypeScript 可重复生成、构建、安全、许可证和严格源基线全部通过。
- 第 3 轮联合隔离 PostgreSQL 回归：11 passed；覆盖迁移往返、双租户、身份成员、事务审计、策略版本、授权即时生效/撤销、范围扩大、自授、同级管理员、重复授权和陈旧版本反例；`alembic check` 无模型漂移。
- 角色/策略 API 与契约回归：32 passed；客户端不能提交 authority tenant，权限修改缺少 reason 会被拒绝，新增路由和模型已进入生成契约。

岗位/数字员工检查点增量：

- 新增 PositionTemplate 稳定对象及不可变版本、组织内 Position 与 DigitalEmployee 的授权用例、真实 PostgreSQL 持久化和 API；Position 明确锁定模板版本且不承载 AccessRole，模板新增版本不会静默改变已有岗位。
- DigitalEmployee 创建独立 `digital_employee` Principal 与 TenantMembership，只接受当前租户有效 human owner 和有效 Position；M1 `active_release_id` 始终为空，未生成 EmployeeRelease 或发布入口，也不自动产生 RoleAssignment。
- 岗位与数字员工列表按授权快照裁剪组织范围；跨租户 owner 被拒绝。数字员工停用同步停用本租户成员资格，授权加载器同时检查员工状态，既有角色授权立即失效；全局 Principal 保持有效，避免未来跨租户成员关系被误伤。
- 岗位模板、岗位和员工修改强制 reason，并与 Audit/Outbox 同事务；幂等重放不产生重复事实或事件，乐观锁拒绝陈旧员工更新。
- `python scripts/gridcrew.py check`：通过；110 项非集成 Python 测试、8 项前端/TypeScript 测试、Ruff、strict mypy（106 个源文件）、OpenAPI/TypeScript 可重复生成、构建、安全、许可证和严格源基线全部通过。
- 第 3 轮联合隔离 PostgreSQL 回归：13 passed、3 skipped；三项 skip 均需要本检查点未启动的真实 Keycloak 登录凭据或完整 API 跨服务地址。新增岗位/员工用例覆盖模板不可变、版本钉住、组织范围裁剪、跨租户 owner、主体映射、无隐式角色、停用即时失权、审计理由与幂等事件计数。
- API/契约回归：34 passed；客户端不能提交 tenant、role 或 release authority 字段，`active_release_id` 只读且可空，新增路由和模型已进入生成契约。

Audit 只读检查点增量：

- `audit_events` 增加可空 organization/workspace 授权范围和同租户复合外键；所有既有成功修改通过同一 `append_change` 路径同时把范围写入 Audit 与 Outbox。历史租户级事件保持空范围，不会被误判为组织级可见。
- 新增只读 Audit 列表/详情 API，支持 actor、action、object type、organization、workspace 和带时区时间窗筛选；没有任何 Audit 写、改、删 HTTP 方法。列表 total 与 cursor 只基于授权后结果。
- tenant 范围读者可读本租户事件；organization 范围读者只读该组织及其展开 workspace 的事件，不能读同租户其他组织或租户级事件；跨租户详情统一不存在。
- `python scripts/gridcrew.py check`：通过；111 项非集成 Python 测试、8 项前端/TypeScript 测试、Ruff、strict mypy（111 个源文件）、OpenAPI/TypeScript 可重复生成、构建、安全、许可证和严格源基线全部通过。
- 第 3 轮联合隔离 PostgreSQL 回归：14 passed、3 skipped；三项 skip 均需要本检查点未启动的真实 Keycloak 登录凭据或完整 API 跨服务地址。Audit 集成额外核对分页不重复、受控筛选、组织/空间范围和 Audit/Outbox 范围逐条一致。
- `alembic check` 返回 `No new upgrade operations detected`；迁移空库→head、M0→head 和回退往返均进入联合回归。

第 3 轮授权矩阵收口：

- 四角色动作定义上移为 application 层唯一 `BASELINE_ROLE_ACTIONS`；本地身份初始化和正式矩阵测试复用同一权威值，避免脚本与服务边界各维护一份权限清单。
- 两租户四角色矩阵执行 22 个代表性判定：tenant_admin 的租户内管理、member 的组织内读取、audit_reader 的范围审计/Evidence 读取、service_subject 的空间内 Artifact/Evidence 能力均按预期允许；同租户范围越界、未授动作、IAM/审计提权和跨租户访问全部默认拒绝，拒绝数量与 SecurityAudit 逐条一致。
- detail/list/count/cursor 和跨租户 UUID 由租户隔离、岗位与 Audit 集成覆盖；nested relation 由组织/空间成员集成覆盖；update、乐观锁与 idempotency 由平台、身份、角色/策略和员工集成覆盖。冻结 API 没有 search 或 bulk 入口，本轮明确记为不适用，不以未实现能力冒充覆盖。
- 第 3 轮最终隔离 PostgreSQL 套件：15 passed、3 skipped；三项 skip 分别要求本轮收口未启动的真实 Keycloak 人类凭据、服务客户端和完整跨服务 API 地址，不属于授权/审计数据库门禁。
- 最终 `python scripts/gridcrew.py check`：111 项非集成 Python 测试、8 项前端/TypeScript 测试、Ruff、strict mypy（112 个源文件）、契约可重复生成、生产构建、安全扫描、许可证和严格源基线全部通过。

### 第 4 轮：技术事件（2026-09-21）

- 新增独立 `gridcrew-event-publisher` 工作区进程；publisher 只依赖 PostgreSQL 技术投递，不连接 Temporal，也不建立 Task、Approval、定时或补偿状态。
- Outbox 使用 `FOR UPDATE SKIP LOCKED`、有界租约、指数退避和最大尝试次数；多 publisher 竞争不会重复认领，租约过期可由其他实例恢复。
- 显式基础对象 consumer 在单一事务写不可变 InboxReceipt 与 ProjectionCheckpoint；重复 event 无副作用，乱序旧版本记录 `ignored_stale`，不覆盖新版本。
- 毒事件到达上限进入 `quarantined`。受控 `gridcrew-event-replay` 只允许目标租户的有效 human 租户管理员操作，只重置技术投递字段且在同一事务追加 AuditEvent；事件 envelope 与 payload 仍由数据库触发器保护。
- 冻结 `TrustedExecutionFact` 与 `ExecutionProjectionPort`；保留完整 `WorkflowExecutionReference`，M1 没有实现 Task 状态推进或 HTTP 执行入口。
- 新增 backlog、delivery outcome、failure、replay 和 duration 指标；指标只使用 status/outcome 低基数标签，日志不写事件 payload。

验证证据：

- 第 4 轮隔离 PostgreSQL 门禁：3 passed；覆盖正常持久化投递、双 publisher 竞争、consumer 提交后 ack 前崩溃、租约恢复、重复消费、乱序、旧版本拒绝、毒事件退避/隔离、受控重放、payload 不变及 AuditEvent 内容。
- M1 联合 integration 标记套件：18 passed、3 skipped；三项 skip 仍分别要求未在本检查点启动的真实 Keycloak 人类凭据、服务客户端和完整跨服务 API 地址，不属于第 4 轮事件门禁。
- `python scripts/gridcrew.py check`：115 项非集成 Python 测试、8 项前端/TypeScript 测试、Ruff、strict mypy（120 个源文件）、OpenAPI/TypeScript 可重复生成、生产构建、安全扫描、382 个 Node/69 个 Python 包许可证和严格源基线全部通过。

### 第 5 轮：Artifact 与 Evidence（2026-09-21）

- 新增 Artifact 应用与持久化切片、REST/OpenAPI/TypeScript 契约：成果创建/列表/详情、不可变版本列表与 multipart 上传、逐次授权下载、Evidence 追加创建/列表/详情，以及 ArtifactEvidenceLink 创建和追加撤销。API 不返回 S3 object key 或 staging key。
- 上传按分块计数执行 10 MiB 有界限制，服务端计算 SHA-256；仅接受扩展名、声明类型与实际内容一致的 UTF-8 文本、可解析 JSON 和 PDF 签名文件。空文件、超限、类型伪装、路径穿越、错误摘要均有反例。
- S3 使用 tenant-bound deterministic staging key，数据库事务写 pending ArtifactVersion、独立 Evidence/Link、Audit 与 Outbox；finalize 后重新核对 S3 size、media type 和 `sha256` 元数据，才标记 available/committed。并发上传序列化分配版本，较早请求晚完成不会回退 current_version。
- 上传自动 Evidence 保存真实系统校验，恶意文件扫描明确为 `not_scanned`；用户独立创建的 Evidence 明确为 `unverified`，用户声明与系统核验字段分离，不伪造 Task/Run 引用。
- 下载每次重新授权并重新计算正文 SHA-256，响应强制 attachment、生成式安全文件名、`nosniff` 和 `no-store, private`。Artifact/Evidence 关联创建与撤销除动作权限外分别检查两端读取权限，不通过关联传播文件访问权。
- 新增 tenant-bound 受控对账命令与[运行手册](../runbooks/ARTIFACT_EVIDENCE.md)：只允许有效 human tenant_admin 对一个已知 operation 恢复 `pending_storage`，逐对象核验后追加 `artifact:reconcile` AuditEvent；不扫描桶、不通配删除、不建立第二套任务状态机。
- `projection_checkpoints` 主键补入 `aggregate_type`，避免 Artifact 与 ArtifactVersion 共享聚合 UUID 时发生 checkpoint 碰撞；ArtifactVersion 增加显式扫描状态，Evidence 增加同租户组织/空间授权范围。

验证证据：

- 第 5 轮真实 PostgreSQL + SeaweedFS 联合门禁：4 passed；覆盖真实上传/下载与摘要、自动 Evidence、`not_scanned`、幂等重试、并发版本、S3 staging 成功后数据库失败重试、数据库提交后 finalize 失败的受控对账、范围列表裁剪、双端关联授权、跨租户不可见和追加撤销。
- API/契约回归验证 multipart 分块入口不暴露存储 key，下载安全响应头完整；OpenAPI 与 TypeScript 契约已重新生成。
- 单元反例覆盖空文件、超限、错误扩展名/媒体类型、非法 UTF-8、无 PDF 签名、无效 JSON、路径型文件名和错误预期摘要。
- M1 联合 integration 回归：22 passed、3 skipped；skip 仍分别要求未在本停点启动的真实 Keycloak 人类凭据、服务客户端和完整跨服务 API 地址，不属于第 5 轮 PostgreSQL/S3 门禁。`alembic check` 返回 `No new upgrade operations detected`。
- `python scripts/gridcrew.py check`：130 项非集成 Python 测试、8 项前端/TypeScript 测试、Ruff、strict mypy（132 个源文件）、OpenAPI/TypeScript 可重复生成、生产构建、安全扫描、382 个 Node/69 个 Python 包许可证和严格源基线全部通过。远程 CI 本轮未运行，不以本地结果冒充远程证据。

### 第 6 轮：可用性与运维（2026-09-21）

- Web 在真实 BFF Session 上提供登录/退出、租户选择、服务端授权候选范围、组织/空间、Artifact 创建与不可变版本上传/下载、Evidence 台账和受 `system:diagnose` 保护的实时指标视图；没有引入静态业务数据或客户端授权判断。
- 新增当前授权范围和运维指标 API/OpenAPI/TypeScript 契约。HTTP 授权结果、Artifact 操作耗时/结果及 Outbox 投递批次进入 OTLP；Prometheus 查询适配器只接受受信任部署地址、限制响应大小/样本数并过滤为 GridCrew 低基数安全标签。
- 真实敏感标记比较覆盖指标、Jaeger Trace、Audit/SecurityAudit/Outbox/Evidence、API 容器日志和 Web 构建，未发现 Token 片段、文件名或正文泄漏；指标视图查询真实 Collector 数据而非固定统计值。
- 新增协调备份/恢复命令和 IAM、备份恢复手册。命令只从环境读取凭据，停写后导出 GridCrew/Keycloak PostgreSQL 与 S3，生成逐库/逐对象 SHA-256 manifest；恢复默认拒绝源目标指纹相同、非空数据库/桶、损坏 archive 和重复回执。
- 恢复演练使用独立 Compose 项目、网络及全新 PostgreSQL/S3 数据卷。备份 ID `ab53e157-c97e-43a3-a288-7abac0329b0c`：33 张 GridCrew 表、100 张 Keycloak 表、schema `0009_artifact_security_scope`、6 个对象/240 bytes；备份 0.898 秒，恢复及逐表/逐对象核验 1.319 秒。该结果只代表本机 M1 测试数据，不构成生产 RPO/RTO 承诺。
- 恢复环境使用全新浏览器 Session 重新登录恢复的 Keycloak，读取恢复租户/组织/空间和 Evidence，下载历史 ArtifactVersion 并与 manifest SHA-256/大小一致；普通成员执行管理员写入返回 `403 GC-AUTHZ-DENIED`。Evidence 关联无孤儿，Outbox/Inbox 去重键无重复，非空目标二次恢复被拒绝。

验证证据：

- `tests/e2e/m1-platform.spec.ts`：1 passed；真实管理员登录、范围、上传、Evidence、下载正文/摘要、退出及成员越权拒绝闭环通过。
- `tests/integration/test_m1_observability.py`：1 passed；真实 Collector/Jaeger/PostgreSQL/容器日志/前端构建敏感比对通过。
- `tests/integration/test_m1_backup_restore.py`：1 passed；停写一致备份、独立空目标恢复、行数/关联/去重/对象摘要及非空目标拒绝通过。
- `tests/e2e/m1-restored-environment.spec.ts`：1 passed；恢复后的重新登录、范围、Evidence、历史文件摘要和越权拒绝通过。
- `python scripts/gridcrew.py check`：134 项非集成 Python、8 项前端/TypeScript 测试、契约可重复生成、Ruff、strict mypy（140 个源文件）、生产构建、安全扫描、382 个 Node/69 个 Python 包许可证和严格源基线全部通过。远程 CI 未运行，不以本地结果冒充远程证据。

### 第 7 轮：验收与收口（2026-09-21）

- 新增不可跳过的 `python scripts/gridcrew.py verify-m1` 验收编排及 CI 集成门禁；必需服务、真实依赖或测试出现 skip 时均非零退出。
- 在提交 `1e1eb46` 的全新临时克隆、独立 `gridcrew-m1-round7` Compose project 和空 PostgreSQL/SeaweedFS 卷中完成锁定依赖、构建、迁移、全门禁、真实身份/租户/授权/事件/Artifact 集成、M0 Temporal Smoke、Worker 恢复及真实浏览器闭环。
- 在自动创建的空 `gridcrew-m1-round7-restore` 隔离目标完成 GridCrew/Keycloak PostgreSQL 与 S3 协调备份、恢复、逐表/逐对象校验和恢复后重新登录；恢复项目自动清理，源项目随后显式带卷清理。
- 最终 `verify-m1`：144 项非集成 Python、8 项前端/TypeScript、26 项真实 M0/M1 集成、1 项独立备份恢复集成、3 项源环境 Playwright 和 1 项恢复环境 Playwright 全部通过，0 skip；严格基线、Ruff、mypy、Secret 和许可证门禁通过。
- 最终 Smoke Workflow ID `gridcrew-smoke-6a0bc590-bd5c-4e4d-bdc2-9b03eac8c2f2`，Run ID `01a0c45c-c86d-743d-96ec-cfe2c342f002`；Worker 恢复 Workflow ID `gridcrew-smoke-3e3f68da-a935-4800-ac21-811844fcac8a`，Run ID `01a0c45c-d9d8-74f6-b157-e3312802b132`。
- 验收收据 backup ID `af3cbe7e-f9e4-4059-90ad-2ba918519ad3`：schema `0009_artifact_security_scope`、33 张 GridCrew 表、100 张 Keycloak 表、1 个对象且摘要一致；备份 0.821 秒、恢复 1.196 秒、总验收 142.306 秒；未保留敏感归档。
- 最终清理后 Docker 容器与卷清单恢复到验收前基线；既有 `gridcrew-m1-round3a-postgres-1` 仍为原容器 `22274f5441c1` 且健康。远程 CI 未运行，不以本地成功冒充远程证据。

完整证据、问题修复链与 M1-01—12 对照见[执行与验收报告](GridCrew_M1_执行与验收报告.md)。

停点：M1 第 0—7 轮实施完成，状态为“实施完成，待独立验收”。当前停止，不进入 M2。
