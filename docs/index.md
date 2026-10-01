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

[M2：Temporal 可靠执行内核正式任务书](tasks/GridCrew_M2_Temporal可靠执行内核正式任务书.md) V1.0 已获 S0—S7 实施授权；S0—S6 已分别提交，S6 为 `614c130`。S7 全新克隆/全量真实验证及精确资源清理门禁已通过，随本阶段提交冻结候选 `refs/tags/codex/m2-s7-candidate-20261001` 并停止。见[执行与验收报告](tasks/GridCrew_M2_执行与验收报告.md)、[最终S7引用](tasks/evidence/m2_s7_final_gate_references.json)及[实施计划](tasks/GridCrew_M2_实施计划.md)。[ADR-012](architecture/adr/ADR-012-m2-minimal-executable-release.md) 的最小范围保持不变；S8/M2-20 尚未执行，不能宣称 M2 正式验收，不进入 M3。远程 CI 未运行（没有 Git remote）。

## 权威源

权威产品资料位于 [product/](product/index.md)。源 Word 文档和原型业务内容不允许在 M-1C 修改。当前正式任务书及历史审计链位于 [tasks/](tasks/index.md)。
