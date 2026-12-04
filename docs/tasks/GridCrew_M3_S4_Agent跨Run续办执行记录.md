# GridCrew M3 S4 Agent 跨 Run 续办执行记录

日期：2026-10-17；输入 `52476e2ae3abf57fc02c6b2c1e10b1b3635d7c38`；分支 `codex/m3-limited-parallel-20261004`。承接上一轮同 Run 补参等待与准备，目标保持活动。

## 修改与实际行为

新增引用型 Agent continuation、checkpoint/restore 契约和独立原生准入。原 Task 在补参新准备后安全续办；原登记 Activity 交叉核对真实父子 History 和 checkpoint 完成结果，原执行链存储核对实际准备/输入事实，再由原准备服务在子 Run 重检当前资格、权限、来源与资金绑定。deadline、逻辑步、能力和 Task 计数归属保持。登记期间取消先核对当前代际，再走原补偿。第二轮补参可使用子 Run 的实际恢复准备。

准备元数据兼容旧文档；初次 Task 的序列化不增加空字段，旧 M2 continuation 继续使用原契约。无新增表、迁移、依赖版本或公开 API。M2 基线、标签和工作树保持；对应关系见[基线资料](../baseline/M2_M3_BASELINE_HANDOFF.md)，本轮实现见[架构增量](../architecture/M3_Agent跨Run续办增量_20261017.md)。

## 验证及失败

定向准备、恢复、旧文档、契约、原生准入、旧 M2 build 及评测读取检查 **283 passed / 5.39s**；Mypy **807** 源文件通过。真实本地 CLI 原 Task 跨 Run 完成、子 Run 旧命令原回执、登记期间取消两例及各自父子严格 Replay **2 passed / 5 deselected / 15.57s**。

跨 Run 由 32 个真实原生 Update 达到既有阈值；这些 Update 重放同一幂等输入命令，实际输入修订只有一份。正常场景两次认知分别属于第 1/2 代际，deadline 保持，工具、交付和结果各执行一次。取消场景子 Run 登记原请求被取消后幂等续登，随后清理一次，没有新认知或工具执行。

六份父子 History 见[原生合成来源清单](../../tests/fixtures/m3_history/input_continuation_20261017/manifest.json)。使用已有脱敏器处理进程/主机身份、sticky 队列、异常栈元数据，所有语义 Payload 和原生 ID/时间/build 保持，并独立 Replay。真实开单、输入命令/接受、原生准入和登记代码运行在 SDK 探针中；SQL/IAM/blob、准备、模型/工具/交付仍为明示替身或有界端口。实际准备/执行链存储另以同一生产代码做替身定向核验，不将这些证据合并当成真实数据库或模型验收。

初次 SDK 两例未续办：测试 monkeypatch 未进入 Workflow sandbox。改为真实 32 Update 阈值，不修改生产阈值。旧时间跳跃服务随后两例被历史身份校验拒绝；诊断显示其省略可选 workflow_id。历史验证增加实际 Run ID 核对并兼容该可选字段，继续严格核对双向链接/参数/Task。随后仍缺 Worker build，正式校验继续拒绝；改用既有 SHA 锁定的 CLI 1.8.3 临时内存服务，未以配置值补造 build。

首次 CLI 两例已走过完成/取消断言，但空 checkpoint 反例触发底层 converter 的 AttributeError。补上严格单 Payload 数量校验后两例通过。执行链定向首轮 **27 passed / 1 failed** 是 SQL 替身缺少 flush；补齐该明确接口后 28 项通过，追加第二轮补参后 29 项通过。类型检查中的模型类映射/可空元数据和测试标注、投影 run_sequence 参数及格式问题已修复；失败保留，不计为通过。

首轮完整软件回归 **3,527 passed / 371 deselected / 0 skipped / 296.08s**。随后补验发现子 Run 未恢复已接受补参轮次，旧命令被 validator 拒绝（**1 failed / 6 deselected / 8.80s**）。从真实携带修订恢复该轮次，让原终结回执走既有幂等路径，当前输入不被覆盖；新 SDK 两例已通过。保留原四份 History，再追加含此旧命令回执的两份，六份均作为固定 Replay 来源；最终完整软件回归 **3,528 passed / 371 deselected / 0 skipped / 296.56s**，比输入提交增加 65 个软件案例。371 项是全量软件选择中排除的 integration/e2e；其中本轮两个 CLI 探针已另行通过，其余 369 项未运行。保留 Starlette/AnyIO 弃用警告 1 条。

全库 Prettier 首轮发现两份既有 SHA 固定 M3 History 未被排除。加入其精确路径与本轮原生 History 模式，文件字节不改，格式检查通过；manifest 摘要、解码隐私与严格 Replay 仍校验原字节。Mypy 807 源、Ruff/格式、全库 Prettier 和公开 OpenAPI/TypeScript 字节复现通过；五个 Python wheel 离线构建，20 个修改生产模块与安装包逐字节一致。依赖锁保持，S0 冻结 20 源及严格文档/Word/原型/归档检查通过；逐文件 SHA、最终文档/密钥检查和原始日志见[机器记录](evidence/m3_s4_agent_continuation_20261017.json)。

## 遗留与下一步

继续审批/接管与完整输入修订评测事实。真实模型/计量/账单、三轮评测、数据库/部署及浏览器验收仍待完成，S4 与 M3-15/M3-22 未整项通过。Docker/PostgreSQL 复验、前端和预览后台继续暂缓；本轮真实模型生成与供应商请求均为 0；累计真实生成仍为 0，未读取凭据。预算 500/100/30/1 元及 24 项最终标准保持，S8 另行授权。
