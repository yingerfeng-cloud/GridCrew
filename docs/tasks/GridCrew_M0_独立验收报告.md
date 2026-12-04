# GridCrew M0 独立验收报告

日期：2026-09-20（Asia/Shanghai）

结论：**整改后通过，可下发 M1 正式任务书。**

## 1. 验收对象与方法

本轮由 Codex 在 M0 实施完成之后重新执行审查，不直接沿用实施报告的“通过”结论。初始审查提交为 `137d9bb`；应用及契约整改提交为 `116503d`，CI 整改提交为 `0cb126e`，事件目录对齐提交为 `76f117d`。最终验收范围为上述提交及对应文档，属于本地工程验收，不是客户环境生产验收。

依据为 [M0 正式任务书](GridCrew_M0_终局架构冻结与工程骨架正式任务书.md)、AGENTS.md、架构基线与已接受 ADR。[原实施报告](GridCrew_M0_执行与验收报告.md)作为历史证据保留，不改写其当时的测试数量和结论。

方法包括：代码与 CI 配置核查、独立设计反例、先复现失败再验证修复、完整本地门禁，以及新临时克隆和新 PostgreSQL/SeaweedFS 数据卷中的真实集成、浏览器、恢复与可观测性复验。测试进程使用锁定工具链；本地配置和下载缓存不作为业务状态复用。

新克隆真实服务验收基于 `116503d`；随后对 CI 和未参与 Smoke 运行的预留事件契约进行补充修复，在最终工作区重跑完整门禁。后两项修复不改变 Smoke Workflow、Activity 或存储运行逻辑，未将先前的真实回执冒写为后续提交重新执行的回执。

## 2. 初验发现与整改

| 编号 | 初验问题 | 影响与整改 | 复验 |
|---|---|---|---|
| M0-A01 | 路由层 404/405 返回框架的 `detail`，未进入统一错误处理 | 捕获 Starlette HTTPException 基类，返回 ErrorEnvelope，同时保留 405 的 Allow 头 | 两个反例先失败，修复后单元与真实 HTTP 验证通过 |
| M0-A02 | `/health/ready` 的 503 实际为 HealthResponse，OpenAPI 却声明 ErrorEnvelope；Smoke 漏报 502/503/504 | 修正响应声明并重新生成 OpenAPI 和 TS Contracts | 运行时响应校验、三类错误响应契约和漂移门禁通过 |
| M0-A03 | Compose 未显式配置开关时默认开启 Smoke，会覆盖生产 Settings 的默认关闭 | Compose 默认改为 false；本地开发通过明确配置 true 开启 | 生产环境、未设置开关时解析结果为 false；回归测试通过 |
| M0-A04 | CI 基线步骤要求分支必须为 main，而 PR 默认使用 detached merge commit | CI 继续执行全部文档/哈希/语义/归档检查，只去掉本地开工分支约束；本地命令保留该约束 | 在 detached 临时克隆中复现原命令失败，修正后的 CI 基线命令通过；三项 CI 架构检查通过 |
| M0-A05 | 预留 EventEnvelope 使用 event_version，缺少冻结目录规定的组织/空间、actor、causation 与幂等字段 | 对齐 schema_version 及完整必需字段，保留 producer 扩展；技术 system 范围显式为 null；重新生成 OpenAPI/TS | 新增字段完整性、序列化和错误版本名反例；先 2 失败/4 通过，修复后 6 通过，最终完整门禁通过 |

首组反例测试为 7 失败、9 通过；修复后同组测试为 16 通过。事件契约补充复验结果见 M0-A05。没有删除测试、放宽错误结构或替换真实集成结果；事件字段对齐现有冻结目录，不改变架构决策，也不提前实现 M1 业务事件投递。

## 3. 实测结果

| 项目 | 结果 |
|---|---|
| 完整 `python scripts/gridcrew.py check` | 通过；前端格式、Lint、类型、构建、Contracts、Ruff、mypy、pytest、安全与严格基线均通过 |
| Python 非集成测试 | 最终 51 通过，含 Temporal Test Environment 重试历史和 Replay |
| 前端测试 | 7 通过 |
| Ruff / mypy | 格式与静态检查通过；61 个源文件类型检查通过 |
| 新克隆 `bootstrap/up/migrate/smoke` | 全部通过；72 个 Python 安装项；新基础设施数据卷 |
| 真实集成 | 2 通过；迁移 head→base→head，跨 Worker 幂等执行及 S3 checksum |
| Chrome Playwright | 1 通过；健康页读取真实 API 并完成 Smoke |
| Worker 恢复 | 通过；停止 Tool Worker 后请求等待，恢复后原执行完成 |
| 真实错误响应 | 404/405 均为统一错误结构 |
| Trace / Metrics | 9 个 Span 覆盖 API 与三个 Worker；四服务指标均可查询 |
| 日志与 Trace 敏感值核验 | 对本地凭据逐项比对，命中 0；不输出凭据 |
| 容器身份 | API/三 Worker UID 10001；Web UID 1000 |
| 健康与 S3 | API/Web HTTP 200；S3 匿名访问 HTTP 403 |
| 安全及许可证 | 最终 209 个源文件扫描通过；本工作区安装集合 382 个 Node、60 个 Python 第三方包通过 |
| 基线与工作区 | 权威源哈希、链接、语义与归档检查通过；整改已提交 |

许可证数量取决于本机安装集合；原 M0 干净克隆报告为 380 个 Node 包，本工作区扫描包含另外两个已安装包。两次均通过现有白名单，此差异不代表新增依赖，整改没有变更锁文件。

GitHub Actions 尚未在远程仓库触发，本轮验证的是流水线配置、对应本地命令和 detached checkout 场景，不宣称存在远程 CI 成功运行记录。

## 4. 新的真实运行证据

| 字段 | 值 |
|---|---|
| Workflow Type | `GridCrewPlatformSmokeWorkflow` |
| Workflow ID | `gridcrew-smoke-865d37b1-800c-4dd3-94d4-599bfa7e8924` |
| Run ID | `01a0bc15-2a0e-75f8-8fdc-99c94010a2b5` |
| Trace ID | `fc97a4a523c6321dd9ff2704c5bc6361` |
| Activity attempt | 2 |
| PostgreSQL / S3 / checksum | ok / ok / true |
| Task Queues | `gridcrew.platform.smoke`、`gridcrew.tool.default`、`gridcrew.artifact.default` |
| 时间（UTC） | 2026-09-19T23:51:38.778181Z—2026-09-19T23:51:40.121702Z |
| 恢复演练 Workflow ID | `gridcrew-smoke-05b96e7e-81d1-437f-93d9-c9b1fff9dc1f` |
| 恢复演练 Run ID | `01a0bc16-4d1f-7e5f-b14c-9d78036b0f0d` |

临时验收项目为 `gridcrew-m0-acceptance-qqeyyl`。验收结束已清理其容器和专属测试数据卷，测试数据已删除、可通过测试重新生成；原 GridCrew PostgreSQL/SeaweedFS 数据卷及其他项目数据卷已确认保留。

## 5. 验收边界与交接

M0 工程目标通过，未发现阻断 M1 任务书下发的遗留项。前端单包大小警告、测试依赖弃用警告和本机 Docker Hub 网络入口问题沿用原报告记录；不将其描述为生产已验证。

正式身份、权限、租户隔离、基础审计、Artifact/Evidence、Outbox 和备份恢复尚未实现，属于 M1 的明确交付项。M1 必须保留本轮补充的反例与门禁，并保持 Temporal 为唯一正式执行权威。

根据用户本轮指令，下发 [GridCrew M1：平台基础与核心领域模型正式任务书](GridCrew_M1_平台基础与核心领域模型正式任务书.md)。本轮完成任务书编写与下发，M1 实现状态为待开工。
