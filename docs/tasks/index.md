# GridCrew任务书索引

[M3 当前验收结论、交付物与剩余工作](GridCrew_M3_接续交接_20261113.md#核心验收进度)

## 11 月 13 日历史记录

**2026-11-13，用户已暂停 M3。** 当前在 S5，720 项正式评测中有 0 项取得评分。产品提交为 `d44ccbbb`，原库为 `0115_m3_review_plan_inputs`。

已只读核对上轮Luna的两份真实输出：把未来读取当成缺参，修复后又包含错误字段／校验值，实际被服务端拒绝。新Prompt31明确规格与运行依赖，旧1—30版保持，严格校验及原全部门槛不变。327项软件、49项独立PostgreSQL、局部mypy／Ruff通过；临时资源已清理，原资源／业务／资金保持，不是完整S7。

同员工候选v22已登记，原ModelPolicy16（Luna主／Terra-none备）／Role6／Workflow4保持；既有授权内7项关联完成，v21仅撤销未来资格，有效空间32。原20份资料／60例、三项真实故障及独立对账完成，新Suite1已登记。真实登记后120份初始／修复消息最高估算7862／7990，均在8000内。

Prompt31／v22的真实N02仍因`agent.missing_input_invalid`失败，1次Luna调用usage5885／2017，179未启动。原件证明它仍把已给规格当成缺参；服务端拒绝执行。控制器60111已停止所属应用并正常退出0，无continue／正式评分。

接手入口见[暂停交接](GridCrew_M3_接续交接_20261113.md)。候选 v23 的评测资料、Suite 和 120 份输入已核对，Sol 主、Luna 备的本地配置检查通过。新 Run 仅有计划，Sol 实际调用 0 次。详见[本轮证据](evidence/m3_review31_progress_20261113.json)。

剩余完整720、浏览器发布／入职／Task、S6和同源完整S7／24项判定。S8另行授权；没有稳定批次速度，不承诺具体结束日期。旧[699／Luna16记录](evidence/m3_review_scope699_luna16_progress_20261113.json)及所有失败保留。

## M3权威入口

- [正式任务书](GridCrew_M3_数字员工装配与Agent运行时正式任务书.md)、[阶段标准](GridCrew_M3_阶段拆分与验收标准.md)、[24项追踪](GridCrew_M3_实施计划.md)。
- [已批准最小执行方案](GridCrew_M3_真实验收最小执行方案.md)、[ADR-014](../architecture/adr/ADR-014-m3-usage-based-acceptance.md)、[阶段门禁澄清](GridCrew_M3_S0_设计冻结与运行门禁澄清提案.md)。
- [M2→M3基线交接](../baseline/M2_M3_BASELINE_HANDOFF.md)。

按已批准的最小执行方案，文件核验员工首次发布、入职和业务任务需要该版本一份三轮合格评分。灰度与回滚需要同员工的第二个合格版本。四候选 720 项另列为覆盖目标。原授权额度、合成资料和用量账本继续适用，未知用量按原记录保留。S6 恢复及 S7 联合判定按原任务书验收。负责人已于 11 月 22 日批准，S7 达标并冻结后由未参与实施的评审者直接启动 S8。[最小执行方案](GridCrew_M3_真实验收最小执行方案.md) · [当晚授权](../architecture/adr/ADR-016-m3-scoped-incremental-evaluation.md) · [当前实测与剩余工作](GridCrew_M3_接续交接_20261113.md)

## M4 协作空间与正式任务闭环（预编）

[正式任务书预编版](GridCrew_M4_协作空间与正式任务闭环正式任务书.md)与[阶段拆分与验收标准](GridCrew_M4_阶段拆分与验收标准.md)供范围评审。M3 S8 独立验收通过并正式收口后，按获验基线定稿，由用户明确授权 M4 开工。

## 已验收与历史

- M0：[任务书](GridCrew_M0_终局架构冻结与工程骨架正式任务书.md)、[独立报告](GridCrew_M0_独立验收报告.md)。
- M1：[任务书](GridCrew_M1_平台基础与核心领域模型正式任务书.md)、[独立报告](GridCrew_M1_独立验收报告.md)。
- M2：[任务书](GridCrew_M2_Temporal可靠执行内核正式任务书.md)、[独立报告](GridCrew_M2_独立验收报告.md)。
- [开工前索引原文](index_history_20261104_start.md)、[更早索引](index_history_20261102.md)。
