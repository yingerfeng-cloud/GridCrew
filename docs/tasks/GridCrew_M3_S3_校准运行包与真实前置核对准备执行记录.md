# M3 S3 校准运行包与真实前置核对准备执行记录

同日最新结果：[五项实际登记与权限核验](GridCrew_M3_S3_独立执行身份真实登记与权限核验执行记录.md)已获用户明确许可并完成；修正 IdP 关闭默认项兼容与原请求来源恢复后，当前 253 项软件、真实服务及四份 Audit／Outbox 通过。新校准包实际预检已识别执行身份，仅缺原资金登记／来源；模型、资金、Worker 和前端保持关闭。下文“待确认／未执行五项”均保留获准前的准备时点，不再作为当前许可卡点。

准备时点日期：2026-10-22。输入 `b2b714f579f4aa00c8d5e9147fcee8b6b6731a9b`，分支 `codex/m3-limited-parallel-20261004`。接续已获准的默认关闭校准实现，补齐离线准备、原来源预检与显式单进程装配入口；准备阶段没有读取两家推理 Key 或启动运行。

## 修改文件与范围

| 文件 | 用途 |
| --- | --- |
| `scripts/m3_calibration_package.py` | 当前代码与历史五项来源分开、实际回执／凭据引用核对、默认离线清单、明确文件与服务设置、真实内存 inventory／严格 Plan 构造 |
| `scripts/m3_calibration_bindings.py` | 复用原 IdP／服务读取、实际 SQL active 服务／ExternalIdentity／凭据引用核对，构造真实 TrustedSystem 身份；原私有桶认证／匿名边界只读核对 |
| `scripts/run_m3_calibration.py` | 默认审阅、显式只读检查及关闭的运行入口；复用原校准组件、当前 IAM、单 Worker 原生 poller、固定原 Task／预算／History、进程锁和不重发的原件恢复 |
| `tests/test_m3_calibration_package.py` | 31 项新软件检查：默认无 I/O、来源／范围／身份拒绝、环境不能替换明确配置、快照不可重用、缺项先拒绝、原生驱动／未知取消、私有桶及生产工厂装配 |
| [运行包手册](../runbooks/M3_CALIBRATION_PACKAGE.md)、原手册、状态／实施计划／索引、[机器证据](evidence/m3_s3_calibration_package_preparation_20261022.json) | 准备与真实只读事实、软件／原生软件边界、历史来源接续及实际未执行范围 |

不改 Model Gateway、校准契约／Workflow／SQL／预算、普通 Worker 或 API，不新增依赖、迁移或架构决策。局部文件只保存配置／发送前意图／观察原件，生命周期与占款仍由现有 Temporal／PostgreSQL 原组件控制。

## 验证及真实失败

源码 `44369a82df7d6b0dcf46969eca9db01c125fb3a5329c32d374ac86073d3fec8d`。**129 项软件全部通过，0 failed／skip／unexpected**：本轮 31、原资金接续 36、校准协议 41、Schema 5、准入 6、发送 9、原回执 1。JSON／JUnit／逐文件计数已核对，前后源码一致。mypy **1322** 源与四文件 Ruff／格式通过。

另执行同源码的 `tests/test_m3_calibration_native.py`，实际展开 **6 项临时本机 Temporal 软件／Replay**，全部通过、零 skip／unexpected，前后来源相同。测试用独立自有临时服务和合成 Activity，不连接原持久库、模型、真实 Key 或应用 Worker。它验证原生校准停止／次数／单尝试／取消／Replay；不冒充新 CLI 的完整实际运行或模型回执。

首轮软件为 98 通过／31 个准备错误：测试夹具的别名导入被当作未使用项移除，夹具未注册，新入口用例尚未运行。改为显式声明本地 fixture 后完整重跑 129 项；首轮 JSON／JUnit 原件保留。类型检查先发现 Decimal／int 严格比较和测试从非显式导出模块读取 Client，分别按实际类型比较、从定义处引用修正，没有增加忽略。原生检查执行前估算为四项，实际参数展开为六项，以真实报告为准。

本轮没有重跑旧 147 项数据库和 6113 项完整软件，不把历史来源改成当前全量通过。S0 冻结、严格资料／Word／原型／归档、秘密扫描和 13 份历史原件／两锁检查以机器回执为准。

## 当前准备包及实际只读

校准准备清单 `.tools/m3-calibration-package-20261022/resources/plan.json`，SHA `85868f51671413cb72562330611953e1e26212d8abded254c3ceeac4e3c2eb82`。请求 UUID `3f3548c3-17e2-43e8-8af7-96b85d29b3d1` 只表示准备意图：**严格 CalibrationPlan、库存 binding、Task 和模型发送均未产生**，没有假实际身份。当前应用、意图、资金及五项来源计划摘要见机器证据。

默认 CLI 审阅退出 0，无服务 I/O。实际 `--inspect` 退出 0，状态 `observed_prerequisites_incomplete`：

- 原七项资源／初始事实与迁移头保持，原 API 未重启；实际契约、原 OIDC／PKCE、采集服务 v1 及 M2 关联 Release 读取通过，认证会话退出。
- 原资金 GET 404，原持久库 Pool／Account／Reservation／TaskBinding／登记 Audit／Outbox 均为 0；未创建资金来源标记、占款或登记。
- 原私有桶认证 HEAD 可用，匿名列表为 403；没有创建或写入桶对象。
- 实际独立执行回执尚不存在。明确缺项为 `original_funding_enrollment`、`canonical_original_funding_source`、`actual_independent_executor_reference`，未据缺项填入 UUID 或授权。
- 没有读取 `.env.m3` 或 Key，没有严格 RunPlan、启动标记、诊断 Worker、模型请求或前端；退出 0 不表示运行就绪。

实际运行前还会重新核对 IdP 客户端归属／sub、真实服务权限、SQL 服务版本／外部映射、当前人类／执行／采集权限及原预算，之后才读取明确配置、生成新的真实凭据快照和带 15 分钟期限的严格 Plan。普通模型开关不打开，原 2 Task／8 请求／2 元、512 字节／64 输出 Token 和正式 500／100／30／1 元保持。入口没有资金 POST 或隐式登记，原资金须先明确落实。

## 原五项来源接续

只读确认原 clientId 仍不存在、管理会话退出，原初始目录仍只有计划；五项登记／认证脚本与 `0ba325b` 字节一致。保留全部旧私有计划／SHA，当前来源计划为 `.tools/m3-calibration-package-20261022/executor-continuation/plan.json`，SHA `023bf595ed3292d6dd6655f5a63a9195ef03632e85f14e0cdc22f53e5629c55a`。

原请求 `8affedfe-c4c9-4c81-b505-3d3ef629ac87`、API 键前缀、五项数量、客户端／四项动作／条件／组织／空间及关闭项完全保持。只接续源码／意图和未创建凭据的派生路径，原请求没有发送或改写已提交正文。确认仍是同一待回复事项，不产生新的五项许可问题。

## 遗留与下一步

原五项获准后执行并核验真实身份；继续明确原预算登记与确定的校准运行范围，再按获准包运行。当前严格解码会因 `framing_unverified` 停止整份清单，不为了收齐两家或八次观察自动继续，也不以校准回执签完整计量／价格／费用或员工资格。

进程重启时不重建原 inventory／新 checksum 续发，已有严格 Plan 或启动标记使 run 在密钥读取前拒绝；只读检查原数据库事实，并明确不据此声称原生终态。真实计量／账单、主备、720 case-run、业务浏览器及 S6—S7 未完成，S8 另行授权。
