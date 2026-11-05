# GridCrew 文档索引

**M3 当前仍在 S5，尚未验收，正式评分 0／720。** 4,096 输出／每 Task 最多两次实际模型调用已按 2026-11-05 明确批准采用。OpenAI 主模型的首条 N02 Task 已真实完成；同一批次随后运行到 145／180 条，35 条未启动，因运行脚本越过六次暂停上限而退出。该批次按失败保留，不能计作完整验收。模型与 Worker 已关闭，原基础服务和数据保留；单 API 已恢复且模型关闭。

145 份真实 History 已保存；离线首计划诊断中 22 条正向路由案例均匹配原预期，另有 10 条偏差照实保留，均不作为正式评分。136 条包含模型调用的已关闭 Task 已核算测试费用 8.68020800 元，未新建资金、提高限额或释放未知占款。[失败与修复证据](tasks/evidence/m3_openai_partial_run_interruption_20261105.json)。

运行控制修复已完成 63 项无模型检查：正常授权 Run 读取加原快照校验、1／60／120／180 检查点、最多两次读取重试及最终暂停保护，包含完整 180 条观察流程的超时故障测试。后续仍需新的完整批次、720 项正式评分、浏览器发布闭环及 S6／S7，S8 另行授权。

[此前完整 Python 13,714 项](tasks/GridCrew_M3_Python软件完整范围复验记录_20261105.md)、[独立 PostgreSQL 962 项](tasks/GridCrew_M3_0097数据库复验执行记录_20261105.md)、[27 份 M3 History 与 21 项 M2 兼容检查](tasks/GridCrew_M3_S6_真实History严格回放执行记录_20261105.md)均有原来源对应关系，不能代替最终新候选 S7。

当前详细状态以[验收推进状态](tasks/GridCrew_M3_验收推进状态_20261104.md)与[容量采用及接续记录](tasks/GridCrew_M3_4096容量采用与真实验收接续记录_20261105.md)为准；[真实界面入口](http://127.0.0.1:52219/account)。

新窗口在正式 Task 前被额外整批资金预测拒绝（81.07 可用／82.02 预测）。已按 ADR-014 对齐逐 Task 启动可用检查，原硬额度、原子预留与占款不变；82 项相关检查通过，真实复验待新来源绑定。[修复核验](tasks/evidence/m3_total_task_availability_fix_20261105.json)。

## 工作基线

1. [AGENTS.md](../AGENTS.md)、[任务索引](tasks/index.md)。
2. [M3任务书](tasks/GridCrew_M3_数字员工装配与Agent运行时正式任务书.md)、[已批准最小执行方案](tasks/GridCrew_M3_真实验收最小执行方案.md)。
3. [架构索引](architecture/index.md)、[ADR-014](architecture/adr/ADR-014-m3-usage-based-acceptance.md)。
4. 按需查[产品资料](product/index.md)、[M2→M3交接](baseline/M2_M3_BASELINE_HANDOFF.md)、[开发指南](development/index.md)、[运行手册](runbooks/index.md)。

## 历史

[本次开工前索引](index_history_20261104_start.md)保留旧状态及前轮证据；[更早索引](index_history_20261102.md)继续保留。历史中的“未授权／未运行”仅描述对应时点，不覆盖后续明确授权和实际执行。
