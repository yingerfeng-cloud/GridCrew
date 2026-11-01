# GridCrew 任务书索引

## 当前：M3 S5 真实评测，尚未验收

2026-11-01：目标 active；源码修复提交 `0974bf1`，源 `27529184…181e29`，原库0092。审批 begin 的来源约束遗漏已修复，真实 S09 成功进入审批等待并经正式取消闭合。新 Run `9fea9367-23e5-508f-9459-252c9b1df97d` 正在运行；最近一次快照为 **43/180 ACK、42个原生关闭、8个正常完成、137 pending、正式评分0**。API、三个 Worker、同Run dispatcher／collector和专属合成来源运行中，最大2在途。

[本轮修复与实际运行记录](GridCrew_M3_S5_审批来源约束修复记录_20261101.md)记载56项定向测试、S09原件、已闭合的预期等待及13个不同真实Run的严格Replay通过。局部通过不替代完整720评测、版本发布／浏览器、S6可靠性／灾备、S7新克隆门禁与另行授权的S8。下一步完成当前同Run三轮评分，再继续另三候选；不得恢复旧失败Run或补写通过。

## M3 权威入口

- [正式任务书](GridCrew_M3_数字员工装配与Agent运行时正式任务书.md)、[阶段标准](GridCrew_M3_阶段拆分与验收标准.md)、[实施计划与24项追踪](GridCrew_M3_实施计划.md)。
- [已批准最小执行方案](GridCrew_M3_真实验收最小执行方案.md)、[Accepted ADR-014](../architecture/adr/ADR-014-m3-usage-based-acceptance.md)、[阶段门禁澄清](GridCrew_M3_S0_设计冻结与运行门禁澄清提案.md)。
- [M2→M3基线交接](../baseline/M2_M3_BASELINE_HANDOFF.md)。
- [context v5／0092采用及897项数据库验证](GridCrew_M3_S5_context_v5与0092代码采用检查点_20261031.md)。

继续原500／100／30／1元预算、合成非敏感资料及唯一账本，unknown占款保持；已批准范围内不拆分重复申请。S8另行授权，不进入M4。

## 已验收与历史

- M0：[任务书](GridCrew_M0_终局架构冻结与工程骨架正式任务书.md)、[独立报告](GridCrew_M0_独立验收报告.md)。
- M1：[任务书](GridCrew_M1_平台基础与核心领域模型正式任务书.md)、[独立报告](GridCrew_M1_独立验收报告.md)。
- M2：[任务书](GridCrew_M2_Temporal可靠执行内核正式任务书.md)、[独立报告](GridCrew_M2_独立验收报告.md)。
- [本次整理前完整索引](index_history_20261101.md)、[2026-10-30更早完整索引](index_history_20261030.md)。历史记录保持原文，只证明当时状态，不能覆盖当前授权或执行事实。
- [R1规划](GridCrew_R1开发任务总纲.md)不替代当前任务书。
