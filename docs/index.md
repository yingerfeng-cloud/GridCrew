# GridCrew 文档索引

**当前：M3仍在S5，正式评分0／720，尚未验收。** 最新产品 `113bbe9f`，源码指纹 `e136f412…`；M2基线接续保持。

最新8094／Suite v4实际登记180项；首条N02真实回执输入5,661／输出447，仍拒绝，179项未启动。实际物理输入遗漏了模型按协议需要的能力引用校验值及输入Schema校验值。113b已恢复全部信息，24项相关检查、Ruff／格式、mypy通过。见[本次真实失败](tasks/evidence/m3_role6_8094_real_model_rejection_20261113.json)及[完整信息恢复](tasks/evidence/m3_complete_review_pins_20261113.json)。

恢复后原Prompt27有16例估算超限，最高8,289，不能启动。未注册的精简Prompt29草案在完整信息下离线投影60例均通过，最高7,998；**草案尚未编译、注册或真实复验**。下一步落成新的不可变定义／候选再接续验收，不删除契约字段或提高原限额。此前容量通过基于缺字段的线协议，不能视为完整协议可用证明。

**本轮所属API／Worker／前端／控制器均已停止。** 控制器恢复API后正常OIDC退出；API中断exit1保留，已确认恢复PID消失和端口空闲。原库0112、原数据／预算、20份字节、60 Goal、三项故障及受限授权保持。先读[准确交接](tasks/GridCrew_M3_接续交接_20261113.md)，不重做0112、原资产或启动旧控制器。

完整 720 评分、正式发布／入职／Task 浏览器闭环、剩余 S6／S7 及 24 项联合判定仍须完成；S8 另行授权。旧 b90 的软件、Replay 和浏览器局部通过归属各自来源，历史失败与旧未知保持，见[前次交接及证据](tasks/GridCrew_M3_精简接续记录_20261112.md)。

## 工作基线

1. [AGENTS.md](../AGENTS.md)、[任务索引](tasks/index.md)。
2. [M3任务书](tasks/GridCrew_M3_数字员工装配与Agent运行时正式任务书.md)、[已批准最小执行方案](tasks/GridCrew_M3_真实验收最小执行方案.md)。
3. [架构索引](architecture/index.md)、[ADR-014](architecture/adr/ADR-014-m3-usage-based-acceptance.md)。
4. 按需查[产品资料](product/index.md)、[M2→M3交接](baseline/M2_M3_BASELINE_HANDOFF.md)、[开发指南](development/index.md)、[运行手册](runbooks/index.md)。

## 历史

[本次开工前索引](index_history_20261104_start.md)保留旧状态及前轮证据；[更早索引](index_history_20261102.md)继续保留。历史中的“未授权／未运行”仅描述对应时点，不覆盖后续明确授权和实际执行。
