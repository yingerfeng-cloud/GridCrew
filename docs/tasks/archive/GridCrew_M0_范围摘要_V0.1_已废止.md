状态：Superseded
替代文件：../GridCrew_M0_终局架构冻结与工程骨架正式任务书.md
说明：本文件仅保留历史，不得作为 Codex 执行依据。

# GridCrew M0：终局架构冻结与工程骨架任务书

## 任务定位

M0 的目标是建立最终可演进的工程骨架，不开发大规模业务功能。M0 必须在 M-1 基线通过后独立执行和验收。

## 开始前必须读取

1. `AGENTS.md`
2. `docs/index.md`
3. `docs/architecture/ARCHITECTURE_BASELINE.md`
4. `docs/architecture/adr/index.md`
5. `docs/tasks/GridCrew_R1开发任务总纲.md`
6. PRD V2.2、开发计划 V2.2 和原型说明中与 M0 相关内容

## M0 建议范围

- 技术版本冻结：Node.js、Python、Temporal Server、Temporal SDK、前端、后端、测试和 CI 工具。
- Monorepo 骨架：包边界、命名、脚本和依赖约束。
- React/Vite 前端骨架：仅健康页、路由骨架和基础布局，不开发正式业务页面。
- FastAPI 后端骨架：健康检查、配置加载、日志和错误结构，不开发业务接口。
- Temporal Server 与 Worker 骨架：最小真实 Workflow 与 Activity 健康链路。
- Agent Worker 与 Tool Worker 边界：只建立接口和职责，不实现完整 Agent 或业务 Tool。
- PostgreSQL：连接、迁移框架、基础健康检查。
- MinIO：对象存储连接和健康检查。
- OpenTelemetry Collector：API 与 Worker 最小追踪贯通。
- Docker Compose 本地环境：PostgreSQL、Temporal、MinIO、OTel Collector 和应用骨架。
- 配置和密钥管理：`.env.example`、本地配置说明、密钥禁止入仓。
- 日志规范：结构化日志、关联 ID、租户字段和敏感字段屏蔽。
- 数据迁移框架：迁移、回滚、测试命令。
- 共享 Contracts 包：事件、错误、基础 DTO 和 Schema 边界。
- CI：格式化、Lint、类型检查、单测、架构测试、最小集成测试。
- Windows/WSL2 开发说明：路径、Docker 挂载和启动停止命令。
- README 和开发者手册。

## M0 禁止范围

- 不开发完整聊天系统。
- 不开发正式员工业务页面。
- 不实现完整 Agent 能力。
- 不实现业务 Skill。
- 不接客户系统。
- 不用数据库任务表代替 Temporal。
- 不生成大量假数据页面。
- 不实现 R2/R3 功能。
- 不修改 PRD、开发计划或高保真原型业务内容。

## M0 验收门禁

- 一条命令或清晰步骤启动本地依赖。
- Web/API/Worker 健康检查通过。
- Temporal Web 可访问。
- 最小 Workflow 与 Activity 真实执行。
- 任务失败和重试可观察。
- PostgreSQL 迁移可执行和回滚。
- OpenTelemetry 至少贯穿 API 与 Worker。
- 无密钥进入仓库。
- 格式化、Lint、类型检查、单测和架构测试全部通过。
- CI 执行同样门禁。
- Windows 路径和 Docker 挂载验证。
- 工程骨架与最终架构一致。
- 不存在第二套任务执行逻辑。

## M0 交付物

- 工程目录结构和包边界说明。
- 技术版本冻结记录。
- 本地开发启动、停止和验证说明。
- 最小健康工作流执行记录。
- CI 配置和质量门禁记录。
- 架构依赖约束说明。
- M0 验收报告。

## 停止条件

遇到以下情况必须停止并报告：需要替用户决定重大技术路线、发现 PRD 与开发计划核心冲突、需要修改源资料内容、Git 操作可能覆盖历史、无法建立真实 Temporal 最小链路、密钥或客户真实数据存在入仓风险。

## M0 结束后必须停止

完成 M0 后停止，输出完整结果，不自动进入 M1，等待独立验收和整改。
