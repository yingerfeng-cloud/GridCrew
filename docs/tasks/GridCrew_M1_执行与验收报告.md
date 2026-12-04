# GridCrew M1 执行与验收报告

> 执行日期：2026-09-20—2026-09-21
> 状态：实施完成，待独立验收
> 正式任务书：[GridCrew M1：平台基础与核心领域模型正式任务书](GridCrew_M1_平台基础与核心领域模型正式任务书.md)
> 最终干净克隆验证提交：`1e1eb466adda22d46a2f1a8b845a9a89f4cbec9c`

## 1. 总体结论

GridCrew M1 第 0—7 轮已按正式任务书完成。M1-01—12 的本地实施验收全部通过，最终 `verify-m1` 返回 0，所有必需测试真实执行且 `skipped_tests=0`；没有用 Mock、静态页面或文字结论替代真实 OIDC、PostgreSQL、S3、Temporal、浏览器和备份恢复验收。

M1 已建立可供 M2—M7 复用的平台基础：租户/组织/空间和多主体身份、服务端 OIDC 会话、RBAC+ABAC、同事务审计与 Outbox、独立技术事件发布与幂等投影、Artifact/Evidence 分离、真实文件流水线、最小管理界面、可观测性及协调备份恢复。Temporal 仍是正式任务、审批、定时和补偿的唯一可靠执行权威；M1 没有建立 Task、Approval、EmployeeRelease 发布或第二套执行状态机。

最终验收从全新临时克隆、独立 Compose project 和空数据卷开始。验收完成后，隔离恢复项目、源验收项目、数据卷、匿名 Jaeger 卷和临时克隆均已删除；用户既有 `gridcrew-m1-round3a-postgres-1` 保持原容器 ID `22274f5441c1` 且健康，原有卷清单恢复到验收前基线。

本报告标志 M1 实施停止。当前状态是“实施完成，待独立验收”，不是“独立验收通过”；不得自动进入 M2。

## 2. 第 0—7 轮交付结果

| 轮次 | 交付结果 |
|---|---|
| 0 | 冻结 M1 实施计划、领域/数据/API/权限矩阵、身份会话方案、事件和文件一致性方案、技术栈增量与依赖版本。 |
| 1 | 建立 Domain/Application 边界、租户化领域模型、Repository/UoW、31 张 M1 平台事实表、线性迁移、复合约束、组织防环、乐观锁和不可变版本。 |
| 2 | 接入真实 Keycloak；实现 Authorization Code + PKCE、服务端 Session、CSRF、退出、client credentials、固定 issuer/audience/algorithm 和 fail-closed 主体映射。 |
| 3 | 实现 ActorContext、固定动作、RBAC+ABAC、角色/不可变策略、成员、岗位、DigitalEmployee、默认拒绝授权、成功审计、拒绝安全审计和双租户四角色矩阵。 |
| 4 | 实现独立技术 event publisher、Outbox 租约/退避/隔离/重放、Inbox 去重、版本投影和低基数指标；未连接或替代 Temporal 执行生命周期。 |
| 5 | 实现 Artifact/不可变版本、Evidence/关联、受限流式上传、类型校验、SHA-256、S3 staging/finalize/reconcile、逐次授权下载和双端关联授权。 |
| 6 | 实现最小真实 Web 闭环、授权范围和运维指标 API、敏感值检查、开发/权限/事件/文件 Runbook，以及 GridCrew/Keycloak/S3 协调备份与空目标恢复。 |
| 7 | 建立不可跳过的 `verify-m1` 与 CI 门禁；从全新克隆和空卷完成全量回归、真实浏览器、Worker 恢复和隔离恢复，修复验收暴露的问题并清理临时资源。 |

没有新增需要批准的架构变化，因此未创建 ADR。已接受 ADR、架构基线和正式任务书之间未发现冲突。

## 3. 最终验收环境

| 项目 | 最终值 |
|---|---|
| Git | `main`；验证提交 `1e1eb46`；干净克隆无 tracked 修改 |
| 工具链 | Node.js `24.18.0`、pnpm `11.17.0`、Python `3.13.14`、uv `0.12.16` |
| 容器工具 | Docker Engine/Client `29.7.2`、Docker Compose `5.4.0` |
| 浏览器 | 本机 Google Chrome `153.0.8010.50`，Playwright 使用 `chrome` channel |
| 源项目 | `gridcrew-m1-round7`；PostgreSQL 主机端口 `15433`；开始前数据卷为空 |
| 恢复项目 | `gridcrew-m1-round7-restore`；由验收器自动创建空目标并在复验后自动带卷清理 |
| 依赖同步 | `pnpm install --frozen-lockfile` 与 `uv sync --frozen` 通过；分别安装锁定的 382 个 Node 包和 83 个 Python 包/工作区成员 |
| Temporal 测试服务 | 使用官方锁定测试服务二进制；SHA-256 `99f1ee386afbed152206852113bf83735825c7edb7aa805c2c74b4219414f927` |

由于 Playwright 浏览器 CDN 在本机持续停在 0%，本地最终验收使用已安装的 Chrome channel；CI 仍按锁定流程安装 Playwright Chromium。镜像拉取使用摘要一致的镜像传输入口，没有改变 Compose 中的官方镜像 Tag/Digest 权威。

## 4. 最终验收入口与不可跳过规则

新增正式入口：

```text
python scripts/gridcrew.py verify-m1
```

该入口按顺序执行：运行服务与配置前置检查、迁移、完整 `check`、受控本地身份/租户引导、全部 integration 测试、鉴权 M0 Smoke、Tool Worker 停止/恢复、源环境真实浏览器、隔离备份恢复、恢复后完整栈与浏览器复验、收据脱敏和资源清理。

`pytest_no_skip.py` 将任何 skip 转为失败；验收器同时核对测试收集数、Playwright 预期/跳过/意外数、专属 Compose 项目名、非占位配置、Git 分支/提交和恢复目标归属。缺失服务、依赖、浏览器、环境变量或出现 skip 均非零退出。CI 的 M1 integration job 复用同一入口，并在 `always` 清理专属项目；本次远程 CI 未运行。

## 5. M1-01—12 验收矩阵

| 编号 | 结果 | 最终证据 |
|---|---|---|
| M1-01 权威与架构 | 通过 | 严格源基线 `PASSED`；架构导入/Compose/CI/工作区边界通过；依赖与镜像锁定；无第二执行内核。 |
| M1-02 领域与迁移 | 通过 | `0009_artifact_security_scope` 为 head；空库启动、迁移往返、复合约束、组织防环、乐观锁、追加写和应用角色权限由单元/真实集成覆盖。 |
| M1-03 人类与服务身份 | 通过 | 真实 Keycloak code+PKCE 与 client credentials；主体映射、成员状态、服务身份和浏览器重新登录通过。 |
| M1-04 认证反例 | 通过 | 错误算法/签名/issuer/audience/用途/时钟、state/nonce/PKCE、unknown kid、IdP 故障、退出和生产测试开关均由认证套件覆盖并 fail closed。 |
| M1-05 租户与授权 | 通过 | 双租户四角色、列表/详情/范围/关联/幂等、跨租户文件和提权反例通过；客户端不能提交权威 tenant/issuer/role/release 字段。 |
| M1-06 审计与事务 | 通过 | 合法变更的事实/Audit/Outbox 同事务；失败回滚、拒绝 SecurityAudit、范围查询、敏感字段不落审计/事件通过。 |
| M1-07 投递与投影 | 通过 | 真实 PostgreSQL 重复、乱序、竞争认领、确认前崩溃、租约恢复、毒事件隔离和受控重放通过。 |
| M1-08 文件与 Evidence | 通过 | 真实 S3 上传/下载、SHA-256、不可变版本、Evidence 独立授权、伪装/超限/路径/摘要反例和 DB/S3 部分失败恢复通过。 |
| M1-09 Web 与 API | 通过 | OpenAPI→TypeScript 可重复；源环境 Playwright 3/3、恢复环境 1/1，均 0 skip/0 unexpected。 |
| M1-10 可观测与配置 | 通过 | Collector/Jaeger/数据库/容器日志/前端构建敏感值比对通过；授权、Artifact、Outbox 指标与 Trace 可查询。 |
| M1-11 备份与恢复 | 通过 | 空隔离目标恢复 33/100 张表和 1 个对象；逐表/逐对象摘要、恢复登录、越权拒绝、历史下载和非空目标拒绝通过。 |
| M1-12 回归与交付 | 通过 | 全新克隆锁定安装；全门禁、M0 Smoke、Worker 恢复、26 项 integration、4 项浏览器测试和清理检查均通过，0 skip。 |

## 6. 最终测试与门禁结果

| 验收项 | 最终结果 |
|---|---|
| TypeScript/前端 | Contracts `2`、UI `1`、Web `5`，共 `8 passed`；Lint、类型检查和生产构建通过 |
| Python 非集成 | `144 passed`、`27 deselected`；`0 failed`、`0 skipped` |
| M1/M0 真实集成 | `26 passed`，耗时 `37.48s`；`0 failed`、`0 skipped` |
| 隔离备份恢复集成 | `1 passed`，耗时 `2.30s`；`0 skipped` |
| Playwright 源环境 | `3 expected`、`0 skipped`、`0 unexpected` |
| Playwright 恢复环境 | `1 expected`、`0 skipped`、`0 unexpected` |
| Ruff | 干净克隆 217 个文件、收口文档加入后原仓库 218 个文件格式检查通过；Lint 0 问题 |
| mypy | 145 个源文件，0 问题 |
| Secret 扫描 | 干净克隆 312 个源文件；收口文档加入后原仓库 313 个源文件，均通过 |
| 许可证 | 干净克隆 380 个 Node、69 个 Python 第三方包；收口后原仓库 382 个 Node、69 个 Python 第三方包，均通过 |
| 契约 | OpenAPI 与 TypeScript 生成可重复、无漂移 |
| 严格基线 | 源清单、任务权威、语义、链接、命名、安全文件和追踪关系全部通过 |
| 最终验收器 | `M1 verification passed with 0 skipped tests.`；总耗时 `142.306s` |

非集成命令有意排除 integration/e2e 标记；所有被排除路径随后由验收器在同一真实环境显式执行，因此没有把 deselected 当作已验证或把 skip 当作通过。

收口文档写入后，原仓库再次完整执行 `python scripts/gridcrew.py check`：8 项前端/TypeScript、144 项非集成 Python、契约、构建、Ruff、mypy、Secret、许可证和严格基线全部通过。首次在受限沙箱运行时只有 Temporal 官方测试服务因子进程权限返回 `Operation not permitted`；在允许启动该本机测试服务的权限下原命令通过，没有修改代码或降低门禁。

## 7. 真实运行与恢复回执

### 7.1 Temporal Smoke 与 Worker 恢复

| 项目 | 最终结果 |
|---|---|
| Smoke Workflow ID | `gridcrew-smoke-6a0bc590-bd5c-4e4d-bdc2-9b03eac8c2f2` |
| Smoke Run ID | `01a0c45c-c86d-743d-96ec-cfe2c342f002` |
| Tool Activity attempt | `2`，首轮受控失败后由 Temporal 重试成功 |
| PostgreSQL / S3 | `ok` / `ok`；对象 checksum 验证成功 |
| Trace ID | `f7a6b6d6ecb2f82cd25108b3f33fdfcd` |
| Worker 恢复 Workflow ID | `gridcrew-smoke-3e3f68da-a935-4800-ac21-811844fcac8a` |
| Worker 恢复 Run ID | `01a0c45c-d9d8-74f6-b157-e3312802b132` |
| 恢复结论 | Tool Worker 停止期间 Workflow 保持等待；恢复 Worker 后原执行继续完成 |

### 7.2 备份恢复收据

| 字段 | 值 |
|---|---|
| Receipt schema | `1` |
| Backup ID | `af3cbe7e-f9e4-4059-90ad-2ba918519ad3` |
| GridCrew schema | `0009_artifact_security_scope` |
| GridCrew / Keycloak 表 | `33` / `100` |
| S3 对象 | `1`；全部 checksum 验证成功 |
| 备份 / 恢复耗时 | `0.821s` / `1.196s` |
| 总验收耗时 | `142.306s` |
| 跳过测试 | `0` |
| 敏感归档保留 | `false` |
| 脱敏收据 SHA-256 | `36a1c3a7c453484d0cac18536f7e3625cc292366e29ebac6b9e4e58fdc6abd81` |

收据只保留可复核的非敏感计数、ID、耗时和结果；数据库 dump、对象备份、密钥和令牌均未保留。上述耗时是本机测试数据的工程回执，不构成生产 RPO/RTO 承诺。

## 8. 最终验收暴露并修复的问题

最终证据仅采纳所有修复合入后的全新空卷运行；修复前失败没有被重试或跳过包装为成功。

| 提交 | 真实问题 | 修复与回归 |
|---|---|---|
| `f5294d1` | 验收脚本依赖调用目录，干净克隆直接执行时导入失败 | 将脚本导入和路径解析改为仓库内可移植方式并补单测 |
| `84f4185` | 空 Jaeger 的 `/api/services` 返回 404，误判为服务未就绪 | readiness 改查稳定根健康入口；真实 Trace 集成仍保持强制 |
| `d802298` | 运行环境变量污染静态配置反例 | 静态门禁在隔离环境执行，运行验收配置只注入需要真实服务的阶段 |
| `d28a478` | 受控身份引导缺少测试 IdP 显式授权 | 仅在明确 test provider/start-dev 边界内允许引导，生产模式拒绝 |
| `8f6d383` | clean clone 通过 console script 启动 pytest 时无法导入本仓插件 | 使用当前解释器 `python -m pytest`，保留 no-skip 插件强制加载 |
| `4ae7a2a` | Smoke/Worker 恢复缺少租户头；主机代理拦截 loopback S3 | 服务令牌同时绑定服务端租户上下文，并为本机服务合并 loopback `NO_PROXY` |
| `1e1eb46` | SeaweedFS 默认 `-volume.max=8`，多隔离 collection 后无法再分配卷，Smoke 返回 502 | 显式设置有界本地容量 `-volume.max=100`，新增架构测试；最终容器进程参数实测生效 |

这些修复均在 M1 运维/验收范围内，没有改变已接受架构，也没有降低任何安全、许可证或测试门禁。

## 9. 安全、架构与清理结论

- 浏览器使用服务端 HttpOnly Session、PKCE/state/nonce 和 CSRF；长期 Token 不进入 localStorage、sessionStorage 或 URL。
- 人类与服务身份独立；API 固定 issuer/audience/algorithm/JWKS 边界，未知或禁用身份 fail closed。
- tenant/organization/workspace 范围由服务端 ActorContext、授权器、scoped Repository 和数据库复合约束共同执行。
- Artifact 与 Evidence 分离；下载和关联逐次鉴权；对象 key、凭据和正文不暴露给 API 响应或可观测数据。
- 所有模型/外部工具未来仍必须经过 Model Gateway/Tool Gateway；M1 未引入模型厂商、Dify、FastGPT、LangGraph 或客户系统耦合。
- 最终 cleanup 后不存在 `gridcrew-m1-round7*` 容器、网络或卷，临时克隆 `/private/tmp/gridcrew-m1-round7.4aiHaR` 已删除。
- 验收前存在的容器只剩原 `gridcrew-m1-round3a-postgres-1`，ID 仍为 `22274f5441c1` 且健康；验收前的两个匿名卷、GridCrew 旧卷和 NexWeave 卷清单均未改变。

## 10. M1 提交链

| 提交 | 内容 |
|---|---|
| `100a60f` | 冻结第 0 轮实施基线 |
| `57b1060` | 建立领域与持久化基础 |
| `5337487` | 建立真实身份边界 |
| `9943d98`—`343a171` | 完成授权核心、平台/身份/岗位切片、范围审计和授权矩阵收口 |
| `a731e17` | 建立可靠技术事件投递 |
| `9836b9a` | 完成 Artifact 与 Evidence 轮次 |
| `dc90f1b` | 完成最小界面与运维轮次 |
| `915d93b` | 新增不可跳过的 M1 验收器与 CI 接入 |
| `f5294d1`—`1e1eb46` | 修复干净克隆验收暴露的可移植性、隔离、身份、租户上下文和 SeaweedFS 容量问题 |

## 11. 遗留边界与非阻断警告

- 远程 GitHub Actions 本次未运行；只报告本地干净克隆验收结果。远程 CI 应在独立验收或 PR 环境中单独取证。
- Vite 对约 `888.07 kB` 的主 JavaScript chunk 给出大于 500 kB 的拆包建议；构建通过，不阻断 M1，后续可按路由拆分。
- Starlette TestClient 产生 1 条上游 `anyio.abc.BlockingPortal` 别名弃用警告；不影响当前结果，应在后续批准的依赖补丁更新中处理。
- M1 不包含正式 Task/Approval/定时/补偿、EmployeeRelease 发布、Agent Runtime、Model/Tool Gateway 业务实现、客户 Connector、生产 SSO 或客户数据；不得用当前平台底座冒充这些后续能力。
- 首批真实 Skill、Connector、客户身份系统和业务场景仍是后续独立决策，不影响 M1 平台底座独立验收。

## 12. 唯一下一步

对 M1 执行独立验收。独立验收通过并取得新的正式授权前，不编写或执行 M2。
