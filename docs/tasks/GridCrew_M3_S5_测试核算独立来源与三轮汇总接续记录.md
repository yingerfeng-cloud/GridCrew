# M3 S5 测试核算独立来源与三轮汇总接续记录

日期：2026-10-24。原提交：`b1658478420ed10a5b2d1fa1d9606d2ff41525e5`。本轮为默认关闭的软件接续，**不是实际模型调用、费用账单或 M3 验收通过记录**。

## 目的与结果

按用户“尽快推动 M3 验收”的要求，费用工作收敛到验收需要的原始用量复算和汇总。复用已有原账本、受保护的用量及参考报价，不新增账单导入、资金池或财务系统。对应[最小执行方案](GridCrew_M3_真实验收最小执行方案.md)和仍为 Proposed 的 [ADR-014](../architecture/adr/ADR-014-m3-usage-based-acceptance.md)；原确认尚未得到回复，不改变当前权威规则。

独立读取现在可以显式选择原 v2 准备中的固定公开参考价，按原始回执的实际 usage 复算。读取者自行核对报价快照、原 pin、目标、范围、时间和采集身份，不依赖执行器声称的金额。缺少参考来源、用量或原件时保持未知。

已有 `test_calculation` 结算通过另一条只读核验路径：对照原生已关闭的 Task、原发送与每份原始回执、受保护的 usage 来源以及固定参考价。核对后分别保留 `test_calculation` 和 `test_calculated_amount_cny`，不将其放进实际账单 `charges` 或 `actual_amount_cny`。实际账单到达时两类事实可以并存；读取期间不释放预留、不写结算或修改账户。

原 180 案例、三轮归属及完整汇总要求保持。新增测试核算金额的汇总和结算／Evidence 去重；一个案例未知时整体核算金额保持未知。已证明从未发送的原释放事实可以记录零，发送后未知不能记零。官方账单总额与未知案例数量继续独立展示，不把核算当作真实扣费。

## 修改文件

- `packages/py/contracts/src/gridcrew_contracts/evaluation_costs.py`：可选参考来源、测试核算事实和汇总字段；旧默认序列化保持。
- `packages/py/persistence/src/gridcrew_persistence/evaluation_cost_quotes.py`、`evaluation_test_costs.py`、`evaluation_cost_sources.py`：原报价／回执／Task 的独立读取和复算；新选项默认关闭，须显式提供固定参考价目录。
- `packages/py/persistence/src/gridcrew_persistence/model_reference_quotes.py`：抽出纯身份计算，原身份算法保持，供独立读者核对。
- `packages/py/application/src/gridcrew_application/evaluation_cost_sources.py`：原案例与三轮范围内的核算汇总及重复来源拒绝。
- `tests/test_m3_evaluation_test_costs.py`、`tests/fixtures/m3_evaluation_test_costs.py`、`m3_evaluation_costs.py`、`m3_evaluation_cost_cohort.py`：独立读取、改写、未知和汇总验证；SQL、IAM、对象存储、HTTP、原生历史和既有核算采集为明确的软件替身边界。
- `packages/ts/contracts/openapi.json`、`packages/ts/contracts/src/generated.ts`：同步可选核算汇总字段，无新依赖。

## 验证

最终来源指纹：`c9743d106abe03bf17e46aeb95141728e2dfd650f7b8cd8007733661b2f4030e`。终态原始结果、唯一 nodeid 数量与哈希见[机器记录](evidence/m3_s5_test_cost_sources_20261024.json)。

- 131 项唯一 Python 用例通过，包含新增 28 项；0 failed、0 skip、0 unexpected。覆盖本轮来源、原费用读取／完整三轮服务、参考报价和原核算验证器。
- Python 全仓类型检查（1521 源文件）、Ruff 检查／格式（1954 文件）、OpenAPI／TypeScript 契约复现、全工作区 TypeScript 类型、S0 冻结 20 项及秘密扫描通过。
- 严格文档／基线／Word／原型／归档检查通过；全部 9 组检查属于同一最终源码。

初轮失败保留：新夹具的备用目标沿用了主目标价版本，23 项新用例在固定价读取时失败；已修正夹具。类型检查指出报价联合类型和测试字典推断问题，已修复。契约检查发现可选汇总字段尚未生成，已同步后复现通过。第一次手工生成未设置 CI，依赖状态检查尝试联网后失败；补上与既有检查相同的 CI 环境后完成，未修改依赖声明或锁。先前失败和通过次数不与最终 131 项相加。

这些验证不构成 180 个真实采集案例、原生数据库约束验证、供应商账单或真实三轮通过证据。

## 遗留与下一步

正式 API／Worker 来源组合未选择测试核算选项，现行评分未因此将估算判为完整计数或将账单未知判为通过。0054 未应用，没有新增模型发送、Docker／数据库复验、前端或应用 Worker 启动。原数据、2 元未知占款及 500／100／30／1 元上限保留。

下一步接通版本化的验收判定与启动配置，沿同一产品链开展模型、员工任务和三轮真实验证；不继续建设通用费用功能。新的运行口径和原专用环境执行范围仍沿用原待确认事项，不重复申请。S3—S7 真实证据继续，S8 独立验收仍另行授权，M3 未验收。
