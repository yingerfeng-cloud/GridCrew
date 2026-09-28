# GridCrew Project Status

Current Release: R1
Current Milestone: M2 (S0-S5 Gates Passed; S6 Not Started)
M-1: Completed
M-1C: Completed
M0: Independently Accepted (2026-09-20)
M1: Independently Accepted (2026-09-22)
M2: S0-S7 Authorized; S5 Gate Passed; S8/M3 Not Authorized (2026-09-28)
Git Baseline: Committed on main

## 已冻结决策

- Temporal 是正式执行权威；PostgreSQL 保存业务事实和查询投影，不构成第二套状态机。
- Position/AccessRole、DigitalEmployee/EmployeeRelease、Artifact/Evidence 均为不同语义对象。
- Model Gateway 和 Tool Gateway 是外部调用的统一边界；Agent Runtime 不拥有企业任务生命周期。
- 统一事件 Envelope、Outbox 发布链路、幂等与审计语义已在 M-1C 冻结。
- ADR-012 已获用户批准：M2 仅前置最小不可变员工运行快照及开发/验收受控导入，完整员工装配与发布仍属 M3；用户后续已单独授权 S0—S7 实施，不包括 S8/M3。

## 权威与阶段边界

用户提供的 [M0 正式任务书](docs/tasks/GridCrew_M0_终局架构冻结与工程骨架正式任务书.md) 是 M0 唯一执行依据，已原样归档并完成第 0—8 轮执行。历史 [M0 范围摘要](docs/tasks/archive/GridCrew_M0_范围摘要_V0.1_已废止.md) 已废止。原型 V2.2 保留历史权威链，V3.1 作为最新批准的交互参考纳入基线。

2026-09-20，M0 经独立反例审查、整改和全新环境复验通过，证据见 [M0 独立验收报告](docs/tasks/GridCrew_M0_独立验收报告.md)。M1 随后按 [正式任务书 V1.0](docs/tasks/GridCrew_M1_平台基础与核心领域模型正式任务书.md)完成第 0—7 轮：领域与迁移、真实人类/服务身份、租户授权与审计、技术事件、Artifact/Evidence、最小界面与运维以及最终验收均已收口。实施证据见 [M1 执行与验收报告](docs/tasks/GridCrew_M1_执行与验收报告.md)。

2026-09-22，提交 `18d74d2` 在全新克隆、独立 Compose project 和空卷中完成独立复验：144 项非集成 Python、8 项前端/TypeScript、26 项真实集成、1 项备份恢复集成与 4 项 Playwright 全部通过，0 skip；真实 OIDC、M0 Smoke、Worker 恢复、数据库/S3、可观测性及恢复后浏览器闭环均通过。临时资源已清理，用户既有容器和卷未变。证据见 [M1 独立验收报告](docs/tasks/GridCrew_M1_独立验收报告.md)。M1 已独立验收通过，收口提交为 `2e7e458`；未获得 M2 开工授权。

## M2 实施状态

[M2：Temporal 可靠执行内核正式任务书](docs/tasks/GridCrew_M2_Temporal可靠执行内核正式任务书.md) V1.0 与[阶段拆分与验收标准](docs/tasks/GridCrew_M2_阶段拆分与验收标准.md)已编制：S0—S7 实施、S8 独立验收，共 20 项正式验收门禁。覆盖三类 Workflow、可靠命令、补参/审批、Schedule、取消/补偿、投影、历史兼容与包含 Temporal 的恢复演练。

M2-D01 已由用户明确批准并记入 [ADR-012](docs/architecture/adr/ADR-012-m2-minimal-executable-release.md)。S0 `e4a9358`、S1 `2ee3b56`、S2 `1f384f3`、S3 `822dbff`、S4 `1094834` 已分别通过阶段门禁并提交；S5 已完成故障、取消、补偿与受控恢复门禁，由本次独立阶段提交保存，S6/S7 未开始。详细修改、失败/修复、验证证据和剩余问题见 [M2 实施计划](docs/tasks/GridCrew_M2_实施计划.md)第 12 节。S7 后必须冻结候选并停止，S8 独立验收另行执行，不进入 M3；当前不能宣称 M2 正式验收通过。

## M1 验收结果

- 身份与权限：真实 Keycloak OIDC code+PKCE、client credentials、服务端 Session/CSRF、双租户多主体和默认拒绝 RBAC+ABAC 已完成。
- 平台事实：Tenant、Organization、Workspace、Principal、Role/Policy、Position、DigitalEmployee、Artifact/Evidence、Audit/Outbox/Inbox 已完成；没有 Task、Approval 或 EmployeeRelease 发布表。
- 可靠性：同事务事实/Audit/Outbox、独立 publisher、幂等投影、真实 S3 文件流水线、协调备份与空隔离目标恢复已完成。
- 验收：144 项非集成 Python、8 项前端/TypeScript、26 项真实集成、1 项备份恢复集成和 4 项 Playwright 全部通过，0 skip；远程 CI 未运行。
- 独立抽查：实际库无 Task/Approval/EmployeeRelease 发布表；应用角色无 CREATE、DELETE 或 TRUNCATE 权限；匿名 S3 为 403；核心服务非 root；SeaweedFS `-volume.max=100` 生效。

## M0 实施历史

以下为各轮当时的实施记录；历史“进入下一轮”及“等待独立验收”描述不代表当前状态，当前状态以上节和独立验收报告为准。

M0 第 0 轮已完成：本机工具链、Docker、Git、指定依赖主版本和关键镜像摘要均已核查，[技术栈基线](docs/architecture/TECH_STACK_BASELINE.md) 已冻结。

M0 第 1 轮已完成：pnpm 与 uv workspace、版本文件、锁文件、共享检查配置、统一命令、空 Web/API/Worker 包及 Python/TypeScript 依赖边界测试均已建立并通过门禁。

M0 第 2 轮已完成：PostgreSQL、Temporal、SeaweedFS、OpenTelemetry Collector、Jaeger 及应用容器拓扑已建立；镜像 Tag 与 Digest、回环端口、健康检查、数据库最小权限以及 S3 鉴权边界均经真实运行验证。当前进入第 3 轮 API、Contracts、迁移与基础设施适配器建设。

M0 第 3 轮已完成：统一 Settings、公共错误与健康契约、PostgreSQL/S3 适配器、JSON 日志及 OTLP 基础、FastAPI 生命周期和真实依赖探针均已实现；唯一技术表已完成空库升级、降级和再次升级验证，API 容器以非 root 用户真实启动并通过就绪检查。当前进入第 4 轮 Temporal 平台烟雾链路建设。

M0 第 4 轮已完成：`GridCrewPlatformSmokeWorkflow` 通过独立 Agent、Tool、Artifact Task Queue 跨 Worker 执行，真实完成 Activity 失败重试、PostgreSQL 探针、S3 写读校验与清理；相同 `request_id` 返回相同 Run ID，Temporal Test Environment 重放通过，Worker 停止期间启动的 Workflow 在 Worker 恢复后继续完成。当前进入第 5 轮 Web 健康工作台建设。

M0 第 5 轮已完成：GridCrew 品牌壳层、基础路由、404、全局错误边界和响应式健康页已建立；页面通过 TanStack Query 真实读取 API、PostgreSQL、Temporal、S3、OTel 与三个 Worker 状态，并可触发和保存最近一次真实烟雾测试结果。Vitest 组件测试、生产构建、Compose Web 容器和本机 Chrome Playwright 端到端测试均已通过。当前进入第 6 轮 Contracts、可观测性与安全基础建设。

M0 第 6 轮已完成：FastAPI OpenAPI 已成为 TypeScript Contracts 的单一生成源，生成文件可重复且漂移门禁已接入；Event、Error、Health 与 Smoke 契约均纳入统一文档。浏览器请求、API、Temporal Workflow、Tool/Artifact Activities 的真实 Trace 已在 Jaeger 验证，Collector 同时暴露 API 与三个 Worker 指标。Secret 扫描、许可证白名单与机器报告已建立并通过，当前进入第 7 轮 CI、测试与文档建设。

M0 第 7 轮已完成：GitHub Actions 已建立 baseline-docs、frontend、python、architecture、contracts、integration-smoke、security-and-license 七类独立门禁；真实集成测试覆盖迁移升降级、跨 Worker 重试与幂等、S3 checksum、浏览器健康页和 Worker 停止后恢复。README、开发指南、模块边界与运行手册已补齐，当前进入第 8 轮干净环境重建与最终验收。

M0 第 8 轮已完成：在全新临时克隆和全新 Compose 数据卷中，从锁文件完成依赖同步、镜像构建、服务启动、迁移、Temporal 全链路冒烟、真实集成、浏览器端到端、Worker 恢复、Trace/指标、安全与许可证核验；全部正式命令通过，Git 清洁。实施证据见 [M0 执行与验收报告](docs/tasks/GridCrew_M0_执行与验收报告.md)。当前已停止开发，等待 M0 独立验收，不进入 M1。

## 待确认问题

详见 [docs/architecture/OPEN_QUESTIONS.md](docs/architecture/OPEN_QUESTIONS.md)。首批真实 Skill、Connector 和客户业务场景未被本轮决定。
