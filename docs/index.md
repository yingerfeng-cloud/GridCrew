# GridCrew 文档索引

## 阅读顺序

1. [根目录工作基线](../AGENTS.md)
2. [产品资料](product/index.md)
3. [架构与治理](architecture/index.md)
4. [任务书](tasks/index.md)
5. [基线追踪](baseline/index.md)
6. [开发指南](development/index.md)
7. [运行手册](runbooks/index.md)

## 当前状态

当前 Release 为 R1。M-1 与 M-1C 已完成治理收口；V3.1 原型已作为最新交互参考纳入源资料基线；M0 已完成实施及[独立验收](tasks/GridCrew_M0_独立验收报告.md)。[M1：平台基础与核心领域模型](tasks/GridCrew_M1_平台基础与核心领域模型正式任务书.md)第 0—7 轮已实施完成，并于 2026-09-22 通过[独立验收](tasks/GridCrew_M1_独立验收报告.md)。

[M2：Temporal 可靠执行内核正式任务书](tasks/GridCrew_M2_Temporal可靠执行内核正式任务书.md) V1.0 的 S0—S7 实施门禁已通过，候选 `refs/tags/codex/m2-s7-candidate-20261001` 冻结为 `f760b29`。S8 后续已获用户授权；候选的新克隆/空卷完整统一复验已通过，但独立组织/空间逐路径补证受工具风控阻断，S8/M2-20 尚未通过。见[S8 过程报告](tasks/GridCrew_M2_独立验收报告.md)、[进度引用](tasks/evidence/m2_s8_progress_references.json)、[S7 执行报告](tasks/GridCrew_M2_执行与验收报告.md)及[实施计划](tasks/GridCrew_M2_实施计划.md)。[ADR-012](architecture/adr/ADR-012-m2-minimal-executable-release.md) 范围不变；M2 未正式验收；2026-10-02 用户另行允许 M3 S0 设计准备先行，业务实现门禁不变。远程 CI 未运行（没有 Git remote）。

2026-10-01 编制 M3 任务书；2026-10-02 S0 准备形成设计包；2026-10-04 用户批准 [有限并行方案](tasks/GridCrew_M2_收口推进单.md#项目有限并行方案已批准)，两份任务书更新为 V1.2、[实施计划](tasks/GridCrew_M3_实施计划.md) V0.2。2026-10-05 纯契约、Gateway 软件校验及合成评测准备已交付，见[执行记录](tasks/GridCrew_M3_有限并行软件执行记录.md)，24 项最终门禁不变。M2 未收口，模型/费用、依赖实证及正式评测条件未齐，S0 未正式冻结、S1—S8 整阶段尚未通过。历史准备见 [S0 记录](tasks/GridCrew_M3_S0_设计准备执行记录.md)。

2026-10-05 接续S0依赖准备：[D02隔离解析](tasks/GridCrew_M3_S0-D02_隔离依赖验证记录.md)实际失败，LangGraph SDK要求与现有WebSocket锁不兼容。原候选未采纳，项目锁与此前纯软件交付不变；兼容方向待决定，尚无安装/运行通过结论。

随后用户批准保持现有依赖的[兼容候选调查](tasks/GridCrew_M3_S0-D02_兼容候选调查记录.md)：1.2.2/SDK0.3.15在原71版本下解析成功，但有已知SDK高危公告版本命中；最新已修复SDK0.4.5仍与17.1冲突。未安装或采纳，项目锁/业务代码不变；拟单项WebSocket隔离调整验证待批准，不以解析成功签D02或S0通过。

后续用户明确批准[单项依赖隔离验证](tasks/GridCrew_M3_S0-D02_单项依赖隔离验证记录.md)：1.2.12/SDK0.4.5/WebSocket16.1.1在macOS/Linux ARM64均解析91包成功，其余70原版本保持。91包隔离安装、两循环合成图/传输与98软件测试通过，许可证门禁拒绝两个新表达式；正式锁和业务代码不改；这不是正式采用、D02准入或S0冻结。

## 权威源

权威产品资料位于 [product/](product/index.md)。源 Word 文档和原型业务内容不允许在 M-1C 修改。当前正式任务书及历史审计链位于 [tasks/](tasks/index.md)。
