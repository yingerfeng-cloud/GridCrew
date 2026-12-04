# M3 S3 最小验收估算资金准备接续

日期：2026-10-24。起点 `b9061d197eb31dd9f7457cb39d22751c1eb1835d`，分支 `codex/m3-limited-parallel-20261004`。承接[发送准备与原件接续](GridCrew_M3_S3_最小验收发送准备与输入原件接续记录.md)，属于默认关闭、未注册的软件准备；[ADR-014](../architecture/adr/ADR-014-m3-usage-based-acceptance.md)仍 Proposed，原一次确认保持待回复。

## 修改与行为

新增 `SqlEstimatedModelCallPreparer`，默认关闭，复用现有 `SqlModelCallPreparer` 的同一资金准备事务。先验证当前 Temporal Activity／输入、原身份／策略、Prompt／资料外发及双目标报价，再通过原账本取得真实预留 ID，随后对完整消息和两个实际目标估算。没有构造假预留来获取可用模型请求。估算不符／超限、输入变化、期限到达或取消时，整次事务回滚，新增 operation 与占款一并撤回。

新增私有准备文档 `gridcrew.model.preparation.v2`，保存同一资金／报价 pin 和独立估算 profile／摘要，不使用旧 counter／count 字段。未发送的原准备不允许切换模式或重写 pin；已经发送／未知／收到回执的原请求在当前权限和原占款仍有效时直接恢复，不重新估算、重计、加载凭据或预留。v1 历史保持原状。

`SqlModelTargetProof` 新读取选项默认关闭，只有明确选择新版本才可验证 v2 准备，原真实资金、固定目标与原账户报价要求保持。正式工厂未引用新准备器，也未开启新选项；无公开 API、配置、依赖、表或迁移变化。

修改文件：`packages/py/contracts/src/gridcrew_contracts/model_preparation.py`、`packages/py/persistence/src/gridcrew_persistence/model_preparation.py`、同目录 `model_targets.py`，新增 `packages/py/persistence/tests/test_estimated_model_preparation.py`。逐文件摘要及完整结果见[机器索引](evidence/m3_s3_acceptance_input_funding_20261024.json)。

## 验证

最终软件来源 `c4f9ad088b51603c5411e1d0d834d0bc6bde50a2c3d527294eeb65b273dc18fd` 的 **857 项唯一用例通过**，含新增 37 项；0 failed／0 skipped／0 unexpected。范围包括 Gateway、旧／新资金准备、双目标、发送／原件、模型调用、授权／修复／主备、遥测、历史／评测读取及架构。事务／SQL／账户来源为明确替身，HTTP 为进程内 MockTransport，不能替代真实数据库原子性或供应商回执。

全库 mypy 1493 源文件、Ruff、1920 文件格式、OpenAPI／TypeScript 契约重现、原 20 份 S0 冻结来源、严格资料／原型／归档基线和密钥检查通过。实际退出、JSON 与 JUnit 一致；上一笔 792 项和中间轮次不累加。首轮 103 项专项通过；类型检查发现四处测试的连续身份比较注解问题，改为分别判断 None 后，最终完整类型检查通过。

## 遗留与下一步

估算的上游资金准备已接通，但仍采用原账户报价来源；拟议的官方参考价测试核算、原账本相应结算、Task 实际 usage 累计限制、独立评测与正式 Worker 激活尚未接通。下一步完成这些最小运行规则，保持未知费用／发送占款，不扩建完整 tokenizer 或逐调用账单项目。估算不代表事前绝无超限费用。

本轮真实模型、原库／Docker、应用 Worker、前端启动均为零；原 500／100／30／1 元、旧占款和真实配置保持。真实员工闭环、三轮／720 case-run、浏览器与恢复及 S6—S7 继续；M3 仍在 S5 实施中，尚未验收。激活仍沿用[最小方案](GridCrew_M3_真实验收最小执行方案.md)的原待确认事项，S8 单独授权。
