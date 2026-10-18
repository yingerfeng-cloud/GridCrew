# GridCrew M3 S4 Task 发布预览与审批证据执行记录

日期：2026-10-18；输入 `2a1b3ca02062f52900bb3d8a248b5f22265a5ec9`；分支 `codex/m3-limited-parallel-20261004`。上一目标轮通过正式提交完成发布环境登记与计划声明，本轮继续完整 M3 目标，补齐实际 Task 预览生产和原审批来源消费。

## 实现与文件

新增 [预览契约](../../packages/py/contracts/src/gridcrew_contracts/task_publication_previews.py)、[当前来源检查](../../packages/py/persistence/src/gridcrew_persistence/publication_preview_checks.py)、[登记与发送事实](../../packages/py/persistence/src/gridcrew_persistence/task_publication_previews.py)、[M1 证据生产/读取](../../packages/py/persistence/src/gridcrew_persistence/publication_preview_evidence.py)、[原生证明](../../packages/py/temporal_workflows/src/gridcrew_temporal_workflows/publication_preview_execution.py)及 [Tool Activity](../../workers/tool/src/gridcrew_worker_tool/publication_preview_activities.py)。原 Task、Worker 装配、审批准备/轮次来源、共享 Tool 次数、Gateway 及公共 Evidence 保留类型/安全投影同步接入。测试覆盖软件边界、独立 HTTP 和实际 CLI Task。

登记的组织目标可服务候选创建时新建的隔离空间；每次 Intent/权限/数据范围仍绑定具体 Task 空间，服务按空间区分发布目标。此修复承接现有组织级装配，没有改 Release 范围规则。三个真实 M1 Artifact 分别保存原响应、目标身份与参数，再由独立 Evidence 和 active link 关联；可导出目标无端点/凭据引用。详见[架构增量](../architecture/M3_Task发布预览与审批证据增量_20261018.md)，逐文件与原始结果见[机器记录](evidence/m3_s4_task_publication_preview_20261018.json)。

## 验证

最终完整软件 **4,145 passed / 441 deselected / 0 skipped / 1 warning / 373.02s**，相对上轮净增 47 项。真实 Temporal CLI 回归 **42 passed / 9 deselected / 163.48s**；实际 HTTP **32 passed / 4.10s**，均通过。另有 367 项 integration/e2e 未执行，不能视为通过；上述软件排除数包含本轮实际执行的 74 个独立原生/HTTP 用例。定向 71 项、新增预览/原生反例与共享预算 66 项及修复后的 Worker 装配 23 项均通过，不与完整结果重复累加。各组保留既有 Starlette/anyio 弃用提示。

真实 Task 专项运行原 DigitalEmployeeTaskWorkflow：Tool 队列预览 → HTTP 回执 → 三次 M1 上传 → 独立 Evidence → 原受保护审批主题准备；随后在人工子流程启动前取消并严格 Replay，服务业务发布写入保持 0。最终证据保存复验 **1 passed / 7.72s**，与 42 项中的同一专项重复，不增加独立用例数；保留两次运行的实际 Task/Run/Release/准备身份及原始 History 摘要。初始资格/合成模型来源与资金、SQL/IAM 身份/Blob、补偿投影为替身，不能称为真实人类决定、正式写入或完整取消投影验收。原生身份及 History 受控引用见机器记录。

前端离线 **309 tests / 32 files / 12.56s**，typecheck/lint/build 通过；仅调整组织目标的客户端校验与相应检查。保留既有 JSDOM 和大 bundle 提示；未启动界面、预览后台或真实浏览器。Ruff、1,163 文件格式、Mypy 918 源文件检查通过；离线构建七个 wheel，其 22 个受影响生产模块与工作区逐字节对应。20 源设计冻结、110 包正式锁、OpenAPI/生成 TypeScript 字节、M2 验收标签及三份补齐资料保持；严格 Word/原型/归档资料检查与 1,549 源文件密钥扫描通过。逐文件摘要和原始日志引用见机器记录。

## 真实失败与修复

初始类型检查发现 Tool 队列常量与 SQL 夹具模型导入遗漏，兼容回归因此 **4 failed / 101 passed**，补齐导入。初始预览夹具只有 Registry 简单读取端口，缺真实 resolve_dependencies，首例失败；改为实际 RegistryService 及明确存储边界，原门禁保持。

反例首次 **1 failed / 8 passed**：收集者权限在 HTTP 后才被检查，实际 GET 已发生。将当前收集权限预检移到凭据/HTTP 之前及 dispatch 入口，复验通过；没有放宽“拒绝无发送”断言。类型/格式检查还发现夹具属性声明、可空范围、JSON object 取值和长行/导入问题，按实际类型修复。原始失败和复验日志保留。

完整回归首轮 **1 failed / 4,144 passed / 441 deselected / 379.57s**：旧 Worker 装配夹具未提供新增 publication_previews 字段。补齐真实装配形状并明确验证该 Activity 仅注册于 Tool 队列、共用原来源/环境和审批证据，定向 **23 passed / 1.02s**。原生证据保存还触发异步 Path 检查，改由后台线程写入，重新保留专项原生身份和 History；没有改变生产原生证明的条件。

## 遗留与下一步

继续正式 publication Tool 的执行器、当前已完成独立批准消费、lookup/PUT 发送与回执/成果应用，再接取消、未知对账、补偿与人工处理。默认写入能力仍关闭；有发送授权但丢失有效预览时保持待处理，不能盲重发。真实主备/并发预算/计量/账单、完整 Fixture 和三轮评测、发布/灰度/回滚、真实数据库/部署恢复、浏览器及 S7/24 项最终标准仍未完成，S8 另行授权。

[M2→M3 基线](../baseline/M2_M3_BASELINE_HANDOFF.md)的产品 `fd7bd4e`、内容接入 `e9304f5`、文档收口 `15c3df7`、验收标签和三份补齐资料保持。CNY 总/日/轮/Task **500/100/30/1 元**上限保持；本轮及累计真实模型生成 0，未读取供应商凭据、未推送。Docker/PostgreSQL 复验与前端/预览后台继续暂停，M3 目标保持活动。
