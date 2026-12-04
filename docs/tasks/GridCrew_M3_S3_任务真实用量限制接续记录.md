# M3 S3 任务真实用量限制接续

日期：2026-10-24。起点 `7b7b756055b8ff86096cd9f01f2311d96bd9aeb5`，分支 `codex/m3-limited-parallel-20261004`。承接[估算资金准备](GridCrew_M3_S3_最小验收估算资金准备接续记录.md)，属于默认关闭、未注册的软件准备；[ADR-014](../architecture/adr/ADR-014-m3-usage-based-acceptance.md)仍 Proposed，原一次确认保持。

## 修改与行为

新增 `SqlModelTaskUsageLimits` 与私有端口，在原 `SqlModelCallJournal` 的发送／回执事务及 `SqlModelInvocationStore` 的候选决定读取中接入可选证明。正式工厂没有注册它；证明自身默认关闭。它只读取原事实，不建立第二套 Task 内核、Token 账本或费用池。

按真实 Task／租户／组织／空间／身份／Release／固定策略查询全部尝试，最多读取 7 项以发现超过原最多 6 次的记录。逐次核验稳定请求、原发送及原始响应字节，验证持久回执摘要、归属和一致性；重复等价回执只计一次，差异或缺失不补零。实际输入／输出分别遵守原请求和固定策略上限，Task 累计遵守 `max_case_tokens`（最多 60000）；cached／reasoning 是总量的子集，不重复相加。

接纳候选前超限返回带原回执的失败，用量不明返回未知；下一次发送前同样检查，用量耗尽或未决则拒绝。明确的原始供应商拒收可继续原备选流程，不伪造其 Token 用量或零账单。费用和未知占款保持原状态。

同一 Task 行锁串行化选中此证明的发送与回执登记；跨调用读取原始观察时不取其他调用的更新锁，避免与当前调用锁交叉。用量 I/O 后重新检查当前发送权限、策略和目标，保留原 lease／fence／deadline 及最后授权检查。关闭发送准入后仍允许在原回执授权下登记迟到事实。**真实 PostgreSQL 并发／锁与迟到回执场景尚未复验**，软件查询检查不替代数据库证据。

修改文件为 persistence 的 `model_calls.py`、`model_invocation.py`、`model_observations.py`，新增 `model_task_usage.py`、`model_task_usage_ports.py`；测试为新增 `test_model_task_usage.py`、`test_model_task_usage_integration.py` 和扩展 `test_model_transport_observations.py`。逐文件摘要见[机器索引](evidence/m3_s3_actual_task_usage_20261024.json)。无公开 API、依赖、表或迁移变化。

## 验证

最终来源 `59abc177308eba321e0ae67b5421b1ba19558fcee482b5c122659e0a51409e30` 的 **921 项唯一用例通过**，包括新用量专项 29 项及原始读取／关闭后回执 4 项；0 failed／0 skipped／0 unexpected。覆盖 Gateway、原消息／准备／发送、原始观察、主备／修复、权限、认知候选、遥测、历史／评测及架构。SQL、原生核验和 HTTP 为明确软件替身；不是供应商回执或真实数据库并发验证。

全库 mypy 1497 源文件、Ruff、1925 文件格式、OpenAPI／TypeScript 契约重现、原 20 份 S0 冻结来源、严格资料／原型／归档基线和密钥检查通过；实际进程退出、JSON 与 JUnit 一致。早期测试的时间戳顺序、模型名称／目标键断言和测试注解问题均已修正；补充关闭后迟到回执边界后，最终 921 项重新通过。中间结果和前轮 857 项不累加，原失败日志保留。

## 遗留与下一步

Task 实际用量证明已接通可选原发送／回执链，正式 Worker 激活、参考价测试核算与原账本相应结算、独立评测新口径尚未接通。下一步继续这些最小验收集成，保持账单 actual 与测试核算分列，不扩建精确 tokenizer 或逐调用账单项目。

本轮真实模型、原库／Docker、应用 Worker、前端启动均为零。原 500／100／30／1 元、旧占款和真实配置保持；真实员工闭环、三轮／720 case-run、浏览器／恢复及 S6—S7 仍待完成。M3 保持 S5 实施中，尚未验收；激活仍使用[最小方案](GridCrew_M3_真实验收最小执行方案.md)的原待确认事项，S8 单独授权。
