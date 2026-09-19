# ADR-010: 外部 AI 平台作为 Skill 提供者而非平台内核

- 状态：Accepted
- 日期：2026-07-25
- 关联：PRD V2.2 第 2、5、10 章；开发计划 V2.2 第 2 章

## 背景

PRD 明确 GridCrew 不绑定 Dify、FastGPT、LangGraph 或任何单一专业系统。

## 决策

Dify、FastGPT、自研智能体平台等只能作为 Skill 或能力提供者接入，不得成为 GridCrew 任务、权限、身份或员工生命周期的权威中心。

## 理由

保持 GridCrew 平台内核独立、可替换和可治理。

## 影响

外部 AI 平台接入必须通过 Skill、Tool Gateway、Model Gateway 和 Connector 边界。

## 替代方案

将外部 AI 平台作为 GridCrew 内核或任务中心。

## 后续约束

是否在 R1 使用 Dify 作为能力开发平台仍需在 M0/M3 明确接入策略。
