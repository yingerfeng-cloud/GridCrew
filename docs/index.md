# GridCrew 文档索引

**当前：M3 仍在 S5，正式评分 0／720，尚未验收。** 产品提交 `1dcfcb61`，源码指纹 `f199fd76…`；M2 产品接续关系保持。

容量修复已完成：122 项相关回归、Ruff／格式／mypy 通过，原 60 例只读容量检查全部通过，最高 7,993。见[容量实证](tasks/evidence/m3_review_wire_compaction_20261113.json)。这些结果不代替同源完整 S7。

最新 Run `c976762c…` 已登记 180 项；首条 N02 取得真实模型回执（输入 5,468／输出 459），但 Task 只绑定回执和来源，未提供待复核成果，模型拒绝。179 项未启动，无扩批或正式评分。成果相关对象已经存在于核验过的 20 份原件中，下一步核对原 Case 目标和 Goal／来源绑定，修正缺项。见[真实失败实证](tasks/evidence/m3_role6_c976_real_model_rejection_20261113.json)。

原库 0111、Role6 Release v18、既有受限关联、20 份原件、60 Goal 和三项故障记录均已完成；本轮 Suite 追加到 v2。所属 API／Worker／前端／控制器均已停止，控制器正常 OIDC 退出，原持久服务与数据保留。先读[当前接续交接](tasks/GridCrew_M3_接续交接_20261113.md)，不重复启动旧控制器、迁移、登记或已通过检查。

完整 720 评分、正式发布／入职／Task 浏览器闭环、剩余 S6／S7 及 24 项联合判定仍须完成；S8 另行授权。旧 b90 的软件、Replay 和浏览器局部通过归属各自来源，历史失败与旧未知保持，见[前次交接及证据](tasks/GridCrew_M3_精简接续记录_20261112.md)。

## 工作基线

1. [AGENTS.md](../AGENTS.md)、[任务索引](tasks/index.md)。
2. [M3任务书](tasks/GridCrew_M3_数字员工装配与Agent运行时正式任务书.md)、[已批准最小执行方案](tasks/GridCrew_M3_真实验收最小执行方案.md)。
3. [架构索引](architecture/index.md)、[ADR-014](architecture/adr/ADR-014-m3-usage-based-acceptance.md)。
4. 按需查[产品资料](product/index.md)、[M2→M3交接](baseline/M2_M3_BASELINE_HANDOFF.md)、[开发指南](development/index.md)、[运行手册](runbooks/index.md)。

## 历史

[本次开工前索引](index_history_20261104_start.md)保留旧状态及前轮证据；[更早索引](index_history_20261102.md)继续保留。历史中的“未授权／未运行”仅描述对应时点，不覆盖后续明确授权和实际执行。
