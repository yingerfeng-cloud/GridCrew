# GridCrew 任务书索引

## 当前：M3 S5 真实验收

2026-10-30：目标 active；按已批准的最小方案继续，无需重复申请同范围启动、迁移、合成资料或模型复验授权。原人民币500／日100／轮30／Task1元及资源边界保持，未知占款保留；S8另行授权，不进入M4。

[最新停止与修复记录](GridCrew_M3_S5_模型超时停止与诊断修复记录_20261031.md)及[机器证据](evidence/m3_run49a_unknown_stop_20261031.json)（[前次观测](GridCrew_M3_S5_完整评测进度与正常例时延观测_20261030.md)、[前次采用](GridCrew_M3_S5_完整180项运行与登记及重试读取修复记录_20261030.md)）为当前检查点：

- 首批180项Task全部单次派发并原生关闭；collector误拒合法重试关联而失败，正式评分0，不能声称三轮通过。
- 修复提交`d0fcd34`，源码`2dd6c638…fff9f8c`；组合547项软件、相同SQL字节750项独立PG验证通过。0087已实际采用，迁移前后138业务表及资金保持，四应用角色全部ready。
- Suite5新Run因额外整批日担保503回滚；单Sandbox S09真实ACK后因agent.missing_input_invalid失败，0preview，不重抽样。该过严准入已按ADR-014修正并通过110项定向检查，源a349已实际采用且四角色ready，Suite6／新Run49a完整180已正式派发（最多2在途），登记卡点已解除；原硬预算／unknown保护保持。
- 完整720 case-run、真实主备故障路由、版本／发布／灰度／回滚、浏览器／恢复及S7仍需完成。最新局部运行或软件检查不替代最终验收。

2026-10-31本地：同Run已163/180 ACK且全部原生关闭（43 completed／117 failed／3 cancelled），17项未发送；r1 file_verify-S03真实OpenAI超时、回执usage缺失，触发原unknown停止保护。dispatcher64819已一次SIGINT并退出0，collector沿真实Continue-As-New链正常CANCELED，原生RUNNING为0、正式评分0；前后13张任务／回执／预算表摘要保持。超时观测修复已采用到源码130d95bb，280项组合及原树74项通过；原a349应用进程尚未切换。未知费用保留，禁止重启原派发或重发该请求；继续集中修复延迟／路由后再完整评测。正常N06墙钟117.756秒，有限旧新Replay3项通过不等于S6/S7。

## M3 权威入口

- [正式任务书](GridCrew_M3_数字员工装配与Agent运行时正式任务书.md)。
- [实施计划与24项追踪](GridCrew_M3_实施计划.md)。
- [已批准最小执行方案](GridCrew_M3_真实验收最小执行方案.md)及[Accepted ADR-014](../architecture/adr/ADR-014-m3-usage-based-acceptance.md)。
- [已批准阶段门禁澄清](GridCrew_M3_S0_设计冻结与运行门禁澄清提案.md)。
- [M2→M3基线交接](../baseline/M2_M3_BASELINE_HANDOFF.md)：产品内容承接与Git历史／验收映射均以该记录核验，不因缺直接合并线重复合并。

## 已验收阶段

- M0：[正式任务书](GridCrew_M0_终局架构冻结与工程骨架正式任务书.md)、[独立验收报告](GridCrew_M0_独立验收报告.md)。
- M1：[正式任务书](GridCrew_M1_平台基础与核心领域模型正式任务书.md)、[独立验收报告](GridCrew_M1_独立验收报告.md)。
- M2：[正式任务书](GridCrew_M2_Temporal可靠执行内核正式任务书.md)、[阶段拆分](GridCrew_M2_阶段拆分与验收标准.md)、[独立验收报告](GridCrew_M2_独立验收报告.md)。产品候选fd7bd4e、收口15c3df7及原tag保留，承接关系见上方交接记录。

## 历史与规划

[整理前的完整任务索引原文](index_history_20261030.md)逐字保留全部历史执行记录链接、计划、失败和批准时点。按具体问题查阅，勿把历史“当前／待批准／关闭／S1”当作此刻状态。[R1规划](GridCrew_R1开发任务总纲.md)不替代当前正式任务书。
