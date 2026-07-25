# GridCrew M0：终局架构冻结与工程骨架正式任务书

> 文档性质：由产品与总体架构方提供的正式执行任务书  
> 适用对象：Codex  
> 所属版本：GridCrew R1  
> 研发里程碑：M0  
> 前置条件：M-1C编码前收口整改已独立验收通过  
> 任务完成后：必须停止，不得自动进入M1

---

## 0. 任务权威与执行原则

本文件是GridCrew M0唯一正式执行任务书。

如与以下材料发生冲突，按根目录`AGENTS.md`规定的优先级处理：

```text
用户当前明确指令
> 本M0正式任务书
> AGENTS.md
> 已接受ADR与ARCHITECTURE_BASELINE
> PRD V2.2
> 完整开发计划V2.2
> 高保真原型V2.2
```

未经用户明确批准，Codex不得：

- 改变本任务范围；
- 替换Temporal-first架构；
- 用临时任务状态机代替Temporal；
- 把LangGraph、Dify或FastGPT作为任务权威内核；
- 把运筹优化写入平台核心；
- 删除多租户、权限、审计、Evidence、版本和可观测性边界；
- 以“先跑起来”为理由建立未来必须推倒的工程骨架。

---

## 1. M0目标

M0只建设GridCrew最终可演进的工程骨架和最小真实基础链路，不开发完整业务功能。

M0完成后，工程必须具备：

1. 稳定、清晰、可扩展的Monorepo；
2. Web、API和独立Temporal Workers骨架；
3. Temporal、PostgreSQL、S3兼容对象存储和OpenTelemetry本地环境；
4. 一条真实API → Temporal Workflow → 跨Worker Activities → PostgreSQL/S3 → 结果返回的最小链路；
5. 可观察的Activity失败、重试和恢复；
6. 数据库迁移升级与回滚能力；
7. 前后端Contracts和统一错误结构；
8. 结构化日志、Trace和Correlation ID；
9. 跨平台启动、停止、诊断、测试和验收命令；
10. CI、架构依赖测试、密钥扫描和基础许可证门禁；
11. 为M1—M7预留但不提前实现的稳定模块边界；
12. 不存在第二套任务执行逻辑。

M0的完成标准不是“目录已经生成”，而是：

> **工程骨架真实启动、最小Temporal链路真实执行、质量门禁真实通过，并且后续无需迁移核心目录、任务内核和契约边界。**

---

## 2. M0明确不做

本轮禁止实现：

- 正式登录和企业SSO；
- 正式租户、组织、用户、岗位和数字员工业务模型；
- 完整Workspace、频道和群聊；
- 任务中心、审批中心和成果中心业务页面；
- 正式Task业务状态模型；
- LangGraph Agent业务运行；
- Model Gateway真实厂商接入；
- Skill Registry业务功能；
- Tool Gateway业务工具；
- 客户系统Connector；
- Dify、FastGPT、MCP业务接入；
- 运筹优化、预测、两票、安全或其他场景能力；
- pgvector和长期记忆；
- Redis缓存和消息加速；
- Keycloak正式接入；
- R2/R3能力；
- 大量演示假数据；
- 用数据库任务表替代Temporal；
- 用Mock结果宣称真实链路完成。

M0允许的唯一“业务外形”是系统健康页和平台烟雾测试链路。

---

## 3. M0冻结的技术基线

### 3.1 运行时和包管理

| 项目 | M0基线 |
|---|---|
| Node.js | `24.18.0` LTS |
| pnpm | `11.17.0`，通过根`package.json#packageManager`锁定 |
| Python | `3.13.14` |
| Python项目管理 | `uv` workspace；记录执行时精确uv版本 |
| 容器 | Docker Desktop + Compose v2 |
| Windows推荐运行方式 | Docker Desktop使用WSL2后端；编辑器可在Windows或WSL2 |
| Git默认分支 | `main` |
| CI | GitHub Actions |

要求：

- 创建`.node-version`或`.nvmrc`；
- 创建`.python-version`；
- 根`package.json`锁定pnpm；
- `pnpm-lock.yaml`和`uv.lock`必须提交；
- 不允许使用`latest`依赖；
- 所有Docker镜像使用明确Tag，关键基础镜像同时记录Digest；
- 将实际解析版本写入`docs/architecture/TECH_STACK_BASELINE.md`。

### 3.2 前端基线

| 项目 | 版本线 |
|---|---|
| React | `19.2.x` |
| TypeScript | `5.9.x`，M0不采用刚发布的6.0 |
| Vite | `8.1.x` |
| React Router | `8.3.x`，SPA模式，`ssr: false` |
| Ant Design | `6.5.x` |
| TanStack Query | `5.x` |
| 单元/组件测试 | Vitest `4.1.x` + Testing Library |
| 浏览器E2E | Playwright `1.60.x` |
| Lint/格式化 | ESLint Flat Config + Prettier |

要求：

- 不使用Create React App；
- M0不启用React Server Components；
- Ant Design只作为组件底座，必须建立GridCrew Design Tokens，不能直接使用默认“后台模板感”；
- 不在M0引入全局状态管理库，确有需要须ADR；
- API服务端状态使用TanStack Query；
- 前端启用TypeScript严格模式；
- 健康页必须是真实请求API，不使用静态Mock。

### 3.3 Python与API基线

| 项目 | 版本线 |
|---|---|
| FastAPI | `0.140.x` |
| Pydantic | `2.13.x` |
| Pydantic Settings | 与Pydantic兼容稳定版 |
| SQLAlchemy | `2.0.x` |
| Alembic | 当前稳定`1.x`，由`uv.lock`精确锁定 |
| PostgreSQL Driver | `asyncpg`稳定版 |
| Temporal Python SDK | `1.30.0` |
| HTTP Client | `httpx`稳定版 |
| 测试 | pytest `8.x` + pytest-asyncio |
| Lint/格式化 | Ruff `0.16.0`，显式配置规则，不依赖默认规则集 |
| 类型检查 | mypy稳定`1.x`，核心包严格模式 |

要求：

- 使用Python包布局和`pyproject.toml`；
- FastAPI使用`lifespan`管理启动和关闭；
- 不使用已弃用startup/shutdown装饰器；
- 数据库、Temporal、对象存储和OTel客户端通过依赖注入；
- Workflow代码与普通应用代码严格隔离；
- Pydantic模型作为跨边界Schema，不把ORM模型直接暴露给API。

### 3.4 基础设施基线

| 组件 | M0基线 |
|---|---|
| Temporal Server | `1.31.2` |
| PostgreSQL | `18.4` |
| S3兼容本地对象存储 | SeaweedFS S3接口，选择执行时稳定Tag并锁定Digest |
| OpenTelemetry Collector Contrib | `0.157.0` |
| Trace查看 | Jaeger稳定`2.x`，锁定Tag和Digest |
| Redis | M0不引入 |
| Keycloak | M0不引入；M1按OIDC抽象接入 |

对象存储决策：

- 平台代码只依赖S3兼容接口；
- M0本地环境使用Apache-2.0许可的SeaweedFS；
- 不将具体对象存储实现写入领域层；
- Bucket和Key必须具备环境与租户前缀能力；
- M0烟雾测试使用`system/smoke/`前缀；
- 生产对象存储选型在后续部署ADR中确定；
- 不将AGPL组件作为GridCrew默认可分发依赖。

### 3.5 Monorepo工具决策

M0不引入Nx或Turborepo。

使用：

- `pnpm workspace`管理TypeScript工程；
- `uv workspace`管理Python工程；
- 根目录跨平台脚本`python scripts/gridcrew.py`统一编排常用命令；
- CI直接运行明确命令，不依赖隐藏的构建缓存魔法；
- 后续如需要新增Monorepo任务引擎，必须通过ADR。

---

## 4. 目标工程目录

M0完成后应形成以下主结构：

```text
GridCrew/
├─ AGENTS.md
├─ README.md
├─ PROJECT_STATUS.md
├─ package.json
├─ pnpm-workspace.yaml
├─ pnpm-lock.yaml
├─ pyproject.toml
├─ uv.lock
├─ .node-version
├─ .python-version
├─ .env.example
│
├─ apps/
│  ├─ web/
│  │  ├─ package.json
│  │  ├─ src/
│  │  └─ tests/
│  └─ api/
│     ├─ pyproject.toml
│     ├─ src/gridcrew_api/
│     └─ tests/
│
├─ workers/
│  ├─ agent/
│  │  ├─ pyproject.toml
│  │  └─ src/gridcrew_worker_agent/
│  ├─ tool/
│  │  ├─ pyproject.toml
│  │  └─ src/gridcrew_worker_tool/
│  └─ artifact/
│     ├─ pyproject.toml
│     └─ src/gridcrew_worker_artifact/
│
├─ packages/
│  ├─ py/
│  │  ├─ domain/
│  │  ├─ contracts/
│  │  ├─ config/
│  │  ├─ observability/
│  │  ├─ persistence/
│  │  ├─ object_store/
│  │  ├─ temporal_workflows/
│  │  └─ testing/
│  └─ ts/
│     ├─ ui/
│     ├─ contracts/
│     └─ config/
│
├─ infra/
│  ├─ compose/
│  │  ├─ compose.yaml
│  │  └─ env/
│  ├─ temporal/
│  ├─ postgres/
│  ├─ seaweedfs/
│  └─ otel/
│
├─ migrations/
│  ├─ alembic.ini
│  └─ versions/
│
├─ tests/
│  ├─ architecture/
│  ├─ integration/
│  └─ e2e/
│
├─ scripts/
│  ├─ gridcrew.py
│  ├─ verify_project_baseline.py
│  ├─ package_project_baseline.py
│  └─ verify_portable_archive.py
│
├─ docs/
│  ├─ architecture/
│  ├─ development/
│  ├─ runbooks/
│  └─ tasks/
│
└─ .github/
   └─ workflows/
      └─ ci.yml
```

允许对Python包目录做符合`uv workspace`要求的轻微调整，但必须保持上述逻辑边界。

禁止：

- 把所有Python代码放入一个无边界的`app/`；
- 把Workflow、Activity、API和Connector混在同一模块；
- 把前端代码放在后端模板目录；
- 建立场景专用根包；
- 在`packages/domain`依赖FastAPI、Temporal、SQLAlchemy或外部SDK。

---

## 5. 模块依赖约束

必须通过文档和自动化测试共同约束。

### 5.1 Python依赖方向

```text
domain
  ↑
contracts
  ↑
config / observability
  ↑
persistence / object_store
  ↑
temporal_workflows
  ↑
apps/api / workers/*
```

更准确规则：

- `domain`不得依赖：
  - FastAPI；
  - SQLAlchemy；
  - Temporal；
  - Pydantic Settings；
  - 对象存储SDK；
  - HTTP SDK；
- `contracts`可依赖Pydantic，但不得依赖FastAPI路由和ORM；
- `temporal_workflows`：
  - 可依赖`domain`和`contracts`；
  - 不得依赖数据库、HTTP、文件、对象存储或模型SDK；
- Activities只能在Worker包中；
- API不得导入具体Worker实现；
- Connector和Tool实现在后续里程碑进入Tool Worker，不进入domain；
- `apps/api`只通过接口调用基础设施适配器。

### 5.2 TypeScript依赖方向

- `apps/web`可依赖`@gridcrew/ui`和`@gridcrew/contracts`；
- `@gridcrew/ui`不得依赖业务页面；
- `@gridcrew/contracts`只包含生成类型和稳定公共类型；
- 不在M0创建场景专用前端包；
- 前端不得硬编码后端内部数据库结构。

### 5.3 自动化架构测试

至少实现：

- Python导入边界测试；
- TypeScript依赖边界检查；
- 禁止Workflow导入网络/数据库/文件SDK；
- 禁止domain导入框架包；
- 禁止场景关键词出现在核心包命名；
- 禁止直接模型厂商SDK和外部系统SDK进入核心包。

---

## 6. M0分轮执行要求

Codex必须按以下轮次执行。每一轮完成后先运行对应测试，确认通过再进入下一轮。

### 第0轮：开工核查与技术基线

必须完成：

1. 读取所有权威文档；
2. 检查M-1C验收；
3. 检查Git分支和清洁状态；
4. 检查当前路径；
5. 检查本机：
   - Git；
   - Docker；
   - Docker Compose；
   - Node；
   - pnpm；
   - Python；
   - uv；
6. 创建`TECH_STACK_BASELINE.md`；
7. 记录：
   - 预定版本；
   - 实际版本；
   - Docker镜像Tag和Digest；
   - 许可证；
   - 选择理由；
8. 更新`OPEN_QUESTIONS.md`中已解决项；
9. 输出M0实施计划。

若关键版本无法获得，不得自动换主版本；停止并报告。

### 第1轮：Monorepo和基础工具

必须完成：

- 根`package.json`；
- `pnpm-workspace.yaml`；
- 根`pyproject.toml`和uv workspace；
- `.node-version`；
- `.python-version`；
- TypeScript共享配置；
- Python共享配置；
- ESLint、Prettier、Ruff、mypy、pytest和Vitest配置；
- `scripts/gridcrew.py`；
- 根命令；
- 空工程构建；
- 依赖边界测试骨架。

根命令至少支持：

```bash
python scripts/gridcrew.py doctor
python scripts/gridcrew.py bootstrap
python scripts/gridcrew.py up
python scripts/gridcrew.py down
python scripts/gridcrew.py status
python scripts/gridcrew.py migrate
python scripts/gridcrew.py smoke
python scripts/gridcrew.py test
python scripts/gridcrew.py check
```

脚本必须：

- Windows和Linux兼容；
- 使用`subprocess`安全调用；
- 不拼接危险Shell字符串；
- 返回正确退出码；
- 不自动安装或修改全局工具；
- `doctor`只检查并给出建议。

### 第2轮：Docker Compose基础设施

必须完成本地Compose：

- PostgreSQL；
- Temporal Server；
- Temporal UI；
- SeaweedFS S3；
- OpenTelemetry Collector；
- Jaeger；
- API；
- 三类Worker；
- Web可选择本机运行或Compose profile运行。

PostgreSQL要求：

- 同一PostgreSQL实例可创建独立数据库：
  - `gridcrew`；
  - `temporal`；
  - `temporal_visibility`；
- GridCrew应用和Temporal使用不同数据库用户；
- 不共用高权限账号；
- 健康检查；
- 数据卷；
- 仅绑定`127.0.0.1`。

Compose要求：

- 不使用`latest`；
- 配置健康检查；
- 使用命名网络；
- 服务依赖以健康状态为条件；
- 不把真实密码写入Compose；
- 开发默认密码只能来自本地`.env`，并在`.env.example`中使用占位符；
- 不把数据卷提交Git；
- 提供`core`和`observability`等合理profile；
- `docker compose config`必须通过。

### 第3轮：Python基础包和API骨架

#### 6.3.1 配置包

实现统一Settings：

```text
GRIDCREW_ENV
GRIDCREW_SERVICE_NAME
GRIDCREW_LOG_LEVEL
GRIDCREW_DATABASE_URL
GRIDCREW_TEMPORAL_ADDRESS
GRIDCREW_TEMPORAL_NAMESPACE
GRIDCREW_TEMPORAL_API_KEY
GRIDCREW_S3_ENDPOINT
GRIDCREW_S3_ACCESS_KEY
GRIDCREW_S3_SECRET_KEY
GRIDCREW_S3_BUCKET
GRIDCREW_OTEL_EXPORTER_OTLP_ENDPOINT
GRIDCREW_CORS_ORIGINS
```

要求：

- 开发、测试、生产配置边界；
- 敏感字段不出现在日志和repr；
- 配置缺失错误清晰；
- `.env`仅本地开发；
- 生产不依赖本地`.env`文件。

#### 6.3.2 API

实现：

```text
GET /health/live
GET /health/ready
GET /api/v1/system/info
GET /api/v1/system/dependencies
POST /api/v1/system/smoke/temporal
GET /openapi.json
```

要求：

- `/health/live`不访问外部依赖；
- `/health/ready`检查必要依赖；
- 依赖状态使用结构化Schema；
- 非生产烟雾测试端点在生产环境默认禁用；
- 统一错误结构：

```json
{
  "error": {
    "code": "GC-...",
    "message": "面向用户或开发者的明确信息",
    "details": {},
    "correlation_id": "...",
    "trace_id": "..."
  }
}
```

- 中间件生成或接收：
  - correlation_id；
  - trace_id；
  - request_id；
- 日志为JSON结构化输出；
- 不泄露配置和凭证。

#### 6.3.3 数据库迁移

M0只创建非业务技术表，例如：

```text
gridcrew_platform_metadata
```

字段可包含：

- id；
- schema_version；
- created_at；
- updated_at。

要求：

- 不创建Tenant、Task、DigitalEmployee等正式业务表；
- Alembic升级和降级都可执行；
- 空库升级；
- 降级；
- 再升级；
- CI验证迁移链。

### 第4轮：Temporal最小真实链路

实现：

```text
GridCrewPlatformSmokeWorkflow
```

该Workflow只能用于平台烟雾测试，不得演变成正式业务Task Workflow。

#### 6.4.1 Workflow输入

至少包含：

```text
request_id
correlation_id
trace_id
environment
fail_tool_attempts
```

M0烟雾测试使用内部`system`范围，不代表正式租户实现。

#### 6.4.2 Worker与Task Queue

建议：

```text
Workflow Task Queue:
gridcrew.platform.smoke

Tool Activity Task Queue:
gridcrew.tool.default

Artifact Activity Task Queue:
gridcrew.artifact.default
```

Agent Worker：

- 注册Smoke Workflow；
- 不实现LangGraph；
- 不调用模型。

Tool Worker：

- 注册PostgreSQL探针Activity；
- 支持按`activity.info().attempt`模拟前N次可重试失败；
- 成功后返回：
  - attempt；
  - database status；
  - worker service name；
  - correlation/trace信息。

Artifact Worker：

- 注册S3 round-trip Activity；
- 使用`system/smoke/<request_id>/`；
- 写入小型JSON；
- 读取并校验SHA-256；
- 删除测试对象；
- 返回对象存储回执。

#### 6.4.3 Workflow行为

顺序：

```text
接收请求
→ 执行PostgreSQL探针Activity
→ 按配置演示Activity失败和Temporal重试
→ 执行S3写入/读取/校验/清理Activity
→ 汇总结果
→ 返回SmokeWorkflowResult
```

结果至少包含：

```text
workflow_id
run_id
request_id
tool_activity_attempt
database_status
object_store_status
checksum_verified
correlation_id
trace_id
started_at
completed_at
```

要求：

- Workflow代码确定性；
- 不直接访问数据库、S3、HTTP、当前系统时间或随机数；
- Workflow使用Temporal提供的确定时间；
- Activity参数采用单一Pydantic/dataclass对象；
- Activity明确超时、重试和不可重试错误；
- 长Activity预留Heartbeat规范；
- Workflow和Activity名称稳定；
- 结果可序列化；
- Workflow测试使用Temporal Test Environment；
- 测试失败重试历史可验证。

#### 6.4.4 API触发

`POST /api/v1/system/smoke/temporal`：

- 生成稳定Workflow ID：

```text
gridcrew-smoke-<request_id>
```

- 重复request_id不得创建重复副作用；
- 返回Workflow ID、Run ID和结果；
- 支持合理超时；
- 错误进入统一错误结构；
- 生产环境默认禁用。

### 第5轮：前端骨架与真实健康页

前端只建设：

- GridCrew品牌壳层；
- 基础路由；
- 健康页；
- 404页；
- 全局错误边界；
- API客户端；
- GridCrew Design Tokens；
- 响应式基础布局。

健康页真实显示：

- Web版本；
- API状态；
- PostgreSQL状态；
- Temporal状态；
- S3状态；
- OTel配置状态；
- Worker状态；
- 最近一次烟雾测试结果；
- correlation_id和trace_id。

要求：

- 不复制全部高保真原型页面；
- 不创建假数字员工和假任务；
- 不使用静态Mock表示依赖健康；
- 调用真实API；
- 提供加载、失败、重试和空状态；
- Ant Design主题接近原型的白底、电力蓝、克制圆角风格；
- 无大面积AI渐变；
- 页面具备可访问性基础；
- Vitest组件测试；
- Playwright真实浏览器烟雾测试。

### 第6轮：Contracts、可观测性与安全基础

#### Contracts

建立：

- Python公共Schema；
- Event Envelope；
- Error Envelope；
- Health/Dependency Schema；
- Smoke Workflow Schema；
- TypeScript生成Contracts。

要求：

- FastAPI OpenAPI生成；
- 使用`openapi-typescript`或等价稳定工具生成TS类型；
- 生成文件可重复；
- CI检查OpenAPI/TS Contracts漂移；
- 不手写两套含义不同的Schema。

#### 可观测性

至少贯通：

```text
Browser request
→ API span
→ Temporal client/start span
→ Workflow关联上下文
→ Tool Activity span
→ Artifact Activity span
```

要求：

- 使用OpenTelemetry；
- Temporal使用SDK支持的Interceptor或Context Propagation；
- correlation_id和trace_id进入结构化日志；
- Collector接收OTLP；
- Jaeger可查看Trace；
- metrics至少暴露基础API和Worker指标；
- 不在Trace中记录密钥和敏感值；
- Replay时避免重复业务日志。

#### 安全基础

M0至少实现：

- 安全配置默认值；
- CORS白名单；
- 非生产烟雾端点开关；
- 凭证不入日志；
- 容器非root运行（可行的自建镜像）；
- 依赖和镜像版本固定；
- Secret扫描；
- 许可证报告；
- 不允许对象存储匿名访问；
- 数据库用户最小权限；
- 本地端口绑定到127.0.0.1；
- `.env`不入仓。

M0不实现正式RBAC/ABAC，但必须预留依赖接口，不能把“无鉴权”当作未来架构。

### 第7轮：CI、测试与文档

#### CI

创建GitHub Actions，至少包含：

1. baseline-docs；
2. frontend；
3. python；
4. architecture；
5. contracts；
6. integration-smoke；
7. security-and-license。

要求：

- 使用锁文件；
- Action引用固定主版本，关键安全Action建议固定Commit SHA；
- 缓存不影响正确性；
- 任一门禁失败整体失败；
- CI不得使用真实密钥；
- Integration启动真实PostgreSQL、Temporal和S3兼容服务；
- Mock测试和Real Integration明确分开。

#### 测试

必须覆盖：

- 配置加载和敏感字段；
- API健康端点；
- API错误结构；
- Alembic升降级；
- Workflow确定性；
- Activity失败和重试；
- Workflow ID幂等；
- S3 round-trip checksum；
- OpenAPI生成；
- TS Contracts漂移；
- Python/TS依赖边界；
- Docker Compose配置；
- Web组件；
- Playwright健康页；
- API → Temporal → Activity → PostgreSQL/S3真实集成；
- Worker停止和重启后的最小恢复验证。

#### 文档

至少新增：

```text
docs/development/GETTING_STARTED.md
docs/development/COMMANDS.md
docs/development/TESTING.md
docs/development/DEPENDENCY_MANAGEMENT.md
docs/development/WINDOWS_WSL2.md
docs/architecture/TECH_STACK_BASELINE.md
docs/architecture/M0_MODULE_BOUNDARIES.md
docs/runbooks/LOCAL_START_STOP.md
docs/runbooks/TEMPORAL_SMOKE_TEST.md
docs/runbooks/DATABASE_MIGRATION.md
docs/runbooks/OBSERVABILITY.md
docs/tasks/GridCrew_M0_执行与验收报告.md
```

README必须说明：

- 当前只是M0工程骨架；
- 没有正式业务能力；
- 一键命令；
- 依赖和端口；
- 常见故障；
- 下一步为M0独立验收，不是M1自动开始。

### 第8轮：最终验证与停止

必须在干净环境执行：

```bash
python scripts/gridcrew.py doctor
python scripts/gridcrew.py bootstrap
python scripts/gridcrew.py up
python scripts/gridcrew.py status
python scripts/gridcrew.py migrate
python scripts/gridcrew.py smoke
python scripts/gridcrew.py test
python scripts/gridcrew.py check
```

还必须执行：

```bash
pnpm install --frozen-lockfile
pnpm -r build
pnpm -r test
uv sync --frozen
uv run ruff format --check .
uv run ruff check .
uv run mypy .
uv run pytest
docker compose -f infra/compose/compose.yaml config
python scripts/verify_project_baseline.py --strict --check-git --check-docx --check-prototype --check-archive
git diff --check
git status
```

在一个新临时目录或CI环境重新克隆/复制工程后，验证：

- 锁文件可复现；
- Compose可启动；
- 迁移可运行；
- Temporal smoke真实成功；
- 前端健康页可打开；
- Trace可查询；
- 无依赖本机隐藏状态。

---

## 7. M0质量门禁

### 7.1 架构门禁

必须全部满足：

- Temporal是唯一任务执行内核；
- 无Task业务状态机；
- Workflow无外部I/O；
- API、Workflow和Activity边界清晰；
- domain无框架依赖；
- 没有模型厂商SDK；
- 没有业务Connector；
- 没有运筹优化专用代码；
- PostgreSQL、S3和OTel均通过适配器；
- 所有服务使用GridCrew命名；
- 多租户字段和正式权限仅预留契约，不伪造实现；
- Event Envelope和错误契约统一。

### 7.2 可靠性门禁

- Activity失败可按策略重试；
- 不可重试错误分类清楚；
- 相同request_id不产生重复副作用；
- Worker重启后Workflow可继续或正确重放；
- 数据库迁移可回滚；
- S3写读校验通过；
- 容器健康检查有效；
- 服务停止和重新启动不破坏基线。

### 7.3 安全门禁

- 无真实密钥；
- 无`.env`入仓；
- 无匿名对象存储；
- 数据库用户分离；
- 依赖许可证报告生成；
- Secret扫描通过；
- 日志和Trace无密码、Token和访问密钥；
- 端口仅本机开放；
- 烟雾测试端点生产默认关闭。

### 7.4 测试门禁

- 前端格式、Lint、类型和测试通过；
- Python格式、Lint、类型和测试通过；
- Workflow测试通过；
- 架构测试通过；
- Contract drift检查通过；
- Real Integration通过；
- Playwright通过；
- CI配置可执行；
- 没有以跳过测试换取通过。

---

## 8. Git与提交要求

### 8.1 开始前

必须保证：

- 当前分支为`main`；
- M-1C已提交；
- 工作区干净；
- 本地Git身份已配置；
- 不在M-1C提交上直接混入未说明修改。

### 8.2 M0提交策略

建议按轮次形成小而可审查的提交，例如：

```text
chore: initialize GridCrew monorepo tooling
chore: add local infrastructure baseline
feat: add GridCrew API foundation
feat: add Temporal platform smoke workflow
feat: add GridCrew health workspace
test: add M0 integration and architecture gates
docs: add M0 developer and runbook documentation
```

要求：

- 不修改历史；
- 不强制推送；
- 不自动创建远程仓库；
- 每次提交前运行对应门禁；
- 最终工作区应干净。

---

## 9. M0交付物

完成后必须交付：

1. 可运行Monorepo；
2. 锁定的技术版本和镜像清单；
3. Web/API/三类Worker；
4. Docker Compose基础设施；
5. 最小真实Temporal烟雾链路；
6. PostgreSQL迁移和回滚；
7. S3 round-trip；
8. OpenTelemetry Trace；
9. 前端真实健康页；
10. Contracts生成链；
11. 架构测试；
12. CI；
13. 安全和许可证基础门禁；
14. 开发者文档和Runbook；
15. M0执行与验收报告；
16. Git提交记录；
17. 完整验证证据。

---

## 10. 停止条件

遇到以下情况必须停止并报告，不得自行更换路线：

- M-1C未通过；
- Git工作区不干净且变更来源不明；
- Node、Python或Temporal指定主版本无法获得；
- Temporal Server和SDK存在明确不兼容；
- 需要把Workflow外部I/O写入Workflow代码；
- 需要建立数据库任务状态机才能继续；
- Docker/WSL2环境无法可靠运行；
- 项目路径导致挂载、编码或工具不可用；
- SeaweedFS S3接口无法满足最小测试且替代会改变架构；
- 许可证或供应链存在阻断；
- 需要修改PRD、开发计划或M0任务书；
- 需要提前开发M1业务模型；
- 真实密钥或客户敏感数据存在入仓风险；
- 测试只能通过删除门禁或使用假结果。

停止报告必须说明：

- 发生步骤；
- 原因；
- 已完成内容；
- 未完成内容；
- 可选解决方案；
- 需要用户做出的决定。

---

## 11. 最终汇报格式

### 11.1 总体结论

- M0是否完成；
- 是否通过所有门禁；
- 是否具备进入M1的工程条件；
- 是否存在阻断项。

### 11.2 技术版本基线

列出：

- Node；
- pnpm；
- Python；
- uv；
- 前端关键依赖；
- 后端关键依赖；
- Temporal Server/SDK；
- PostgreSQL；
- SeaweedFS；
- OTel Collector；
- Jaeger；
- 所有镜像Tag和Digest。

### 11.3 工程结构

说明实际目录和与任务书的差异。

### 11.4 实现内容

按第0—8轮说明。

### 11.5 Temporal烟雾链路

列出：

- Workflow Type；
- Workflow ID；
- Run ID；
- Task Queues；
- Activity attempts；
- PostgreSQL结果；
- S3 checksum；
- trace_id；
- Jaeger查询证据。

### 11.6 测试与门禁

逐项列出命令、数量和结果。

### 11.7 安全与许可证

列出：

- Secret扫描；
- 许可证报告；
- 镜像和依赖；
- 已实现边界；
- 未进入M0的安全功能。

### 11.8 文件和提交

列出：

- 新增；
- 修改；
- 提交哈希；
- 最终Git状态。

### 11.9 遗留问题

只列M1或后续真实需要处理的问题，不隐藏失败。

### 11.10 下一步

只允许说明：

> M0独立验收通过后，可以编写并下发GridCrew M1正式任务书。

不得自动进入M1。

---

## 12. 执行指令

现在开始执行M0。

先完成第0轮开工核查，输出：

1. 文档读取结果；
2. M-1C状态；
3. Git状态；
4. 本机工具版本；
5. 技术基线可用性；
6. Docker与WSL2状态；
7. 详细实施计划。

确认无阻断后，按第1—8轮依次执行。

M0完成后必须停止，不得自动进入M1。
