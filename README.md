# GridCrew

GridCrew 是面向电力行业的数字员工协作、装配、运行与治理平台。M0 运行骨架与 **M1 平台基础及核心领域模型**均已独立验收通过。M2 的 S0—S7 已通过阶段实施门禁并冻结候选。**S8 完整复验通过但独立权限补证受工具风控阻断，M2 未正式验收。用户已批准 M3 有限并行软件实现，纯契约、Gateway 接口/结构化校验和合成评测准备已交付；执行接入与正式发布门禁不变。** 实现见 [M2 执行与验收报告](docs/tasks/GridCrew_M2_执行与验收报告.md)，停点见 [S8 过程报告](docs/tasks/GridCrew_M2_独立验收报告.md)，新增软件见 [M3 有限并行执行记录](docs/tasks/GridCrew_M3_有限并行软件执行记录.md)。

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
python scripts/gridcrew.py verify-m1
python scripts/gridcrew.py verify-m2
pnpm test:e2e
```

`verify-m1` 是里程碑验收入口，只能使用专属 Compose project、非占位配置和可清理的隔离数据卷；日常开发不要对共享环境执行。

`verify-m2` 从确定源码快照独立克隆、按锁文件安装，实际执行 M0/M1/M2、恢复和浏览器门禁；成功才清理本次专属资源，失败保留证据，不自动重试或清理历史栈。它不执行 S8 或 M3，详见[统一命令](docs/development/COMMANDS.md)。

常见故障首先运行 `python scripts/gridcrew.py doctor` 与 `python scripts/gridcrew.py status`。首次使用本地登录还需按[本地身份与 OIDC](docs/runbooks/LOCAL_IDENTITY.md)建立受控 GridCrew 映射；详细操作见[开发文档](docs/development/index.md)和[运行手册](docs/runbooks/index.md)。

## 权威资料

- [项目文档索引](docs/index.md)
- [架构与模块边界](docs/architecture/index.md)
- [当前正式任务书：M2 Temporal 可靠执行内核（S7 实施门禁通过，待 S8）](docs/tasks/GridCrew_M2_Temporal可靠执行内核正式任务书.md)
- [M2 阶段拆分与验收标准](docs/tasks/GridCrew_M2_阶段拆分与验收标准.md)
- [M2 执行与验收报告（实施候选，不是独立验收）](docs/tasks/GridCrew_M2_执行与验收报告.md)
- [M2 独立验收过程报告（未通过，待权限补证）](docs/tasks/GridCrew_M2_独立验收报告.md)
- [M3 数字员工装配与Agent运行时正式任务书（V1.2，有限软件已交付，未正式冻结）](docs/tasks/GridCrew_M3_数字员工装配与Agent运行时正式任务书.md)
- [M3 有限并行软件执行记录](docs/tasks/GridCrew_M3_有限并行软件执行记录.md)
- [M3 阶段拆分与验收标准（S0—S7 实施、S8 独立验收）](docs/tasks/GridCrew_M3_阶段拆分与验收标准.md)
- [M1 平台基础与核心领域模型任务书（已验收）](docs/tasks/GridCrew_M1_平台基础与核心领域模型正式任务书.md)
- [M1 执行与验收报告](docs/tasks/GridCrew_M1_执行与验收报告.md)
- [M1 独立验收报告](docs/tasks/GridCrew_M1_独立验收报告.md)
- [M0 独立验收报告](docs/tasks/GridCrew_M0_独立验收报告.md)
- [技术栈基线](docs/architecture/TECH_STACK_BASELINE.md)

## 下一步

冻结引用 `refs/tags/codex/m2-s7-candidate-20261001` 仍指向 `f760b29`，不因 S8 文档进度提交而移动。S8 完整统一复验退出 0，但组织/空间逐路径补证与最终独立判定尚未完成，工具风控限制待解决；如要整改候选，须先获用户授权，再形成新候选并独立复验。远程 CI 未运行，没有配置 Git remote。

2026-10-02 S0 设计准备已执行；2026-10-04 用户批准有限并行实现，2026-10-05 完成独立分支上的纯装配契约、Gateway 端口/校验和 60 例本地合成数据/评分软件，见 [实施计划](docs/tasks/GridCrew_M3_实施计划.md)与[执行记录](docs/tasks/GridCrew_M3_有限并行软件执行记录.md)。正式冻结、完整 S1—S8 与执行接入仍须 M2 收口、模型/费用、依赖实证等条件齐备；24 项最终标准不变。本轮没有真实模型/外部工具调用、持久化、员工发布或部署。
