# GridCrew M3 S4 Task 审批等待与批准接续执行记录

日期：2026-10-18；输入 `4640ea0f1512f6d70c68e1231904289c0a649416`；分支 `codex/m3-limited-parallel-20261004`。承接上一轮人工指派，M3 目标继续活动。

## 修改与真实范围

原 Task 已接通实际主题准备、独立人工子流程等待、正向决定后的能力与交付调度。新增有界批准接续引用及当前原生 History/Describe 证明，原来源读取器核对决定/命令/回执、原模型/输入/Release/参数/风险及当前权限；模型请求和原计划保持不变。人工等待仅恢复精确剩余自动时长。能力/嵌套 Tool/整体交付各自检查批准输出限额，交付正文和 Evidence 保存同一引用，结果读取继续消费原已提交事实。新准备投影固定人工身份，旧准备重试缺省字段保持。

主要代码位于 contracts 的 task_agent/task_agent_approval_execution/task_delivery，temporal_workflows 的 task/task_agent/task_agent_execution/approved_agent_execution，以及 persistence 的 task_agent_approved_plans、来源/结果 readers 与 publishers。逐项语义和引用限额见[架构增量](../architecture/M3_Task审批等待与批准接续增量_20261018.md)。

原生联调运行实际 Task、原人工子流程、真实准备/轮次/来源/原生验证代码和严格 Replay；初始准备、认知和输出执行、SQL/IAM/对象存储为明确替身。独立 publication 限额测试的 origin/collector/assembler 也明确为替身。没有将合成输出作为真实模型或完整 Gateway/数据库验收。

## 验证与失败

定向 **152 passed / 51.55s**。全量软件 **3,771 passed / 380 deselected / 0 skipped / 323.08s**，新增 48 项；380 项 integration/e2e 中另行运行下述 11 项原生专项，其余 369 项未运行。保留一条既有 Starlette/AnyIO 弃用警告。Mypy **846 源**、Ruff/格式 **1,075 文件**通过；四个离线 wheel 与 17 个修改生产模块逐字节一致。OpenAPI/TypeScript 复现当前且无差异，110 包离线锁和冻结 20 源保持；Prettier、严格 Word/原型/归档/资料基线及 1,453 源密钥扫描通过。前端代码与浏览器本轮未运行。完整日志 SHA 见[机器记录](evidence/m3_s4_task_approval_continuation_20261018.json)。

SHA 固定缓存 CLI 的新原生联调 **7 passed / 21.71s**：高风险原 `request_approval` 计划获批后保持原标记、附条件批准、人工等待长于原模型期限、拒绝、撤权、取消，以及等待期间替换 Workflow Worker；所有父子 History 严格 Replay，断言无重复决定/回执或对象读取。既有原生专项 **4 passed / 9 deselected / 22.00s**，复验跨 Run/取消登记、早到补参取消与人工审批 Worker 替换。各用独立临时内存服务、UI 关闭，无下载、Docker 或项目数据库。

首次 SDK 原生联调失败，笼统异常未指出 History 阶段；补充有界阶段/异常类型诊断后定位为 pause.KeyError。保存的实际事件显示 SDK 缓存测试服务在 completed-event 字段指向 Started 事件，WorkflowTaskCompleted.started_event_id 为 0。保持正式核验拒绝此格式，改用已固定 CLI/server 原生格式验证通过；未跳过断言或使用 xfail。新增 SDK 传输替身反例分别覆盖伪造准入、重复/过量/过大 History、缺失/改绑父子和结果、时间、状态/队列及原生服务不可用。

源事实反例覆盖错 child/主题/计划/outcome、原输入被替代、风险与权限变化、授权结果或 completed 回执缺失、命令的组织/空间/有效期/主题/决定/条件不符，以及来源 I/O 后风险变化。输出限额在创建/上传 Artifact 前阻断。旧准备有指派和旧序列化缺省均验证不替换原事实。

开发中的类型检查曾发现可空原生 Run/主审批人、测试嵌套 payload 类型、错误的模块重导出引用和未类型化测试签名；按真实非空分支和所属模块修正。最初的测试原生替身对完整请求做 assertion 会使部分篡改案例提前失败；后续只对原决定/绑定断言，移除 AssertionError 作为成功拒绝依据，反例由实际读取器裁决后重跑通过。若干诊断路径/脚本名与现有目录不符的命令失败后，改用实际文件；日志保留，未据此更改生产适配器。

额外运行的 `--strict --check-git` 拒绝当前已批准的 `codex/m3-limited-parallel-20261004` 分支，因可选 `--check-git` 专门要求 main；保留该失败，按本阶段原有 `--strict` 完整复验 Word、原型、归档、任务权限、资料与链接，分支及输入提交由机器记录单独固定。未切换/重写分支、修改该检查器或改动 M2 历史。

## 遗留与下一步

继续取消时 pending Agent 审批轮次投影收口、退回后新认知、升级接手与接管，以及真实 preview/write/幂等/补偿。当前拒绝/退回/超时不执行原计划，返回介入错误；尚未形成退回后的完整循环。真实模型/计量/账单、公开运行创建就绪、三轮评测、发布/灰度/回滚、部署恢复和 S7/24 项最终标准仍待完成，S4/M3-15 未整项签署；S8 另行授权。

M2 产品、导入、收口提交/标签及验收资料保持[已补齐的交接对应](../baseline/M2_M3_BASELINE_HANDOFF.md)，M2 独立工作树与 Git 历史未改。Docker/PostgreSQL、前端与预览后台继续暂停，CNY 500/100/30/1 元预算保持。本轮未读实际凭据、请求供应商或推送；真实生成本轮及累计均为 0。
