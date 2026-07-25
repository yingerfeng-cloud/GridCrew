# ADR-009: Agent Runtime 与 Temporal 职责边界

- 状态：Accepted
- 日期：2026-07-25
- 关联：PRD V2.2 第 9 章；开发计划 V2.2 第 2、9 章

## 背景

GridCrew 需要智能规划，也需要可靠任务执行。两类职责不能混淆。

## 决策

Agent Runtime 负责理解、规划、路由、补参判断和解释；Temporal 负责任务生命周期、等待、重试、补偿和恢复。

## 理由

该边界避免 Agent 图或 LLM 状态成为企业任务权威。

## 影响

Agent Run 是可审计运行记录，不是 Task 的状态机。

## 替代方案

用 LangGraph 或 Agent 状态直接承载正式任务生命周期。

## 后续约束

所有正式任务状态推进必须能回到 Temporal 执行语义。
