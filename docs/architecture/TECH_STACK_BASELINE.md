# GridCrew M0 技术栈基线

> 状态：M0 第 0 轮冻结  
> 冻结日期：2026-09-19  
> 适用范围：M0 工程骨架与平台烟雾链路

## 1. 决策边界

- 本文落实正式 M0 任务书，不改变既有架构 ADR。
- Temporal 是唯一可靠执行内核；PostgreSQL 仅保存业务事实和查询投影。
- M0 不引入正式业务模型、LangGraph、模型厂商 SDK、业务 Connector、Redis、Keycloak 或 pgvector。
- TypeScript 由 pnpm workspace 管理，Python 由 uv workspace 管理；M0 不引入 Nx 或 Turborepo。
- 依赖以 `pnpm-lock.yaml`、`uv.lock` 和镜像 digest 形成最终精确锁定；版本解析结果在锁文件生成后回填本表。

## 2. 开工环境实测

| 项目 | M0 预定 | 2026-09-19 实测 | 状态 |
|---|---:|---:|---|
| Git | 可用，默认分支 `main` | `2.50.1 (Apple Git-155)`，`main` | 通过 |
| Node.js | `24.18.0` LTS | `24.18.0` | 通过 |
| pnpm | `11.17.0` | `11.17.0`（Corepack） | 通过 |
| Python | `3.13.14` | `3.13.14` | 通过 |
| uv | 记录精确版本 | `0.12.16` (`761ff1379`) | 通过 |
| Docker Engine | Docker Desktop | `29.7.2`，Linux/arm64 | 通过 |
| Docker Compose | Compose v2 | `v5.4.0` | 通过 |
| Git 身份 | 本仓库本地配置 | `yingerfeng-cloud <yingerfeng@gmail.com>` | 通过 |

本机为 macOS arm64，WSL2 不适用。Windows 开发规范在 M0 第 7 轮单独记录。

## 3. 应用依赖版本线

### 3.1 前端

| 依赖 | 冻结版本线 | 用途 | 许可证 |
|---|---|---|---|
| React | `19.2.x` | Web UI | MIT |
| TypeScript | `5.9.x` | 严格类型 | Apache-2.0 |
| Vite | `8.1.x` | 构建与开发服务 | MIT |
| React Router | `8.3.x` | SPA 路由，`ssr: false` | MIT |
| Ant Design | `6.5.x` | 组件底座 | MIT |
| TanStack Query | `5.x` | API 服务端状态 | MIT |
| Vitest | `4.1.x` | 单元和组件测试 | MIT |
| Playwright | `1.60.x` | 浏览器端到端测试 | Apache-2.0 |
| openapi-typescript | `7.13.0` | OpenAPI 到 TypeScript 契约生成 | MIT |
| ESLint / Prettier | 锁文件精确版本 | 静态检查与格式化 | MIT |

### 3.2 Python

| 依赖 | 冻结版本线 | 用途 | 许可证 |
|---|---|---|---|
| FastAPI | `0.140.x` | HTTP API | MIT |
| Pydantic | `2.13.x` | 跨边界 Schema | MIT |
| Pydantic Settings | 与 Pydantic 兼容稳定版 | 配置 | MIT |
| SQLAlchemy | `2.0.x` | 持久化适配器 | MIT |
| Alembic | `1.20.0` | 数据库迁移 | MIT |
| asyncpg | 锁文件精确稳定版 | PostgreSQL 驱动 | Apache-2.0 |
| Temporal Python SDK | `1.30.0` | Workflow / Activity | MIT |
| httpx | 锁文件精确稳定版 | 测试与 HTTP 客户端 | BSD-3-Clause |
| pytest / pytest-asyncio | `8.x` / 锁文件精确稳定版 | 测试 | MIT / Apache-2.0 |
| Ruff | `0.16.0` | 格式与静态检查 | MIT |
| mypy | 稳定 `1.x` | 核心包类型检查 | MIT |

## 4. 基础设施镜像

以下 digest 均在开工核查时读取 OCI 镜像清单并按 `linux/amd64`、`linux/arm64` 复核。Compose 使用明确 tag；关键镜像的索引 digest 同时记录，避免 tag 漂移无法察觉。

| 组件 | Tag | OCI 索引 digest | arm64 manifest | 许可证 |
|---|---|---|---|---|
| PostgreSQL | `postgres:18.4-bookworm` | `sha256:882236b897e39051d2368c5ccc6cda944904723506b2dfc97f2a8f5bc9afa382` | `sha256:83b9631dbb4121d9235ef910018272798b7d3041ef5b716aa481122d4c49353f` | PostgreSQL |
| Temporal Server | `temporalio/server:1.31.2` | `sha256:b5ecdb8282bededae2a10c36e8d862e27d0bc2d247fc73c5416025997ab4a1da` | `sha256:65249fda8b49355f2453368171fc39bd3922c0ec26a706452fcb9ab6a14c750d` | MIT |
| Temporal Admin Tools | `temporalio/admin-tools:1.31.2` | `sha256:dbc5fcd6ee8f0f4d808bf765af9a87dea9d8a283abfdcfbd2fc148496ba66107` | `sha256:23af7ffb81f65d26b4b28387d680ec6f1deeae71b8beaee4dbed7880e4582727` | MIT |
| Temporal UI | `temporalio/ui:2.54.1` | `sha256:ff0943fe532b8e33c46cd28b29e81e0ce0b6f55b9ee50a38ef1b437cc4de3fa5` | `sha256:30c5afbff06570156398b97ab5238d0c66185837c6d13401939eab1f0afdeb9f` | MIT |
| SeaweedFS | `ghcr.io/chrislusf/seaweedfs:4.47` | `sha256:ce9e796f1fe6f06968f4c04bdaf8f678dad9c8acdfef3d244133d71bfa6bf882` | `sha256:d4cf67729aa8777e1a43a5b61d72e5b96179e4b7bac9a221cb14cbc2036cb32e` | Apache-2.0 |
| OTel Collector Contrib | `ghcr.io/open-telemetry/opentelemetry-collector-releases/opentelemetry-collector-contrib:0.157.0` | `sha256:f2f01157055a9b2aab9df7118e1f1c9abf345e99b23bc7a2bc791db374a7d0f6` | `sha256:1fef9f07f04eb6775b4076ea4f817d6b7b9050e23e52941f0756ba08df798ea6` | Apache-2.0 |
| Jaeger | `quay.io/jaegertracing/jaeger:2.21.0` | `sha256:3d0ac795ff98aa04d1be04311d2dac6c25b4bfc8322dc02e53bc5b170c5018c3` | `sha256:45a405b6e16cebbf8b17c4cb7939fa209dc84513f40679571f36382f7dac5d7e` | Apache-2.0 |

自建 API、Worker 和 Web 镜像使用：

- `public.ecr.aws/docker/library/python:3.13.14-slim-bookworm`；
- Python 镜像索引 digest：`sha256:67a1e1f215ccda113cfc024e8639049257e88f273898f595b61476d128d387e8`；
- `public.ecr.aws/docker/library/node:24.18.0-alpine3.23`，索引 digest `sha256:595398b0081eacda8e1c4c5b97b76cd1020e4d58a8ebcb4843b9bca1e79e7436`。
- uv 构建镜像 `ghcr.io/astral-sh/uv:0.12.16`，索引 digest `sha256:adc68cd785ca65ea25c0611043b0a00b4ea3a22e1b54102fc084406d888082ee`。

Docker Hub 在当前开发机被本地网络错误解析。Compose 因此允许通过本地 `.env` 覆盖 `POSTGRES_IMAGE`、`TEMPORAL_SERVER_IMAGE`、`TEMPORAL_ADMIN_TOOLS_IMAGE` 和 `TEMPORAL_UI_IMAGE`；默认值保持官方镜像名。当前使用的 `docker.1ms.run` 只作为传输入口，只有在其 OCI 索引摘要与上表完全一致时才允许使用，不构成新的供应链权威源。

## 5. 锁文件实际解析版本

M0 第 1 轮生成的 `pnpm-lock.yaml` 和 `uv.lock` 已解析出以下关键版本：

| 范围 | 实际解析版本 |
|---|---|
| Web | React `19.2.8`、React Router `8.3.1`、Vite `8.1.5`、Ant Design `6.5.4`、TanStack Query `5.103.1` |
| TypeScript 测试与构建 | TypeScript `5.9.3`、Vitest `4.1.11`、Playwright `1.60.0`、openapi-typescript `7.13.0` |
| API / Schema | FastAPI `0.140.13`、Pydantic `2.13.5`、Pydantic Settings `2.15.0`、Uvicorn `0.35.0` |
| 持久化 | SQLAlchemy `2.0.54`、Alembic `1.20.0`、asyncpg `0.31.0` |
| Workflow | Temporal Python SDK `1.30.0` |
| 可观测性 | OpenTelemetry Python `1.44.0`、structlog `25.5.0` |
| Python 测试与检查 | pytest `8.4.2`、pytest-asyncio `1.4.0`、Ruff `0.16.0`、mypy `1.20.2` |
| 对象存储 | boto3 `1.43.98`、botocore `1.43.98` |

锁文件仍以 PyPI 与 npm 官方注册表作为来源权威。当前网络下仅下载传输使用镜像，安装内容继续受锁定版本和包完整性校验约束。

## 6. 选择理由

- 版本遵循正式 M0 任务书，不擅自升级主版本。
- Temporal Server 使用正式 `server` 镜像；不采用已弃用的 `auto-setup` 作为长期启动路径，Schema 初始化由 Admin Tools 单独完成。
- SeaweedFS 仅通过 S3 兼容边界接入，领域层不依赖具体实现，且许可证满足默认分发要求。
- PostgreSQL 采用单实例、三数据库、应用与 Temporal 分离用户；不会承载第二套工作流状态机。
- OTel Collector 统一接收 OTLP，Jaeger 只承担本地 Trace 查询。
- 所有外部依赖版本最终由锁文件精确解析；禁止 `latest`。

## 7. 变更控制

- 本文版本线、关键镜像或架构边界的变化必须有任务书授权；重要架构变化必须新增 ADR。
- 补丁版本更新必须同时更新锁文件、许可证报告、镜像摘要与验证证据。
- 本机镜像代理只允许做内容等价替换，不能绕过 digest 核验。

## 8. M0 许可证门禁

- `uv run python scripts/license_gate.py` 在锁定的 Python 工作区环境中扫描 Node 与 Python 第三方包，拒绝不在显式白名单内的许可证，并输出 `artifacts/licenses/license-report.json` 机器报告。
- 2026-09-20 在最终干净克隆中实测覆盖 380 个 Node 第三方包和 60 个 Python 第三方包，均通过白名单；未发现 GPL、AGPL、未知或无声明的外部依赖。
- GridCrew workspace 内部包不作为第三方依赖统计；完整结论记录于 [M0 第三方许可证报告](../compliance/M0_THIRD_PARTY_LICENSE_REPORT.md)。

## M3 正式依赖增量（2026-10-09）

本文件保留 M0 原冻结范围；用户明确批准的 LangGraph / SDK / WebSocket 正式采用及配置包已有 dotenv 版本直接声明，见[M3 增量基线](M3_TECH_STACK_BASELINE.md)。执行权威和 Accepted ADR 不变。
