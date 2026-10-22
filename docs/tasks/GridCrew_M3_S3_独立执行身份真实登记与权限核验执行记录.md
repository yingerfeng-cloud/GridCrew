# M3 S3 独立执行身份真实登记与权限核验执行记录

日期：2026-10-22。输入 `b2b714f579f4aa00c8d5e9147fcee8b6b6731a9b`，分支 `codex/m3-limited-parallel-20261004`。用户对[五项登记方案](GridCrew_M3_S3_独立执行身份登记与原请求恢复准备执行记录.md)明确回复“允许本次五项登记（推荐）”。本次许可包括一个本地 IdP 客户端及服务身份、四动作策略、角色、原组织授权；不重复原七项资产，不包含资金登记、模型／校准、应用 Worker 或前端启动。

## 原请求与首次结果

沿原请求 `8affedfe-c4c9-4c81-b505-3d3ef629ac87` 执行。实际发送计划 `.tools/m3-calibration-package-20261022/executor-continuation/plan.json`，SHA `023bf595ed3292d6dd6655f5a63a9195ef03632e85f14e0cdc22f53e5629c55a`，来源 `44369a82df7d6b0dcf46969eca9db01c125fb3a5329c32d374ac86073d3fec8d`。原准备计划、原请求键前缀和五项业务范围保持。

首次 apply 退出 1，在 IdP 客户端回读处记录 `client_profile_or_ownership_changed`。只读核对确认：实际客户端 `148e315b-aa82-42a7-8939-1c12df79e750` 已创建，归属正确，只有一次创建标记；没有发送四项 GridCrew IAM 请求，也没有读取执行 secret。差异仅为 Keycloak 自动保存的 audience mapper `userinfo.token.claim="false"`。该关闭项没有扩大配置，原比较却要求 config 字节完全相等。

原 `execution-9067fd62bdf44253b39b318377f1ad8b.json`、首次日志、客户端意图与发送前标记保持，不改成成功或重新创建客户端。管理会话已注销。

## 修正与恢复边界

- `scripts/m3_executor_provisioning.py` 只兼容这个确切的额外关闭项；不同 audience、`true`、布尔值、未知 config、配置或归属变化仍拒绝。
- `scripts/m3_executor_provisioning_support.py` 增加显式 `--recover --recovery-intent-plan` 的当前来源接续：逐层核对原应用／意图摘要、原基础环境和范围，要求原发送标记；保留原计划和所有已提交正文、归属摘要、实际 ID、凭据路径与 API 键。
- 发送前重新核对当前来源与原请求。普通 apply 不接纳历史计划，恢复不重建客户端、不轮换 secret、不重置对象或补出假的成功回执。
- `tests/test_m3_executor_provisioning.py` 增加默认项、配置反例、跨源码原请求恢复、缺原发送和范围变化检查；新运行包的准备与回归见[校准运行包记录](GridCrew_M3_S3_校准运行包与真实前置核对准备执行记录.md)。

具体命令与秘密保护见[手册](../runbooks/M3_EXECUTOR_PROVISIONING.md)。本次无依赖、锁、迁移、业务 API、原共享权限或架构变化。

## 执行与验证状态

**五项登记已完成，实际服务与独立 SQL 核对通过，模型运行仍关闭。** 当前源码 `b727a2d1945ea9696b33fbad7da2ad1c8e208ceea18d59324e9054ad26dbae35`，同范围恢复意图 SHA `6b824e52e92fb4ddd90224e3ed712b4b8d71debf08a21143459522c10cf5f4e1`。显式 recover 退出 0，原执行回执 `execution-321b174b29a34610a75528269932b4f3.json`。

| 实际对象 | 返回 ID／版本 |
| --- | --- |
| 原 IdP 客户端 | `148e315b-aa82-42a7-8939-1c12df79e750`，创建标记仍只有一次 |
| ServiceIdentity | `983f9846-b8ae-4a35-8346-5efaf82addff`，v1 |
| 独立 Principal | `1802d107-fe07-4a26-bca1-1e81628e2410`，区别于原人类与采集服务 |
| PermissionPolicy | `4f10e4ac-1337-47f8-878a-c793680f07bd`，v1，仅四项动作 |
| AccessRole | `886e40b7-e647-4273-9292-53c9d942d60f`，v1，仅绑定该策略 |
| 原组织 RoleAssignment | `53d4f535-91b1-4ec9-81ff-c066b4e6c880`，v1 |

四项 API 各发送一次，逐项当前 GET／版本核对通过。实际 client-credentials 的授权范围为原组织及原空间、确切四动作与策略 v1；原关联 M2 Release GET 为 200，租户级资金 GET 为 403。人类注销后 me 为 401，管理会话已退出；secret 只存原登记目录 0600 受控文件，没有打印或内容摘要。

独立 `READ ONLY`／`REPEATABLE READ` 核对四份成功 Audit 和四份 Outbox：主体绑定键、原正文摘要、实际对象／版本、原响应、correlation／trace 一致。原 SQL 的 active 服务、ExternalIdentity、凭据引用及生产运行包执行／采集身份解析通过。原计划、首次失败、客户端意图和第一次标记均与恢复前字节相同。原持久库的预算、账户、预留、结算、Task 绑定、模型调用、校准各表与 Task 均为 0。

**253 项相关软件通过，0 failed／skip／unexpected**：身份登记 54（新增 10）、原只读准备 32、应用准备 38、运行包 31、资金 36、校准协议 41、Schema 5、准入 6、发送 9、回执 1。两组 JSON／JUnit 与逐文件计数核对，前后源码一致；mypy 1322 源及七文件 Ruff／格式通过。前一组 252 通过／1 失败是旧测试仍拦截 `provisioning.load`，实际预检已移至 support；改为真正改变来源并验证发送前拒绝，保留原失败报告后完整重跑。没有放松产品校验。

准备阶段另有原来源 `44369a82…` 的 129 项软件及 6 项临时本机 Temporal 软件／Replay；其来源和边界见[准备记录](GridCrew_M3_S3_校准运行包与真实前置核对准备执行记录.md)，不冒充本次真实模型或完整 Runner 运行。S0 冻结、资料／Word／原型／归档／秘密检查与 13 原件／两锁的最终结果见[机器证据](evidence/m3_s3_executor_registration_20261022.json)。

## 登记后的校准包核对

当前准备包 `.tools/m3-calibration-package-20261022/recovery-final/calibration/plan.json`，SHA `10498926cb62cec3539d5ebaaba9db6cbf62e9aebf9b8e893a36a78fc801606b`；仍沿准备请求 `3f3548c3-17e2-43e8-8af7-96b85d29b3d1`。当前资金准备计划 SHA `69638f01473ccda0679bb9e7eb19b571b4bfcd14f3887ad913b1e566630a0a49`，没有执行登记。

默认离线审阅和真实 `--inspect` 均退出 0；后者已识别实际执行身份，IdP／四动作／组织空间／Release／私有桶边界通过。缺项已缩为 `original_funding_enrollment` 和 `canonical_original_funding_source`；原资金 GET 404，预算表为空，单一来源标记不存在。没有读取提供方 Key、生成严格运行 Plan、注册 Task、占款或启动 Worker。退出 0 仍表示读取完成，未签运行就绪。

## 遗留与下一步

五项许可已落实，不再作为待确认卡点。下一步是原唯一预算登记与首次具体校准运行范围；本次五项许可没有开放它们。500／100／30／1 元、校准最多 2 Task／8 请求／2 元以及 S8 另行授权保持；资金、模型／校准、应用 Worker 和前端继续关闭。
