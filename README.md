# GridCrew

GridCrew 是面向电力行业的数字员工协作、装配、运行与治理平台。当前仓库处于 **M0 工程骨架**：具备真实可运行的 Web、API、Temporal Workers、PostgreSQL、S3 兼容对象存储和 OpenTelemetry 链路，但**尚未提供正式租户、用户、数字员工、任务、审批或业务场景能力**。

## 一键开始

准备 Docker Desktop、Node.js 24.18.0、pnpm 11.17.0、Python 3.13.14 和 uv 0.12.16，然后执行：

```bash
cp .env.example .env
# 将 .env 中所有 change-me 替换为仅供本机使用的值
python scripts/gridcrew.py doctor
python scripts/gridcrew.py bootstrap
python scripts/gridcrew.py up
python scripts/gridcrew.py migrate
python scripts/gridcrew.py smoke
```

打开：

- 健康工作台：http://127.0.0.1:5173/health
- API 文档：http://127.0.0.1:8000/docs
- Temporal UI：http://127.0.0.1:8088
- Jaeger：http://127.0.0.1:16686

停止环境：

```bash
python scripts/gridcrew.py down
```

## M0 真实链路

```text
Browser → FastAPI → Temporal Workflow
                    ├─ Tool Worker → PostgreSQL
                    └─ Artifact Worker → S3 写入/读取/校验/清理
                         ↓
              OpenTelemetry Collector → Jaeger / Metrics
```

Temporal 是唯一可靠执行权威。PostgreSQL 只保存平台技术数据和后续业务事实，不承担第二套工作流状态机。

## 常用门禁

```bash
python scripts/gridcrew.py test
python scripts/gridcrew.py check
python scripts/gridcrew.py security
pnpm test:e2e
```

常见故障首先运行 `python scripts/gridcrew.py doctor` 与 `python scripts/gridcrew.py status`。详细操作见[开发文档](docs/development/index.md)和[运行手册](docs/runbooks/index.md)。

## 权威资料

- [项目文档索引](docs/index.md)
- [架构与模块边界](docs/architecture/index.md)
- [当前正式任务书：M1 平台基础与核心领域模型](docs/tasks/GridCrew_M1_平台基础与核心领域模型正式任务书.md)
- [M0 独立验收报告](docs/tasks/GridCrew_M0_独立验收报告.md)
- [技术栈基线](docs/architecture/TECH_STACK_BASELINE.md)

## 下一步

M0 已于 2026-09-20 独立验收通过，M1 正式任务书已下发、待开工。当前可运行能力仍为 M0 工程骨架，M1 实现尚未开始；收到开工指令后先执行任务书第 0 轮，完成 M1 后停止并等待独立验收。
