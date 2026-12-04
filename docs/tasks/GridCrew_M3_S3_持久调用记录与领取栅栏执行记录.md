# M3 S3 持久调用记录与领取栅栏执行记录

日期：2026-10-13；输入提交：`8b3c389`。本轮交付调用记录与领取栅栏基础代码，保持用户暂缓 Docker。源指纹/日志见[证据](evidence/m3_s3_model_call_journal_20261013.json)。不签 S3 或完整 M3 通过。

## 实现

`ModelCallInputs` 表达预算分配前的语义输入，没有虚构 reservation 引用；分配后使用既有 `ModelCallRequest`。服务端稳定 key 包含租户、owner、固定 Release、输入修订、logical step 和操作。语义 SHA 包含策略、输入引用、输出契约、Token 上限与原截止时间；run_generation、correlation 与物理 reservation 不重置逻辑调用。等价时区归一为 UTC，同 key 更改请求正文产生冲突。

新增 `model_calls/model_call_attempts/model_call_receipts` 事实表及 `SqlModelCallJournal`。注册需要真实 Activity operation 和已预留未发送预算，目标 Task、操作摘要与预算必须一致，策略版本有具体同租户 FK。请求正文只存有界引用/契约，不存 Prompt 全文或凭据。

领取使用同一预算 operation 事务锁、call 行锁和 Task 行锁；任务内跨 logical calls/修复/主备累计受固定策略上限约束且最多六次。lease 为 1—60 秒且不延长原 deadline；未发送的过期领取可以产生新 attempt/fence，原领取者无法发送。发送或 unknown 不因过期重领，不自动切备。已接收结果默认不再领取；仅显式指定可信、已知费用的 transient failure 回执并重新准入才允许重试。不是后台调度器或 Task 状态机。

发送前再次经过必需 authority，核对实际目标在固定策略允许集合中，原子保存 call/attempt 的发送事实和预算发送事实。没有实际 HTTP I/O。回执追加保留原件摘要与 typed body；相同 attempt/回执返回原记录，旧或矛盾回执保留但不替换当前领取。unknown 保留预算；已知结果的费用聚合、实际结算、取消/迟到决策应用与对账仍由后续网关完成。

注册、领取、发送及回执写入使用单调 fact revision 与同事务审计/Outbox；collector 可使用单独授权身份，仍受原租户/组织/空间约束。BudgetGrant 从真实固定策略带出模型调用上限与允许目标；没有客户端 approval boolean 或默认放行。

**ModelCallAuthority 尚未实现或接入运行环境。** 包括完整输入/输出来源授权、当前代际、价格/外发、回执出处、阶段错误分类和实际计数的服务端校验均须落实；没有因此获得模型发送资格。预算金额必须覆盖被授权的逻辑调用及其全部尝试，费用聚合和源服务对账仍待实现。其他 technical owner 接入、正式 Temporal 认知 Activity 也仍待完成；本 journal 当前绑定具体 Task operation。

0024 固化三张表、同租户操作/预算/策略外键、不可变请求、单调 fence/revision、不可变领取身份、不可删除回执及预算/尝试完整图校验。历史存在时拒绝降级。只新增迁移，不修改已发布迁移；原生 head 接续为 0024。

## 验证和限制

- 身份/领取 predicate 软件专项 **12 passed**，0.30s（最终版本）；覆盖物理分配与 tracing/代际不换键、正文更改、输入修订换键、deadline/时区、租约过期、旧 fence/token/tenant/call/attempt，以及 sending/unknown/received 不再授权发送。这不是数据库并发或真实模型回执证明。
- 最终后端软件回归 **1171 passed / 251 deselected / 0 skip**，20.26s（领取属性修正后的最终版本），退出 0；保留原 Starlette 弃用警告。原生集成/e2e 未运行。
- mypy **438** 源、Ruff、**569** 格式文件通过；完整离线迁移 SQL 至 0024 生成退出 0。离线 SQL 不是 PostgreSQL 执行证明。
- 新增一项原生 catalog 用例，检查具体同租户 FK、attempt 复合主键和六个启用 guard。**尚未运行**；即使未来通过，也不能代替完整 DML、并发、异常回执及恢复测试。
- 初期可空 attempt cap 的类型收窄和原生用例 SQL 字符串行长问题已修正。审查期间修正回执收集允许独立 collector、审计 revision 在可能 autoflush 之前递增、重试重新使用当前策略限制、发送目标核对及存储预算/deadline 匹配。没有跳过失败或降低门槛。
- 秘密扫描初次命中 ORM `token` 的 mapped_column 赋值（无密钥）；编排错误使该失败后仍提交了代码 `1beecb6`。后续改用 claim_handle 属性并显式保留数据库 token 列，不改扫描规则或已提交迁移，重新检查后追加修复提交。严格基线、S0 原 20 源、秘密扫描、契约可重现及 staged diff 以最终证据为准；前端无变更，不重复前端回归。

Docker、原生数据库/浏览器、真实模型/外部工具及远程 CI 没有运行；真实模型调用和费用仍为 0。没有运行端资金账户或真实 EvaluationRun、publication、activation。S3—S7 未完成，S8 保持另行授权。

## 下一步

补齐账户分配、完整请求/目标准入、供应商回执与费用聚合；结合真实 Task/technical run 的原生测试验证领取、旧 owner、未知/迟到/矛盾回执、重复收费、取消与恢复，再接入统一 Gateway 传输和有界主备。恢复安全数据库验证后补完积累的 0022—0024 原生缺证，不以本轮软件回归签运行门禁。
