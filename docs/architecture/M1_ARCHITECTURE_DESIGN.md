# GridCrew M1 平台基础架构设计

状态：M1 第 0 轮冻结；第 2 轮实现核对通过
日期：2026-09-20  
依据：[M1 正式任务书](../tasks/GridCrew_M1_平台基础与核心领域模型正式任务书.md)

本文落实已有架构决策，不新增或替代 ADR。若后续实现需要改变 Temporal、租户、领域身份、Artifact/Evidence 或 Gateway 边界，必须停止并按任务书申请架构决策。

## 1. 模块与依赖

```text
apps/web
  └─ generated contracts + UI components

apps/api                         HTTP、Cookie、OIDC 重定向、Composition Root
  ├─ application                用例、端口、UoW、授权编排
  │   ├─ domain                 纯领域对象、值对象、策略
  │   └─ contracts              跨边界 Pydantic 契约
  ├─ persistence                SQLAlchemy、Repository、UoW、Outbox/Inbox
  ├─ object_store               S3 暂存、提交、读取和删除适配器
  ├─ observability              日志、Trace、Metrics
  └─ temporal_workflows         只复用稳定执行引用契约与 M0 Smoke

event publisher process         只负责技术事件投递和持久化消费
  ├─ application ports
  └─ persistence

workers/*                       保留 M0 Worker 与 Task Queue 边界
```

第 1 轮新增 `gridcrew-application` 工作区包。领域实体、授权动作和不变量进入 `gridcrew-domain`；用例、Repository/UoW/ObjectStore/EventPublisher 等端口进入 application；SQLAlchemy 模型与实现留在 persistence；FastAPI、Cookie、OIDC HTTP 客户端和路由只在 API 驱动适配器。M1 不为每个实体拆微服务，不引入 Redis 或消息中间件。

强制依赖方向：

```text
domain <- application <- driving/driven adapters <- composition root
```

- Domain 不依赖 Pydantic、FastAPI、SQLAlchemy、Authlib、JOSE、Temporal 或 S3 SDK。
- Application 不依赖 FastAPI、SQLAlchemy、Keycloak 或 boto3；跨边界数据使用领域值对象或 application DTO。
- API 不直接编写 SQL，不从 Worker 导入实现。
- Persistence 和 Object Store 不反向导入 API。
- Temporal Workflow 仍禁止普通数据库、S3、HTTP、系统随机数和非确定时间 I/O。
- M1 不实现 Model Gateway、Tool Gateway 或客户 Connector；只建立可供这些边界复用的 ActorContext 与授权端口。

## 2. 身份与会话

### 2.1 身份源边界

开发和 CI 使用一个 Keycloak realm 验证标准 OIDC。Keycloak 只签发和验证外部身份：

- GridCrew Tenant、Organization、Workspace、成员状态、角色和数据范围只由 GridCrew PostgreSQL 决定；
- Keycloak realm、group、role 不直接映射为 GridCrew Tenant 或 AccessRole；
- 外部身份稳定键是规范化 issuer 与 subject 的组合，email/username 只作为可变档案；
- 同一个外部主体可加入多个 GridCrew Tenant；每次请求重新检查成员关系；
- 人类、服务身份和数字员工均映射独立 Principal，不共享管理员主体。

本地验收固定一个 realm、两个人类测试主体和至少两个 client-credentials 服务主体。realm、client 与主体通过幂等初始化脚本建立；密码和 client secret 只从环境读取，不进入 realm 模板、Git、日志或报告。

### 2.2 浏览器 BFF 会话

M1 采用单一的服务端 BFF 会话方案，不实现并行 SPA Token 方案。

```text
Browser -> GET /auth/login
        -> OIDC Authorization Code + PKCE + state + nonce
IdP     -> GET /auth/callback
API     -> 校验 state/nonce/PKCE、issuer/audience/签名/时间
        -> 映射 ExternalIdentity -> Principal
        -> 创建服务端 Session -> Set-Cookie: gridcrew_session=<opaque>
Browser -> Cookie 调用 API；Access/Refresh/ID Token 不进入浏览器存储
```

- 原始 session ID 使用密码学随机值，数据库只保存 SHA-256；Cookie 为 HttpOnly、SameSite=Lax、Path=/，生产环境 Secure。
- 登录事务是短期、一次性记录，保存 state/nonce/PKCE verifier 的摘要或受控值，并以额外的 HttpOnly 浏览器绑定 Cookie 防止回调被另一浏览器消费。
- 会话只保存 Principal、选中 Tenant、创建/活动/绝对过期时间和安全元数据，不保存 OAuth Access/Refresh Token；回调完成后丢弃交换所得 Token。
- `GET /api/v1/me` 返回当前身份、已选租户和短期 CSRF Token。CSRF 原值不入库，只保存会话绑定摘要；所有 Cookie 鉴权的状态修改接口和退出接口要求 `X-CSRF-Token`。
- 会话空闲超时默认 30 分钟、绝对时长默认 8 小时，均可配置并有上限；认证或成员禁用后请求立即失败，不依赖旧会话中的角色快照。
- `POST /auth/logout` 先撤销 GridCrew Session，再按 IdP 能力执行 RP-Initiated Logout；本地会话撤销成功不依赖 IdP 可用性。
- 响应使用 `Cache-Control: no-store`；Token、授权码、state、nonce、session 和 CSRF 值不得写入日志、Trace、URL 查询回显或前端持久化。
- Uvicorn 原始访问日志关闭，由 GridCrew 结构化中间件只记录 route template；因此回调 URL 中的 `code`、`state` 和其他查询参数不会落入访问日志。

浏览器与 API 在开发环境为不同端口，因此 CORS 仅允许配置中的精确 Web origin、允许凭据，并显式列出方法和请求头。通配来源与凭据组合永久禁止。
Cookie 鉴权的状态修改请求还必须同时通过精确 `Origin` 检查和 CSRF 校验；Bearer 服务调用不复用浏览器 CSRF 机制。

### 2.3 服务主体

服务调用使用 OIDC client credentials。API 只接受配置的 issuer、固定 JWKS/发现端点、算法白名单和 API audience；验证 signature、`iss`、`aud`、`exp`、`nbf`、`iat`、`sub` 和 Token 用途。未知 `kid` 只触发一次受限 JWKS 刷新；刷新失败时关闭访问，不使用旧的永久授权结果。

服务 Token 的 `(issuer, sub)` 必须映射到已启用 ServiceIdentity 和 TenantMembership。Token 内角色、租户或任意 URL 不直接成为授权事实。client secret 由 IdP 和部署密钥边界管理，GridCrew 仅保存凭据引用和允许用途。

### 2.4 开发 URL 与生产边界

- 浏览器可见 issuer 固定为 `http://127.0.0.1:8081/realms/gridcrew-local`；只用于开发/CI。
- 容器内 OIDC metadata、token 和 JWKS 端点允许使用单独的受信任 backchannel 配置，但校验的 canonical issuer 必须仍是浏览器可见 issuer。
- 端点来自部署配置，不从未验证 Token、请求参数或动态 issuer 拼接获取。
- 生产必须使用 HTTPS、明确 hostname、生产 IdP 和受控 Secret；`start-dev`、测试 realm 初始化及固定测试主体必须被配置门禁拒绝。

## 3. 租户与授权

### 3.1 ActorContext

认证适配器产生最小 `AuthenticatedPrincipal`，application 根据数据库事实构建 `ActorContext`：

```text
principal_id / actor_type / authentication_method
tenant_id / membership_id / organization_scope / workspace_scope
policy_versions / correlation_id / trace_id
```

HTTP Header、请求体、Prompt、Keycloak role 和前端按钮都不能直接构造 ActorContext。选租户请求只表达意图；服务端确认主体仍为启用成员后更新 Session。

### 3.2 M1 隔离策略

M1 采用三层防线：

1. Application 的每个用例必须接收 ActorContext 和授权动作，默认拒绝；
2. Repository API 要求 TenantScope，不提供租户业务对象的无范围查询；
3. 数据库通过非空 `tenant_id`、复合唯一键/外键、CHECK 和不可变规则阻止跨租户关联。

M1 不启用 PostgreSQL RLS。原因是当前任务书允许等效强制隔离，而连接池中的 RLS 上下文如果实现不完整会产生更隐蔽的越权风险。本轮以受限数据库身份、不可绕过 Repository、数据库复合约束和全路径双租户反例验收；M6 再评审 RLS 作为额外防线。该选择不降低 API、列表、统计、关联、下载或幂等缓存的租户隔离要求。

### 3.3 授权计算

```text
allow = principal enabled
    AND membership enabled
    AND role grants action
    AND assignment scope contains resource scope
    AND all applicable policy conditions pass
    AND no explicit deny
```

未知 action/resource/condition、损坏策略、缺失范围和策略加载失败均拒绝。PolicyVersion 使用固定 JSON Schema，只支持预定义运算符，不执行字符串表达式或用户代码。Position/PositionTemplate 不参与权限计算。

角色或策略修改前，授权服务计算授予者是否拥有全部待授动作及不小于目标的范围；禁止通过创建角色、绑定策略、修改 scope 或自我授权间接提权。租户所有权转移、授予同级管理员、全租户导出、跨租户管理等入口在 M1 保持关闭。

## 4. 事务、事件与投影

### 4.1 业务事务

Application 用例通过 Unit of Work 完成：

```text
校验 ActorContext/权限
-> 读取带 version 的业务事实
-> 写业务事实
-> 写成功 AuditEvent
-> 写 OutboxEvent
-> COMMIT
```

任何一步失败全部回滚。授权拒绝和认证失败使用独立、限流的 SecurityAuditWriter，不伪造成功业务事务。

### 4.2 PostgreSQL 持久化投递

M1 不引入消息中间件。独立 event publisher 进程使用 `FOR UPDATE SKIP LOCKED`、有界租约和退避认领已提交 Outbox；调用明确注册的本地 durable consumer。consumer 在一个事务内写 InboxReceipt 与投影，然后 publisher 标记投递成功。

publisher 在 consumer 提交后、Outbox 确认前崩溃会造成重投；Inbox 以 `(tenant_id, consumer_name, event_id)` 去重，因此没有重复副作用。事件语义是 at-least-once，不宣称 exactly-once。达到上限的毒事件进入隔离状态并保留错误分类；受控 replay 命令追加审计且不修改事件 payload。

publisher 只处理技术投递，不保存业务定时计划，不驱动 Task/Approval 生命周期。M1 用真实基础对象投影验证版本与乱序规则；正式执行投影仅冻结 `ExecutionProjectionPort` 和 `WorkflowExecutionReference`，由 M2 从受信任 Temporal Activity 接入。

## 5. Artifact 与 Evidence

上传生命周期是有限的文件提交协议，不是通用任务状态机：

```text
HTTP stream -> 受限临时文件（<=10 MiB）
-> 类型/大小/SHA-256 校验
-> S3 _staging/{env}/{tenant}/{upload_id}
-> 数据库事务创建 ArtifactVersion + Evidence/Outbox
-> 复制/提交至 {env}/{tenant}/artifacts/{artifact}/{version}
-> 标记 committed；幂等清理 staging
```

若 S3 暂存成功而数据库失败，保留可识别的未引用 staging 对象供受控对账；若数据库提交后最终对象提交失败，版本保持不可下载的 `pending_storage`，重试相同 operation_id 完成提交。只有存储与摘要再次校验通过后才变为 `available`。不伪造数据库与 S3 原子性。

首批类型固定为 UTF-8 `text/plain`、可解析 `application/json` 和以 PDF 签名开头的 `application/pdf`。扩展名、声明类型和内容必须一致；拒绝空文件、超限、路径穿越和错误摘要。不解压、不执行，不声明病毒安全。下载由 API 重新授权，使用 attachment、`nosniff`、`no-store`。

ArtifactVersion 内容、object key、size 和 checksum 发布后不可修改。Evidence 是独立追加对象，保留 checksum、source、request_id、service_or_model_version、data_time、actor 和 correlation/trace；用户声明与系统核验分字段记录。ArtifactEvidenceLink 不传播访问权限，读取双方分别授权。

## 6. 可观测、配置与恢复

- Trace 覆盖 OIDC 边界、授权、业务 UoW、Outbox claim/consume、上传/提交/下载；不记录 Token、Cookie、文件正文或完整身份声明。
- 指标只有低基数标签：route template、method、result、action、actor_type、event_type、media_type；不得标记用户、文件名、对象 ID 或 Tenant ID。
- Keycloak、API、publisher 和三个 Worker 使用不同服务身份/凭据；`.env.example` 只有占位符，生产危险开关默认关闭。
- M1 备份采用短暂停写的一致性策略：停止 API 写入口、publisher 和 Keycloak，分别导出 GridCrew/Keycloak PostgreSQL 数据、S3 对象与元数据，生成不含密钥的 SHA-256 manifest，再恢复服务。
- Keycloak 数据库备份是身份配置和测试主体恢复权威；仓库内只保留无 secret 的幂等初始化定义。普通交付物不包含 client secret、密码或私钥。
- restore 只接受显式隔离目标，目标非空即拒绝；恢复验证必须重新登录、检查双租户隔离、审计/证据关联和代表性文件摘要。
- M1 不宣称正式 Temporal 业务历史灾备；M0 Smoke 只作为运行回归，正式执行恢复在 M2 验收。

## 7. 已知边界

- Keycloak 26.7.4 `start-dev` 仅用于本地/CI；生产部署优化、TLS、HA 和客户 IdP 联调不属于 M1。
- M1 文件类型检查不是恶意软件扫描。扫描状态显式为 `not_scanned`，病毒扫描/DLP 由后续安全里程碑加强。
- M1 ABAC 是固定条件集合，不是通用策略语言。
- M1 DigitalEmployee 只有稳定身份和 Principal；`active_release_id` 为空，不生成 EmployeeRelease。
- M1 不创建正式 Task、Approval、Skill、Tool、Connector 或业务 Workflow 表。
