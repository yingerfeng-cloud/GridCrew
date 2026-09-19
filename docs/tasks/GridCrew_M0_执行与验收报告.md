# GridCrew M0 执行与验收报告

> 执行日期：2026-09-19—2026-09-20  
> 状态：实施完成，等待独立验收  
> 正式任务书校验和：`32f426e13782dd17ca407b82c2dc1b4689f2af2686c7baa6f7ade638a2dab955`  
> 最终干净克隆验证提交：`bc11d9cf443ac59312d82c164b5fb7699ae4f9fd`

## 1. 总体结论

GridCrew M0 第 0—8 轮已按[正式任务书](GridCrew_M0_终局架构冻结与工程骨架正式任务书.md)完成。工程骨架、平台烟雾链路、开发与运行文档、自动化门禁和最终干净环境重建均通过验收；未发现阻断 M0 独立验收的问题。

所有 M0 门禁均已通过。当前工程骨架具备在 M0 独立验收通过并取得新任务书后承载 M1 开发的工程条件，但这不构成 M1 开工授权。

M0 当前提供真实可运行的 Web、FastAPI、Temporal Workflow/Activity、PostgreSQL、S3 兼容对象存储及 OpenTelemetry 基础，但没有创建 Tenant、Task、DigitalEmployee、Approval 等正式业务模型，也没有引入 LangGraph、模型厂商 SDK、业务 Connector 或运筹优化专用耦合。Temporal 仍是唯一可靠执行权威。

本报告标志 M0 实施停止。仓库不得自动进入 M1。

## 2. 最终技术基线

| 范围 | 最终版本或镜像 |
|---|---|
| 本地工具链 | Node.js `24.18.0`、pnpm `11.17.0`、Python `3.13.14`、uv `0.12.16`、Docker Engine `29.7.2`、Compose `5.4.0` |
| Web | React `19.2.8`、React Router `8.3.1`、Vite `8.1.5`、Ant Design `6.5.4`、TanStack Query `5.103.1` |
| API 与契约 | FastAPI `0.140.13`、Pydantic `2.13.5`、openapi-typescript `7.13.0` |
| 数据与迁移 | PostgreSQL `18.4`、SQLAlchemy `2.0.54`、Alembic `1.20.0`、asyncpg `0.31.0` |
| 可靠执行 | Temporal Server/Admin Tools `1.31.2`、Temporal UI `2.54.1`、Temporal Python SDK `1.30.0` |
| 对象存储 | SeaweedFS `4.47`，仅通过 S3 兼容边界接入 |
| 可观测性 | OTel Collector Contrib `0.157.0`、Jaeger `2.21.0`、OpenTelemetry Python `1.44.0` |

基础设施与构建镜像全部锁定如下：

| 镜像 | Tag | OCI 索引 digest |
|---|---|---|
| PostgreSQL | `postgres:18.4-bookworm` | `sha256:882236b897e39051d2368c5ccc6cda944904723506b2dfc97f2a8f5bc9afa382` |
| Temporal Server | `temporalio/server:1.31.2` | `sha256:b5ecdb8282bededae2a10c36e8d862e27d0bc2d247fc73c5416025997ab4a1da` |
| Temporal Admin Tools | `temporalio/admin-tools:1.31.2` | `sha256:dbc5fcd6ee8f0f4d808bf765af9a87dea9d8a283abfdcfbd2fc148496ba66107` |
| Temporal UI | `temporalio/ui:2.54.1` | `sha256:ff0943fe532b8e33c46cd28b29e81e0ce0b6f55b9ee50a38ef1b437cc4de3fa5` |
| SeaweedFS | `ghcr.io/chrislusf/seaweedfs:4.47` | `sha256:ce9e796f1fe6f06968f4c04bdaf8f678dad9c8acdfef3d244133d71bfa6bf882` |
| OTel Collector Contrib | `ghcr.io/open-telemetry/opentelemetry-collector-releases/opentelemetry-collector-contrib:0.157.0` | `sha256:f2f01157055a9b2aab9df7118e1f1c9abf345e99b23bc7a2bc791db374a7d0f6` |
| Jaeger | `quay.io/jaegertracing/jaeger:2.21.0` | `sha256:3d0ac795ff98aa04d1be04311d2dac6c25b4bfc8322dc02e53bc5b170c5018c3` |
| Python 构建基础 | `public.ecr.aws/docker/library/python:3.13.14-slim-bookworm` | `sha256:67a1e1f215ccda113cfc024e8639049257e88f273898f595b61476d128d387e8` |
| Node 构建基础 | `public.ecr.aws/docker/library/node:24.18.0-alpine3.23` | `sha256:595398b0081eacda8e1c4c5b97b76cd1020e4d58a8ebcb4843b9bca1e79e7436` |
| uv 构建工具 | `ghcr.io/astral-sh/uv:0.12.16` | `sha256:adc68cd785ca65ea25c0611043b0a00b4ea3a22e1b54102fc084406d888082ee` |

各平台 manifest、解析版本和许可证见[技术栈基线](../architecture/TECH_STACK_BASELINE.md)。本机 Docker Hub DNS 异常期间只使用经 OCI 索引摘要复核的内容等价镜像传输入口，未改变官方镜像及摘要权威。

## 3. 工程结构与架构边界

- `apps/web`：品牌壳层、基础路由、404、错误边界和真实健康工作台；
- `apps/api`：FastAPI 生命周期、统一错误、健康与系统端点、Temporal Smoke 触发边界；
- `workers/agent`：平台 Workflow Worker；
- `workers/tool`：PostgreSQL 等工具活动边界；
- `workers/artifact`：S3 Artifact 活动边界；
- `packages/py`：配置、契约、纯领域、持久化、对象存储、可观测性、Temporal Workflow 与测试工具；
- `packages/ts`：共享配置、OpenAPI 生成契约和 UI 基础；
- `infra`：Compose、镜像构建、数据库初始化和 OTel 配置；
- `migrations`：唯一 M0 平台技术表的 Alembic 迁移；
- `tests`：架构、安全、真实集成和浏览器端到端门禁。

可执行架构测试持续约束：Workflow 不做外部 I/O、Domain 不依赖框架、平台核心无模型厂商或业务场景 SDK、API 与三类 Worker 边界独立、根 Python 同步覆盖全部工作区成员、CI 七类门禁不可缺失。

## 4. 第 0—8 轮执行结果

| 轮次 | 结果 |
|---|---|
| 0 | 完成权威资料、工具链、镜像摘要、许可证和开放问题核查；冻结技术栈基线。 |
| 1 | 建立 pnpm/uv 工作区、版本与锁文件、共享检查配置、统一命令和空应用/包边界。 |
| 2 | 建立 PostgreSQL、Temporal、SeaweedFS、OTel、Jaeger、API、三 Worker 与 Web 的 Compose 拓扑，验证回环端口、鉴权、最小权限和健康检查。 |
| 3 | 实现 Settings、公共契约、数据库/S3 适配器、结构化日志、OTLP、FastAPI 与 Alembic；完成迁移升级、降级和再升级。 |
| 4 | 实现 `GridCrewPlatformSmokeWorkflow`，跨 Agent、Tool、Artifact Worker 完成 Activity 重试、PostgreSQL 探针、S3 写读校验与清理、Workflow ID 幂等和 Worker 恢复。 |
| 5 | 实现响应式健康工作台和真实 API 状态读取；完成组件、生产构建、容器和浏览器端到端验证。 |
| 6 | 建立 OpenAPI→TypeScript 单一生成源、漂移门禁、统一 Trace/指标、Secret 扫描和第三方许可证门禁。 |
| 7 | 建立七类 GitHub Actions 门禁、真实集成与恢复测试，补齐 README、开发指南、模块边界和 Runbook。 |
| 8 | 在全新克隆和全新数据卷中完成从零依赖同步、构建、启动、迁移、冒烟、全量门禁、恢复与可观测性核验；清理临时运行栈并停止。 |

第 8 轮首先暴露并修复了两个真实缺口：主机迁移命令误用 Compose 内部地址；根目录 `uv sync --frozen` 未安装工作区成员且本地许可证扫描误用系统 Python。修复后新增回归门禁，并从新的干净克隆重新执行全部验收，未沿用修复前证据作为最终结论。

## 5. 最终真实运行证据

最终验证使用提交 `bc11d9c` 的全新临时克隆、独立 Compose 项目和全新 PostgreSQL/SeaweedFS 数据卷。

### 5.1 Temporal 平台烟雾链路

| 项目 | 结果 |
|---|---|
| Workflow Type | `GridCrewPlatformSmokeWorkflow` |
| Workflow ID | `gridcrew-smoke-1f85f953-784d-439b-b085-b3690e7e27c3` |
| Run ID | `01a0bab9-33f3-7eb6-9556-9ba3cd8f0be3` |
| Task Queues | `gridcrew.platform.smoke`、`gridcrew.tool.default`、`gridcrew.artifact.default` |
| Tool Activity attempt | `2`，首轮按设计失败后由 Temporal 重试成功 |
| PostgreSQL | `ok` |
| S3 round-trip | `ok`，checksum 验证成功 |
| Correlation ID | `gridcrew-smoke-1f85f953-784d-439b-b085-b3690e7e27c3` |
| Trace ID | `3c236bb5a3a9ec5e78c0f0d2228f7545` |
| 执行时间 | `2026-09-19T17:31:34.779401Z`—`2026-09-19T17:31:36.113695Z` |

相同 `request_id` 的真实集成测试连续触发两次，返回相同 Run ID 与相同结果，未产生重复对象副作用。冒烟完成后 `system/smoke/` 前缀对象数为 `0`。

### 5.2 恢复与迁移

- 停止 Tool Worker 后启动 Workflow，确认请求保持等待；恢复 Worker 后原 Workflow 继续完成；
- 恢复演练 Workflow ID：`gridcrew-smoke-8e0a8e0c-931b-4c66-8fdb-68523989070b`；
- 恢复演练 Run ID：`01a0babb-ecde-7c60-a170-cdd45b1564fe`；
- Alembic 在全新数据库完成 `upgrade head`；真实集成又完成 `head → base → head` 往返。

### 5.3 可观测性与运行安全

- Jaeger 按最终 Trace ID 查询到 `1` 条 Trace、`9` 个 Span；
- Span 覆盖 API、Workflow Start/Run/Complete、PostgreSQL Activity Start/Run、Artifact Activity Start/Run；
- 服务覆盖 `gridcrew-api`、`gridcrew-worker-agent`、`gridcrew-worker-tool`、`gridcrew-worker-artifact`；
- 使用本地敏感配置值逐项扫描 Trace JSON，命中数为 `0`；
- Collector 指标包含 API 与三个 Worker，并包含 HTTP 请求计数和服务启动计数；
- API 与 Web 健康端点均返回 HTTP `200`；
- API 与三个 Python Worker 以 UID `10001` 运行，Web 以 UID `1000` 运行；
- S3 匿名桶访问返回 HTTP `403`。

## 6. 最终命令与测试结果

| 验收项 | 最终结果 |
|---|---|
| `gridcrew.py doctor/bootstrap/up/status/migrate/smoke/test/check` | 全部通过；从全新克隆和全新数据卷执行 |
| `pnpm install --frozen-lockfile` | 通过；锁文件可复现 |
| `pnpm -r build` | 通过；Web 生产构建成功 |
| `pnpm -r test` | 通过；Contracts 2、UI 1、Web 4，共 7 项测试 |
| `uv sync --frozen` | 通过；从空环境安装 72 个包并包含全部 12 个 GridCrew 工作区成员 |
| Ruff format / lint | 通过；120 个文件已格式化，0 个问题 |
| mypy strict | 通过；61 个源文件，0 个问题 |
| `uv run pytest` | 42 通过、2 个需真实环境的集成用例按预期跳过 |
| 真实集成测试 | 2 通过：迁移往返；API→Temporal→PostgreSQL/S3 幂等全链路 |
| Playwright | 1 通过：本机 Chrome 真实健康页与 Temporal Smoke |
| Worker 恢复 | 通过：停止后等待、恢复后原执行完成 |
| OpenAPI/TS Contracts | 生成可重复、漂移检查通过 |
| Compose 配置与服务健康 | 配置解析通过；所有长运行服务健康 |
| 严格项目基线 | `PASSED`；源清单、任务权威、语义、链接、命名、安全文件和追踪关系均正常 |
| `git diff --check` / `git status` | 通过；最终干净克隆无改动 |

正式 `uv run pytest` 的两个跳过项随后在同一干净环境通过显式真实集成命令执行，故不存在未验证的集成路径。

## 7. 安全与许可证

- 最终仓库 Secret 扫描覆盖 207 个源文件，未发现真实密钥、Token 或客户敏感数据；
- 最终干净克隆许可证门禁覆盖 380 个 Node 第三方包和 60 个 Python 第三方包；
- 未发现 GPL、AGPL、未知或无声明的外部依赖；
- GridCrew 自有工作区包从第三方统计中排除；
- 本地验收配置位于仓库外或 Git 忽略文件中，未提交配置值；
- 所有暴露端口仅绑定 `127.0.0.1`，SeaweedFS 匿名访问关闭。

M0 没有实现生产身份认证、租户权限策略、客户 SSO、正式审批权限、高风险工具授权或客户密钥托管；这些能力不得由当前本地安全骨架冒充，必须在后续正式任务书中按领域与威胁模型实现。

## 8. 主要提交

主要新增文件和目录包括 `apps/`、`workers/`、`packages/`、`infra/`、`migrations/`、`.github/workflows/m0-gates.yml`、`tests/`、开发指南和运行手册。根 `README.md`、`pyproject.toml`、`package.json`、两类锁文件、架构索引和项目状态按 M0 要求更新。第 8 轮最终收口新增本报告，并修改 `PROJECT_STATUS.md`、文档索引、实施计划、技术栈基线和许可证报告；最终提交后 `git status --short` 应为空。

| 提交 | 内容 |
|---|---|
| `6382993` | 冻结 M0 技术基线 |
| `18a0a53` | 初始化 monorepo 工具链 |
| `66fa369` | 建立本地基础设施基线 |
| `45a40b3` | 建立 API 基础 |
| `95b942c` | 建立 Temporal 平台烟雾 Workflow |
| `044cde8` | 建立健康工作台 |
| `a699ccc` | 建立生成契约与安全门禁 |
| `5030860` | 建立集成与架构门禁 |
| `dd2f3e4` | 补齐开发文档与 Runbook |
| `4ba1c55` | 修复容器安全的迁移命令 |
| `bc11d9c` | 修复根 Python 同步和许可证扫描真实性 |

## 9. 遗留问题与非阻断警告

- M0 尚待独立验收；这不是 M1 开工授权；
- Web 当前单一健康工作台产物约 `746.75 kB`，Vite 给出大于 500 kB 的拆包建议；不影响 M0，后续真实页面增加时应按路由拆包；
- FastAPI/Starlette 测试栈产生 2 条上游弃用警告，不影响当前测试；后续在批准的补丁版本更新中处理；
- 当前开发机的 Docker Hub DNS 异常仍存在，本地只允许使用摘要完全一致的镜像传输入口；
- 首批真实 Skill、Connector、客户身份系统、记忆/向量方案和客户业务场景仍需独立决策，详见[开放问题](../architecture/OPEN_QUESTIONS.md)。

## 10. 唯一下一步

M0独立验收通过后，可以编写并下发GridCrew M1正式任务书。
