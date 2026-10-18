# GridCrew M3 S4 Task 发布结果与正式交付执行记录

日期：2026-10-18；输入 `8478763545ee0d30acbdc5df06e4b2c3ca20d45b`；分支 `codex/m3-limited-parallel-20261004`。M3 目标保持活动，承接上一轮已提交的批准与物理发送事实，继续原任务书。

## 实现与文件

新增发布结果契约、共享物理事实读取、独立 M1/Evidence 采集与受保护结果 reader，以及原 Tool 执行器内的 publication 分派。原完整结果图、审批后交付读取、最终成果类型、Artifact Worker 装配、私有证据投影和补偿入口同步接通。逐文件摘要及实际日志见[机器记录](evidence/m3_s4_task_publication_results_20261018.json)，身份对应与约束见[架构增量](../architecture/M3_Task发布结果与交付增量_20261018.md)。

发布回执与原响应分别通过实际 M1 算法上传、提交、回读；独立 Evidence、两条关联、逻辑操作结果及 Audit/Outbox 原子发布。实际 ToolCall 主键是新增发布步骤回执的 execution_id，既有只读结果主键语义保持。共享四次预算不重复登记伪造的旧 ToolCallAttempt，重试和交付不增加 HTTP。

当前 Task 原生许可与完整前置结果图仍是应用条件。交付使用自己的 Artifact 队列证明，重新核对原批准/预览、当前权限、真实 M1 字节和所有关联；最终成果包含实际 publication 服务回执。原补偿在存在已授权 PUT 时保留事实并进入待处理，不能将写入取消登记成 no_delivery 或外部已回滚。

## 验证

完整软件 **4,240 passed / 449 deselected / 0 skipped / 1 warning / 762.95s**，相对输入提交净增 43 项，无旧用例删除。原生 **45 passed / 9 deselected / 219.19s**，独立实际 HTTP **37 passed / 35.34s** 已终止通过；82 个独立原生/HTTP 用例属于软件排除范围，另外 367 项 integration/e2e 未运行，不作为通过。新增正常/取消原生专项 **2 passed / 29.02s** 及定向 110、68 项已包含在最终组中，不重复计数。各组保留既有 Starlette/anyio 弃用提示。

六个离线 wheel 的 **17** 个生产模块与工作区逐字节一致。Mypy **938** 源文件、Ruff、**1,185** 文件格式、20 源设计冻结、110 包锁、生成契约、严格 Word/原型/归档基线及 **1,575** 源文件密钥扫描均通过；公开 OpenAPI/TypeScript 和 uv/pnpm 锁原字节保持。实施计划只在顶部增加一个进展段，原字节与历史记录保持。

新增原生专项运行原 Task 和真实人工子流程，实际前置文件 Skill/Tool 的 M1 输出和 Evidence 进入正式发布，正常路径完成 Artifact 队列交付并由原控制记录 result_recorded；写入后取消路径保留实际外部/成果事实，原补偿拒绝伪造成功并进入 compensation_pending。每次保存父/子两条 History、实际 Task/Run/回执，严格 Replay 无新增 I/O。专项的测试模型/资金资格、SQL/IAM 身份/Blob 与投影持久化仍为明确端口。

## 失败与修复

首次组合测试的两个断言先后误用 Task.status 和 TaskDeliveredStep.step_key；分别改用真实业务字段及 receipt.step_key，生产链路已执行成功，未放宽核验。测试直接跨命名空间导入另一个 test 文件引起 Mypy 重复模块；将原服务 transport 端口移入独立 fixture，不增加或删除旧用例。

第一组反例 **3 failed / 29 passed / 230.06s**：两项把不存在的 CommandReceipt.payload 动态属性置空，没有改变映射回执；改为实际 result_code 并保持失败预期。另一项把额度耗尽误写成 transport unknown 异常；实际持久事实仍为未知、没有重发，修正断言为原预算拒绝。随后一次测试在该补丁整体校验失败后仍启动，加载了旧断言，结果 **9 failed / 30 passed / 320.01s**；保留该轮结果，最终统一复验当前代码。

原生首轮 **1 failed / 42.67s**：测试包装器误调不存在的 execute，修正为实际 execute_step 后两条原生路径通过。补偿守卫首轮两项因 TaskWorkflowInput 缺少必填关联/追踪 ID 未进入生产入口，补齐正常请求字段后复验。类型/格式问题按实际返回类型、枚举与显式端口修正，未更改检查规则。

严格基线首次在机器证据文件尚未创建时报告一条断链；先建立如实标注执行中的记录，完成后替换为终止日志和来源哈希，再复验基线。

## 遗留与下一步

已授权 PUT 的未知/取消有原生待处理围栏，但受控对账、人工解决及可审核恢复闭环仍须实现和验证；默认 publication Tool 继续关闭。完整 S4、M3-12 与最终 24 项尚未签署。真实主备、持久并发预算、计量/账单、完整 Fixture 和三轮评测、发布/灰度/回滚、实际部署/灾备及 S7 仍待完成，S8 单独授权。

[M2→M3 基线](../baseline/M2_M3_BASELINE_HANDOFF.md)保持：受验产品 `fd7bd4e`、内容接入 `e9304f5`、文档收口 `15c3df7` 与已验收标签及补齐资料均保留。CNY 总/日/轮/Task **500/100/30/1 元**不变，累计真实模型生成 **0**。未读取供应商密钥、未推送。Docker/PostgreSQL 复验及前端/预览后台继续暂停；本轮独立回环 HTTP/Temporal 测试不改变这些暂停决定。
