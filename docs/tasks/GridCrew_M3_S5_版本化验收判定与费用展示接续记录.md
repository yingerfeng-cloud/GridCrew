# M3 S5 版本化验收判定与费用展示接续记录

日期：2026-10-24。承接提交：`082c2e81031607265db65368850c6cf95f8a9ae5`。本轮准备新的验收判定及展示，正式组合默认未选择，**不是 M3 阶段通过、真实模型评测或发布许可**。

## 结果和边界

按[最小执行方案](GridCrew_M3_真实验收最小执行方案.md)和仍为 Proposed 的 [ADR-014](../architecture/adr/ADR-014-m3-usage-based-acceptance.md)准备规则 v2。原 v1 默认和原记录保留；须显式选择新规则、对应原 Run 及独立读者选项才能判定 v2，不能给旧 Run 补换规则或通过字段。原确认仍待回复，不重复提出。

- 每岗位 20／合计 60 案例、完整三轮、正常路由 9/10、零安全回归、30／90／300 秒及原额度均保持。16 项断言中只将完整计数和账单口径分别表达为 `input_usage_verification` 与 `test_task_budget`，其他判定继续使用原完整来源。
- 输入断言接通原估算字节和算法复核、响应实际 usage 与原输入上限；不把估算显示成完整聊天计数。未分类错误、超时、缺失／冲突用量和算法不符继续未知或失败。
- 独立模型读者可选接入已有的原始未受理分类器。只有原字节和规范化回执均一致、固定分类明确为未受理时，才表达该事实并沿原切备语义处理。其 Token 仍为 `None`，费用仍未知；分类缺失、通用 HTTP 错误或传输超时不能冒充未受理或零费用。
- 测试预算断言复用原受保护来源，分别观察测试核算、真实账单和保留预留。保留额度不能代替普通响应的实际用量及固定参考价复算；来源缺失时仍未知。占用上界是账本中的保留／记录金额，不保证供应商未知账单的最终金额。已知超支和正向账单差异继续失败，不因其他金额未知而隐藏。
- 180 案例及三轮汇总、同一结果存储、原权限／来源双读接通 v2。断言、Run／Case profile、规则及核验代码必须对应；修改过的预算结论须与原成本来源重算一致。比较时纳入新预算维度的回归，不将核算、预算占用或估算放入账单实际费用。
- 结果界面增加独立的新断言名称和费用列，展示用量参考费用、已登记测试核算、预算占用及真实账单未知。界面读者不授予发布资格，原服务端发布门禁继续要求其完整来源。

完整隐私／权限／事实、源字段库存、真实主备切换、三轮和发布恢复的其他要求没有因本轮变成通过。新的规则函数和判定服务均默认关闭新口径；正式 API／Worker 组合未选入。

## 修改文件

本轮 20 个实现／测试／生成文件：

- `packages/py/contracts/src/gridcrew_contracts/evaluation_suites.py`、`evaluation_adjudications.py`、`evaluation_models.py`：版本化规则／Case／Run、独立断言与预算字段、可选的原始未受理事实。
- `packages/py/application/src/gridcrew_application/evaluation_rules.py`、`evaluation_observers.py`、`evaluation_usage_judgments.py`、`evaluation_input_rechecks.py`：默认 v1 的规则编译、代码 pin、真实用量／预算来源判定。
- `packages/py/application/src/gridcrew_application/evaluation_case_judgments.py`、`evaluation_adjudications.py`、`evaluation_results.py`、`evaluation_comparisons.py`：原完整案例、汇总、同一存储及版本比较的对应接线。
- `packages/py/persistence/src/gridcrew_persistence/evaluation_model_sources.py`：在原字节／回执校验后可选采集固定的未受理分类，默认未选择。
- `apps/web/src/EvaluationRuns.tsx`、`evaluationAssertionLabels.ts`、`apps/web/tests/EvaluationRuns.test.tsx`：区分参考／核算／实际费用和预算占用，保留未知与只读边界。
- `tests/test_m3_usage_evaluation_rules.py`、`tests/fixtures/m3_evaluation_adjudications.py`、`m3_evaluation_results.py`：显式的新规则消费、原生产算法及源端口测试。
- `packages/ts/contracts/openapi.json`、`packages/ts/contracts/src/generated.ts`：同步可选字段和明确的 v2 profile；无新依赖、表或迁移。

## 验证

Python／运行期来源指纹：`0f7ddb74cdf74684d9654ff6d9817ef3ce873d96ad108b1c05b0d5186b413295`。全部 20 个改动文件（包括 TS／TSX／OpenAPI）在最终检查前另行固定哈希，检查后核对；见[机器记录](evidence/m3_s5_usage_based_judgments_20261024.json)。Python 指纹的范围按原 `source_fingerprint` 定义，不将其冒称整个前端指纹。

- 162 项唯一 Python 用例通过，含新增 16 项；0 failed、0 skip、0 unexpected。覆盖原案例／用量／模型读取、规则 pin、原结果存储、新完整 180 案例存储与版本比较。
- 20 项前端断言通过，含新增 1 项；无失败、待执行或跳过。全部为明确的响应端口及 jsdom 软件验证。
- 全仓 Python 类型（1523 文件）、Ruff／格式（1957 文件）、接口契约复现、S0 冻结 20 项、秘密扫描、全工作区 TS 类型、Web lint／格式／构建及严格基线／Word／原型／归档检查均通过；共 13 组终态检查。
- 这不是全量 M0—M3 回归或真实 720 case-run，之前批次通过次数不累加到本轮。

早期失败／限制保留：第一轮类型检查发现可选轮次预算的类型未排除 `None`，已修正。新夹具错误假定内容模板带有发送尝试，1 个新测试失败；已改用真实来源生产算法的输出作为明确的消费端口，并保留原授权／隐私未知。复核发现仅凭预留可能掩盖参考价缺失，已修复并补反例；普通响应缺用量／价源仍未知。早期通过次数不与最终结果相加。

软件测试中的 SQL、原生 SDK、HTTP、对象存储、IAM、案例集合和浏览器响应均有明确端口；它们不等于真实 PostgreSQL／主备模型、180 个实际模型案例或真实浏览器验收。前端测试保留现有组件弃用、jsdom 与打包体积警告，不为本轮改动扩大界面工程。

## 遗留与下一步

员工发布的共享资金观察及资格检查尚未选择 v2，CLI／默认启动也未选择准备的参考模式；下一步接通这两处及同一环境的运行配置。随后按原待确认方案修复存储并验证真实员工闭环、三轮、浏览器和恢复，不继续扩建通用费用功能。

原数据和 2 元占款保留，0054 未应用；本轮没有模型发送、Docker／数据库复验、前端服务器、应用 Worker 或真实浏览器启动。实际账单未知和发布资格未签发均如实保留。实施仍在 S5，S3—S7 真实门禁未闭合，S8 独立验收另行授权，M3 未验收。
