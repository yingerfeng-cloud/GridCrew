# M3 S4 交付原生证明与完整成果回读执行记录

日期：2026-10-16；输入提交 `c926593`。承接[能力 Worker 与独立工具队列](GridCrew_M3_S4_能力Worker与独立工具队列执行记录.md)，补齐最终交付自身的原生来源证明与完整已完成结果读取。前端/预览后台、Docker/PostgreSQL 继续暂缓，真实模型调用/费用为 0。

## 修改文件

- `contracts/task_agent.py` 增加完整交付请求摘要和 `TaskAgentDeliveryAdmission`；`application/model_execution.py` 增加独立的交付核验端口。Query 仅包含请求摘要、Activity/构建/代际、期限和取消事实，没有原始资料、模型正文、SDK token 或授权布尔值。
- `temporal_workflows/task_agent.py`、`task.py` 增加 `m3-task-delivery-artifact-queue-proof-v1` patch 和交付 Query。新交付在既有成果队列运行，以完整原计划/全部回执绑定稳定 Activity ID；已完成或不在该阶段时不能取得交付证明。旧历史继续使用原控制队列及原命令形态，既有 Release/决策/History 不回写。
- `task_agent_execution.py` 共用现有 SDK 校验并区分计划、步骤和交付三类：交付只接受成果队列的远程 Activity，heartbeat≤10 秒、start-to-close≤60 秒、schedule-to-close≤300 秒，实际尝试/服务端上限最多 4 次，符合既有成果 Activity policy。Query/Describe 必须匹配当前 Workflow/Run/构建/代际、完整交付摘要、实际 pending Activity/attempt 和未取消/未关闭状态；不把已结束的单步当作当前交付。
- 新增 `persistence/task_agent_delivery.py`，从实际持久模型调用、原输入/回执/决策、当前 Registry/策略和原生交付证明重新派生完整计划。计划必须与原请求完全一致、可执行且无需审批；每项结果只能对应原计划的确切步骤和完整前序回执。不存在“已准备”标记或人工完成记录豁免。
- `capability_outputs.py` 增加 `read_delivery`，使用独立交付 reader 复用实际登记/尝试、发送记录、专用 Evidence、活动关联、Artifact 字节、资料 HTTP 证明与 Skill 重算核验。构造每项读取时保留原计划结构，不伪造顶层步骤或声称早先 Activity 仍然 pending；未配置实际交付来源时拒绝。
- 提取原单步消费者的末尾策略/关联/成果/环境复核，单步读取继续使用原待办步骤来源。完整读取在所有结果处理后再次核对原模型/计划来源，再复核此前全部关联、成果及环境，并以同一最新 IAM 快照检查所有结果的动作。后续步骤读取或最后一次模型来源读取期间撤权、禁用成果或撤销早先关联，均不能留下过期的交付许可。
- 文件测试夹具可从未登记的父 Skill 开始真实执行单/多步骤及依赖，新的交付夹具在能力原生阶段关闭后才调用独立交付 reader。原生 SDK 任务专项将交付放到实际成果 Worker 测试队列，并直接调用生产交付 verifier；资料专项通过真实 HTTP/Skill/结果发布器形成引用，再在交付阶段核验原始证明。

源码 SHA、日志 SHA 与校验结果见[机器记录](evidence/m3_s4_delivery_read_20261016.json)。没有新依赖、锁改动、公开 HTTP 路由或迁移，head 保持 0043。

## 验证结果

新增 **21 项软件测试**：独立交付原生尝试和八类 SDK/完整摘要/期限/取消/Run/重试反例；单步骤及真实依赖图的完整回读；六类缺失/伪造/撤权/字节破坏；三个跨步骤过期事实；最后一次模型来源回读造成早先关联撤销。新增 **2 项真实本机 HTTP**，覆盖实际引用回读及原始响应关联的晚撤销，无 HTTP mock response。

专项 **166 passed**，31.53 秒；原生 SDK 任务与两份旧 M3 历史专项 **23 passed**，14.62 秒。最终完整软件 **2657 passed / 360 deselected**，125.68 秒，0 skip，1 个既有 Starlette 弃用提示；原 M2 归档 Replay 纳入该回归。定向 HTTP **111 passed**，45.08 秒；360 项未纳入软件门禁，上述 HTTP 项另行运行，原生数据库/e2e 未运行。

mypy **721 源文件**、Ruff、**723 文件**格式、OpenAPI/TypeScript 可复现及 S0 **20 源冻结**通过。四包离线构建，**7 个生产模块 wheel 字节**匹配，91 个第三方锁保持。类型/导入/测试夹具注解在最终回归前修正；末尾复核顺序保留“先来源、后成果和关联、最后 IAM”的原约束，并增加对应晚撤销反例，没有放宽权限或原生来源。

SQL、原生来源、模型、Registry/IAM 和对象存储为明确软件测试边界；原生专项的最终交付返回仍是明确替身。**这不证明真实 PostgreSQL/MinIO/Worker 或完整 Task 发布已完成**，不签 M3 阶段门禁。

## 遗留与下一步

本轮只完成交付核验和真实已有成果回读，没有生成最终聚合 Artifact/专用交付 Evidence/TaskDeliverable，也没有注册生产 `DELIVER`、M3 结果投影/补偿控制或 CLI 真实部署资产。下一步在成果 Worker 接入受控最终发布、同事务交付事实，再沿原 Task 内核完成结果记录与可逆交付补偿。

真实模型计量/账户价格/费用资产、主备/预算结算、补参/审批/接管/Continue-As-New、三轮评测/发布/浏览器与原生数据库并发约束仍待完成。没有读取、复制、输出、摘要或修改真实 `.env.m3`/Key，没有启动前端、预览后台、Docker、PostgreSQL 或远程 CI。M3 未完成，24 项最终标准、500/100/30/1 元预算与 S8 单独授权保持。
