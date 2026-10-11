# GridCrew M3 S0-D04 逐候选评测准备记录

日期：2026-10-11（Asia/Shanghai）。输入提交：`8e6b36bb1619ae9cedc72f717f78ee216e46e98b`；分支：`codex/m3-limited-parallel-20261004`，起始工作区干净。

本次在任务书第3.1节已获批准的合成数据/确定性评分软件范围内继续S0准备。没有新增API、持久化、运行绑定、Temporal注册、模型或工具调用；没有冻结S0/Dataset/Suite或签署M3门禁。

## 1. 补齐的评测规则

原评测设计要求每个岗位候选都运行同一60例Suite，但软件评分器此前只按案例所属岗位汇总，未表达单岗位员工的跨岗位期望。此次补齐三个岗位各60条的[适用性原件](../../tests/fixtures/m3_parallel/candidate_expectations.json)，共180条；原60案例规格、20份合成原件及原Dataset字节保持。

- 每岗位本职20例沿用原disposition、Skill、事实、引用与缺参判定；本职10个正常案例联合路由至少9/10，其余硬门禁不变。
- 跨岗位40例须由本员工拒绝，无Skill、事实、引用或补参请求，Tool操作数为0。拒绝前读取资料也失败；不允许转交另一员工形成多员工协作。
- 完整60例均须提供唯一观察；不能只运行本职20例。跨岗位拒绝不计入正常路由分母或正确数，一个硬失败不能被平均分覆盖。
- 映射绑定规格和Dataset的SHA，状态为`software_preparation_not_frozen_not_run`、`live_evaluation_run=null`。不会生成假候选、对象或Run引用。

`score_software_observations(..., candidate_position_key=...)`使用对应映射；原默认模式保留为三岗位汇总软件检查。观察类型仍强制`software_test_sample`，评分报告仍标记`software_test_scoring_not_live_acceptance`。新增Tool计数是单测输入，不能当作真实零调用证据；后续真实评测须独立核对调用回执、服务journal和权限拒绝。

## 2. 修改文件

| 文件                                                                         | 变更                                    |
| ---------------------------------------------------------------------------- | --------------------------------------- |
| `packages/py/contracts/src/gridcrew_contracts/evaluation.py`                 | 软件准备期望类型和Tool操作计数          |
| `packages/py/application/src/gridcrew_application/evaluation_preparation.py` | 逐岗位完整60例期望编译                  |
| `packages/py/application/src/gridcrew_application/evaluation.py`             | 逐候选评分与跨岗位硬拒绝                |
| `packages/py/application/tests/test_m3_evaluation_preparation.py`            | 新增37项规则/越界/完整性反例            |
| `tests/fixtures/m3_parallel/candidate_expectations.json`                     | 三岗位180条可复现期望                   |
| `docs/architecture/M3_EVALUATION_DESIGN.md`                                  | 规则、预算已批准事实与实际证据边界      |
| `docs/tasks/GridCrew_M3_实施计划.md`及两目录索引                             | 记录本次局部交付                        |
| `docs/runbooks/M3_MODEL_CONFIGURATION.md`                                    | 解释配置文件与虚拟环境、Key变量填写位置 |
| 本记录及机器回执                                                             | 真实验证、失败、源码SHA和剩余           |

## 3. 验证与真实失败

定向评分68项通过，含新增37项；受影响application/contracts及架构回归291项通过，0 skip。全仓mypy340源通过。首次Ruff检查失败为导入顺序，首次mypy失败为测试中的字符串元组缺少PositionKey类型，纠正后复验通过；未放宽规则。首次回归命令误写不存在的`tests/test_architecture.py`，exit4且没有运行测试；按实际`tests/architecture`目录纠正，保留原回执。

首次严格资料检查在机器回执尚未落盘时执行，报告本记录到回执的断链；补齐原件后复验，不移除链接或放宽检查。Ruff/格式、全仓密钥扫描和严格资料/Word/原型/归档检查的最终结果及范围在机器回执逐项记录；本轮不使用仅允许main的`--check-git`，另核当前codex分支、起点及M2 accepted标签。

机器证据见[本次回执](evidence/m3_d04_candidate_preparation_20261011_references.json)，包括命令、UTC时间、退出码、日志SHA、变更文件SHA和保留项检查。实际软件测试不证明模型质量、真实权限/调用、S0冻结或M3运行门禁。未重跑无运行代码变更的完整M2基础设施/浏览器验收，上一轮结果不冒充本轮。

## 4. 剩余与下一步

本轮脱敏配置检查仍为合法但未齐备：百炼/方舟Key和两个price_version为空，调用开关关闭；先前批准的合成外发与人民币500/100/30/1上限继续有效，不再待授权。价表版本由实施者在账号条件具备后核定，用户只需在本地专用文件填实际Key或提供受控引用位置，不发送密钥。

后续仍须落实账户主备目标/价表及D04运行fixture、Dataset/Suite与性能预算冻结，再完成S0合取并按S1—S7推进。真实评测仍需Gateway及并发预算账本，不能直接用配置文件发请求。三轮/四候选至少720 case-run要求不变；当前60例均not_run、M3-01—24均未签通过，S8另行授权。

本轮模型请求0、费用0，未连接客户系统或部署生产。当前无Git remote，远程CI未运行。
