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

[M2：Temporal 可靠执行内核正式任务书](tasks/GridCrew_M2_Temporal可靠执行内核正式任务书.md) V1.0 的 S0—S7 实施门禁已通过，候选 `refs/tags/codex/m2-s7-candidate-20261001` 冻结为 `f760b29`。S8 后续已获用户授权；候选的新克隆/空卷完整统一复验已通过，但独立组织/空间逐路径补证受工具风控阻断，S8/M2-20 尚未通过。见[S8 过程报告](tasks/GridCrew_M2_独立验收报告.md)、[进度引用](tasks/evidence/m2_s8_progress_references.json)、[S7 执行报告](tasks/GridCrew_M2_执行与验收报告.md)及[实施计划](tasks/GridCrew_M2_实施计划.md)。[ADR-012](architecture/adr/ADR-012-m2-minimal-executable-release.md) 范围不变；M2 未正式验收，不进入 M3。远程 CI 未运行（没有 Git remote）。

2026-10-01 按用户要求提前编制 [M3：数字员工装配与Agent运行时正式任务书](tasks/GridCrew_M3_数字员工装配与Agent运行时正式任务书.md)及[阶段拆分与验收标准](tasks/GridCrew_M3_阶段拆分与验收标准.md)，包含 S0—S7 实施、S8 独立验收和 24 项门禁。仅文档编制，不改变上述 M2 结论；M2 正式收口及 M3 实施授权均满足前，不启动 M3 S0 或业务实现。

## 权威源

权威产品资料位于 [product/](product/index.md)。源 Word 文档和原型业务内容不允许在 M-1C 修改。当前正式任务书及历史审计链位于 [tasks/](tasks/index.md)。
