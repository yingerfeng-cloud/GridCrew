# GridCrew

GridCrew 是面向电力行业的数字员工协作、装配、运行与治理平台。当前仓库正在实施 **M1 平台基础与核心领域模型**：M0 运行骨架已经独立验收，M1 第 0—3 轮已建立核心领域/迁移、真实 OIDC 人类与服务身份、服务端 Session、CSRF、租户选择、RBAC+ABAC、基础对象管理和范围化审计边界。技术事件、文件与 Evidence 仍按后续轮次实施，尚未提供正式任务或审批能力。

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
- 身份与租户：http://127.0.0.1:5173/account
- API 文档：http://127.0.0.1:8000/docs
- 本地 Keycloak：http://127.0.0.1:8081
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

常见故障首先运行 `python scripts/gridcrew.py doctor` 与 `python scripts/gridcrew.py status`。首次使用本地登录还需按[本地身份与 OIDC](docs/runbooks/LOCAL_IDENTITY.md)建立受控 GridCrew 映射；详细操作见[开发文档](docs/development/index.md)和[运行手册](docs/runbooks/index.md)。

## 权威资料

- [项目文档索引](docs/index.md)
- [架构与模块边界](docs/architecture/index.md)
- [当前正式任务书：M1 平台基础与核心领域模型](docs/tasks/GridCrew_M1_平台基础与核心领域模型正式任务书.md)
- [M0 独立验收报告](docs/tasks/GridCrew_M0_独立验收报告.md)
- [技术栈基线](docs/architecture/TECH_STACK_BASELINE.md)

## 下一步

M0 已于 2026-09-20 独立验收通过。M1 已完成第 0 轮设计冻结、第 1 轮领域/迁移、第 2 轮真实身份和第 3 轮授权/审计，下一步进入第 4 轮技术事件；完成 M1 后停止并等待独立验收。
