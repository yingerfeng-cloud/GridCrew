# GridCrew M1 独立验收报告

日期：2026-09-22（Asia/Shanghai）

结论：**独立验收通过；M1 可以正式收口，但本结论不构成 M2 开工授权。**

## 1. 验收对象与方法

本轮由 Codex 在 M1 第 0—7 轮实施停止后重新取证，不沿用实施报告的“已通过”结论。独立验收对象为 `main` 分支提交 `18d74d2f89751679eb12b9bdbe088ffa68ec5482`，验收依据为 [M1 正式任务书](GridCrew_M1_平台基础与核心领域模型正式任务书.md)、AGENTS.md、架构基线与相关已接受 ADR。

验收先复核权威资料、实施边界、验收器与测试覆盖，再从该提交建立全新临时克隆，生成随机本地凭据，使用专属 `gridcrew-m1-independent` Compose project、主机 PostgreSQL 端口 `16433` 和全新 PostgreSQL/SeaweedFS 卷执行锁定安装、完整门禁与真实服务验收。恢复演练使用独立的 `gridcrew-m1-independent-restore` 项目和空卷。所有必需 pytest 与 Playwright 测试均禁止 skip。

本轮是本地工程独立验收，不是客户环境或生产环境验收。GitHub Actions 未在远程仓库运行，不把本地成功表述为远程 CI 成功。

## 2. 独立审查结论

| 审查项 | 结论 | 独立证据 |
|---|---|---|
| M1 范围边界 | 通过 | 实际数据库只有身份、租户、IAM、岗位/数字员工基础资料、Artifact/Evidence、审计和技术事件平台表；没有 Task、Approval 或 EmployeeRelease 发布表，也没有对应执行入口。 |
| 单一执行权威 | 通过 | Temporal 继续承担可靠执行；PostgreSQL 仅保存业务事实、审计、Outbox/Inbox 和查询投影，没有第二套任务状态机。 |
| 身份与授权 | 通过 | 真实 Keycloak OIDC code+PKCE、client credentials、服务端 Session/CSRF、双租户隔离、四角色矩阵及提权反例全部通过。 |
| 审计与事件 | 通过 | 事实/Audit/Outbox 同事务、拒绝安全审计、重复/乱序/竞争认领/确认前崩溃/毒事件/重放测试通过。 |
| Artifact/Evidence | 通过 | 真实 S3 上传下载、摘要、不变版本、独立授权、失败补偿、恢复后历史字节校验通过；匿名 S3 访问实测返回 HTTP 403。 |
| 数据库最小权限 | 通过 | 应用角色没有数据库或 public schema 的 CREATE 权限，也没有 DELETE、TRUNCATE、REFERENCES 或 TRIGGER 表权限。 |
| 运行身份与容量 | 通过 | API、三个 Worker 与 event publisher 以 `10001:10001` 运行，Web 以 `node` 运行；SeaweedFS 实际进程包含 `-volume.max=100`。 |
| 可恢复性 | 通过 | GridCrew、Keycloak 与 S3 协调备份恢复到空隔离目标，逐表/逐对象核验和恢复后浏览器闭环通过，非空目标拒绝测试通过。 |
| 清理与隔离 | 通过 | 源/恢复验收项目、网络、命名卷及本轮匿名 Jaeger 卷均已删除；验收前后的既有容器与卷清单一致。 |

未发现阻断 M1 收口的代码、架构、安全或运行问题。审查发现 `docs/architecture/index.md` 的阶段文字仍停留在“M1 第 0—4 轮”；该项属于状态文档漂移，已在本次验收收口中更正为 M1 独立验收通过，没有修改架构决策或业务实现。

## 3. 完整门禁结果

| 项目 | 实测结果 |
|---|---|
| 全新克隆与锁定安装 | 通过；Python、Node 依赖均按锁文件安装，Temporal Test Server 二进制 SHA-256 为 `99f1ee386afbed152206852113bf83735825c7edb7aa805c2c74b4219414f927` |
| 前端/TypeScript | 8 项测试通过；格式、Lint、类型、OpenAPI 生成一致性及生产构建通过 |
| Python 非集成 | 144 项通过，0 失败、0 skip；包含 Temporal Test Environment 重试与 Replay |
| 静态与基线 | Ruff、mypy（145 个源文件）、Secret、许可证、架构边界和严格源基线全部通过 |
| 真实 M0/M1 集成 | 26 项通过，0 失败、0 skip |
| M0 认证 Smoke | 通过；数据库、对象存储与 checksum 均为 `ok/ok/true`，Tool Activity 第 2 次尝试成功 |
| Worker 恢复 | 通过；停止 Tool Worker 后原 Workflow 等待，恢复后继续完成 |
| 源环境浏览器 | 3 项预期、0 skip、0 unexpected |
| 备份恢复集成 | 1 项通过，0 skip |
| 恢复环境浏览器 | 1 项预期、0 skip、0 unexpected |
| 最终验收器 | `M1 verification passed with 0 skipped tests.` |

第一次在受限沙箱执行非集成套件时，Temporal 官方临时测试进程因系统拒绝本地进程能力而失败；同一命令随后在本机受控环境完整重跑，144 项全部通过。这是验收执行环境限制，不是产品断言失败，也没有通过跳过测试规避。

## 4. 新的真实运行证据

| 字段 | 值 |
|---|---|
| Source project | `gridcrew-m1-independent` |
| Restore project | `gridcrew-m1-independent-restore` |
| Workflow ID | `gridcrew-smoke-e699a92d-d994-4d40-90eb-9d1e85e1e9c2` |
| Run ID | `01a0c657-0fe6-7572-a135-77e2e2c0bf08` |
| Trace ID | `7ae0702f21982cab2cbe61e555878d03` |
| Worker 恢复 Workflow ID | `gridcrew-smoke-1960020f-9584-4016-9e27-0389762b148c` |
| Worker 恢复 Run ID | `01a0c657-213f-77c9-a5e9-9b3617cce5bc` |
| Backup ID | `3b61bb42-d84d-45cf-b2e0-c989f66e4c28` |
| Schema head | `0009_artifact_security_scope` |
| 数据/对象 | GridCrew 33 张表、Keycloak 100 张表、1 个对象；对象摘要一致 |
| 耗时 | 备份 0.789 秒；恢复 1.166 秒；验收器总计 383.775 秒 |
| 敏感归档 | 未保留 |

验收工具为 Node.js 24.18.0、pnpm 11.17.0、Python 3.13.14、uv 0.12.16、Docker 29.7.2、Docker Compose 5.4.0 与 Google Chrome 153.0.8010.50。基础镜像按技术栈基线的标签和 OCI 摘要使用；镜像代理仅作为摘要一致的传输入口。

## 5. 清理证明与既有资源保护

验收前后 Docker 容器和卷清单一致。本轮创建的两个 Compose 项目、网络、PostgreSQL/SeaweedFS 卷、匿名 Jaeger 卷及临时克隆均已删除，测试数据不可恢复但可由验收流程重新生成。

用户既有 `gridcrew-m1-round3a-postgres-1` 在验收前后均为容器 `22274f5441c1`，保持健康运行；`gridcrew_gridcrew-postgres`、`gridcrew_gridcrew-seaweedfs`、`gridcrew-m1-round3a_gridcrew-postgres` 及其他项目卷均未变更。

## 6. 验收边界与交接

M1-01—M1-12 已满足正式任务书要求，M1 状态更新为“独立验收通过”。Vite 仍提示主 JavaScript chunk 约 888 kB，测试栈仍有一条上游弃用警告；两者不影响 M1，通过后可在获批的后续里程碑中处理。

M1 没有实现正式 Task/Approval/定时/补偿、EmployeeRelease 发布、Agent Runtime、Model Gateway、Tool Gateway、客户 Connector 或生产 SSO。首批真实 Skill、Connector、客户身份系统和业务场景仍需独立决策。

当前停止在 M1 边界。只有收到新的明确授权并具备正式任务书后，才能进入 M2；本报告不编写、不下发也不执行 M2。
