# GridCrew M3 S4 Agent 审批取消与补偿收口执行记录

日期：2026-10-18；输入 `3bd763d0279a5d27927a19edc00d341282586382`；分支 `codex/m3-limited-parallel-20261004`。上一轮已提交原 Task 审批等待与批准接续，属于实际进展；M3 目标继续活动。

## 修改与真实范围

原 Task 补偿事务增加拥有的 Agent 审批收口：实际原生补偿 Activity、父 History 与精确取消的人工子流程证明先行，随后关闭没有决定的 pending 轮次并原子记录操作、审计和 Outbox。Agent 开单与收口共享 Task 锁；已有正向/负向决定及 completed 回执保持，撤权不抹去负面取消事实。缺证明、资料引用/物理 Run 不符、原子事实缺失或超量均拒绝，进入原受控补偿等待/重试。

主要修改包括 contracts 的取消事实契约、application 的原生端口、temporal_workflows 的取消证明器、persistence 的取消收口/原补偿/开单锁，以及工具 Worker 默认工厂；测试扩展原 Task 原生探针和明确 SQL 边界。详细语义见[架构增量](../architecture/M3_Agent审批取消与补偿收口增量_20261018.md)，逐源/日志/构建摘要见[机器记录](evidence/m3_s4_approval_cancellation_20261018.json)。

原生验证实际运行 Task/人工 Workflow、Worker 适配器、原上下文与补偿存储、取消写入和实际 SDK 原生证明。SQL/IAM/blob、初始准备/认知/输出、执行投影适配器及新增恢复命令的 IAM/持久化为明确替身；没有将其作为原生数据库、真实模型、完整 Gateway 或部署验收。

## 验证与失败

最终定向 **203 passed / 35.17s**，含原审批轮次与 Task 控制兼容。最终全量软件 **3,838 passed / 381 deselected / 0 skipped / 326.91s**，新增 67 项；另行验证 12 类原生场景，其他 369 项 integration/e2e 未运行。保留一条既有 Starlette/AnyIO 弃用警告。Mypy **853 源**、Ruff/格式通过，五个离线 wheel 与七个修改生产模块逐字节一致；OpenAPI/TypeScript 复现无差异，110 包离线锁和冻结 20 源保持。Prettier、严格 Word/原型/归档/资料基线及 1,463 源密钥扫描通过；日志 SHA 详见机器记录。前端/浏览器本轮未运行。

原生专项 **12 passed / 9 deselected / 42.98s**，含八项实际 Task 和四项既有原生跨 Run/审批兼容；最终扩充 Replay 对操作/Audit/Outbox/补偿回执的无重复断言后，再复验实际 Task 文件 **8 passed / 23.42s**。首次原生证明不可用时，实际 Task 保持 compensation_pending，审批仍 pending、无已完成补偿；原恢复 Update 触发后重新核验真实证明并收口为取消，最后父子严格 Replay。该案例的恢复命令 IAM/持久化是明确替身，不作为真实恢复权限证明。

提交前复核再补齐取消审计主体与登记帧执行 UUID 的确切绑定，拒绝 Task manifest 执行身份漂移；停用原身份仍可记录真实负面取消。新增反例后重新跑完整软件与定向检查，并复验受影响的实际取消/恢复 **2 passed / 6 deselected / 4.44s**；上述最终软件统计包含此补查。前一版 3,837 项日志保留，未用它代替新源码的回归。

首次单元/原生测试暴露 SQL 测试边界尚未承接新 Run、空补参、无交付 Evidence/TaskDeliverable 查询；按实际原存储补齐这些边界，未改生产读取器来绕过查询。范围变化由真实主题读取器抛 InvalidMutation，测试最初遗漏此拒绝类型，已补上；原生替身只对原 Task 输入断言，绑定不匹配返回明确原生拒绝，未将 AssertionError 当作验证成功。最初恢复回执替身缺少必需字符串 result_code，随后误传 None，均真实失败；按原契约修正后取消/恢复两项通过。类型检查也发现嵌套 payload 和所属模块重导出问题，已按实际类型/定义修复。原日志保留。

最终 lint 要求消除无界 sleep 观察，原生阶段观察改为固定查询预算并保留 8 秒总限及失败断言。测试的共享锁检查只证明实际 SQL 语句，真实并发隔离、未知提交和故障恢复仍须 PostgreSQL 实证。

## 遗留与下一步

继续退回后新认知、升级接手和受控接管；批准后真实 Gateway 结果及 preview/write、幂等与补偿仍待接通和验证。真实模型主备/费用与账单、公开评测就绪、三轮评分、发布/灰度/回滚、数据库/部署恢复、S7 和全部 24 项最终标准仍未完成；S8 另行授权。

M2 产品、内容接入、收口及验收资料保持[原交接对应](../baseline/M2_M3_BASELINE_HANDOFF.md)，M2 工作树/历史/标签未改。冻结 20 源、既有锁和 CNY 500/100/30/1 元预算保持；Docker/PostgreSQL、前端/预览后台继续暂停。本轮未读实际凭据、调用供应商或推送；真实生成本轮及累计均为 0。
