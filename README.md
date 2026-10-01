# GridCrew

GridCrew 是面向电力行业的数字员工协作、装配、运行与治理平台。M0 运行骨架与 **M1 平台基础及核心领域模型**均已独立验收通过。M2 的 S0—S6 已分别通过阶段门禁并提交；S7 的完整新克隆、真实任务/浏览器、三类恢复和资源清理门禁已通过，随本阶段提交冻结候选并停止。**S8 独立验收尚未执行，M2 尚未正式验收，不进入 M3。** 实现、实际证据和候选定位见 [M2 执行与验收报告](docs/tasks/GridCrew_M2_执行与验收报告.md)。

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
- [M1 平台基础与核心领域模型任务书（已验收）](docs/tasks/GridCrew_M1_平台基础与核心领域模型正式任务书.md)
- [M1 执行与验收报告](docs/tasks/GridCrew_M1_执行与验收报告.md)
- [M1 独立验收报告](docs/tasks/GridCrew_M1_独立验收报告.md)
- [M0 独立验收报告](docs/tasks/GridCrew_M0_独立验收报告.md)
- [技术栈基线](docs/architecture/TECH_STACK_BASELINE.md)

## 下一步

冻结引用 `refs/tags/codex/m2-s7-candidate-20261001` 唯一指向本 S7 阶段提交。实施到此停止，等待另行授权的 S8 独立验收；不进入 M3。完整员工装配与发布仍属 M3，不在当前最小快照范围内。远程 CI 未运行，没有配置 Git remote；不得将本地门禁描述为绿色远程 CI。
