# GridCrew M3 S4 Task 发布批准与持久发送执行记录

日期：2026-10-18；输入 `aaa7c7a48bc5e272cf491260551bcf4653a0f72e`；分支 `codex/m3-limited-parallel-20261004`。上一目标轮已完成并提交发布预览、M1 证据和审批准备，本轮继续正式 M3，接通批准来源及持久发送服务。

## 实现与文件

新增[发送/响应契约](../../packages/py/contracts/src/gridcrew_contracts/task_publication_dispatches.py)、[当前写入核验](../../packages/py/persistence/src/gridcrew_persistence/publication_write_checks.py)、[持久发送](../../packages/py/persistence/src/gridcrew_persistence/task_publication_dispatches.py)和[原生 Tool 队列围栏](../../packages/py/temporal_workflows/src/gridcrew_temporal_workflows/publication_write_execution.py)。原批准、步骤/交付来源、预览受保护 reader、共享预算、Gateway 观察端口及 Tool Worker 内部装配同步接通；测试覆盖当前事实变化、真实 HTTP、原 Task/人工子流程及 Replay。

当前批准重新核对原命令/决定、已完成回执和当前 Run；来源读取后刷新事实。PUT 前必须有真实查询的已保存“不存在”响应，同一原生尝试和当前批准；lookup/PUT 都消耗共享四次额度。有回执时直接读事实；额度耗尽时保留未知，不能盲重发。迟到物理响应保留，Task 应用仍需后续当前授权和成果证据。详见[架构增量](../architecture/M3_Task发布批准与持久发送增量_20261018.md)，逐文件和受控日志见[机器记录](evidence/m3_s4_task_publication_authority_20261018.json)。

## 验证

最终完整软件 **4,197 passed / 446 deselected / 0 skipped / 1 warning / 430.12s**，相对输入提交净增 52 项，无原用例删除。原生 **43 passed / 9 deselected / 207.68s**、实际 HTTP **36 passed / 12.68s** 已终止通过；79 个独立原生/HTTP 用例属于软件排除范围，另外 367 项 integration/e2e 未运行，不能作为通过。定向 49 项和兼容 83 项均通过，不与完整结果重复累加。六个 wheel 的 14 个受影响生产模块已与工作区逐字节核对；Mypy 927 源文件、Ruff、1,174 文件格式、20 源设计冻结、110 包锁、生成契约、严格 Word/原型/归档基线和 1,561 源文件密钥扫描通过。各组保留既有 Starlette/anyio 弃用提示。

真实 CLI 专项已运行原 Task、原人工子流程、completed 命令/决定、实际原生 Tool pending 证明、真实 HTTP 查询及一次 PUT，初次有效复验 **1 passed / 7.36s**，之后包含在最终 43 项中，不能重复计数。两次有效运行各保留原父/子两条 History 和实际 Task/Run/Release/批准/发送身份，严格 Replay 无新增 I/O；实际服务写入和回执均为 1，批准前均为 0。专项在写入 Task 回执/成果应用前终止，未伪造写入结果进入交付，也未将终止冒充补偿。

SQL、身份/角色数据、Blob、初始模型/资格/资金及前置 Skill 的结果证明为明确端口。生产装配的前置结果读取器为实际实现，专项仅验证本轮批准与发送，不能宣称完整 Skill→发布→成果、PostgreSQL 或真实模型门禁通过。未启动前端、预览后台、Docker 或数据库；没有供应商请求和真实模型生成。

## 失败与修复

批准旧回归首轮 20 项通过。新 SQL 组合夹具最初缺少批量 scalars、add_all，分别首例失败；补齐存储端口，保留生产核验。一次断言误用 Task 不存在的 status 字段，改为核对 Task 所有业务字段未被发送事实修改。

类型检查先发现响应联合类型推断、整数状态和枚举收窄，17 项错误按明确类型修正；测试层 SDK 端口导出/类型还有 5 项错误，按直接导入和显式替身修正。格式/静态检查的长行、未使用变量和正则字面值分别修正，未修改规则。

实际 HTTP 首轮 **1 failed / 33 passed / 9.29s**：IAM 身份撤销替身生成了非法空 actions 的 grant；改为合法空 grant 集合，使真实授权服务按无授权拒绝。复验 34 项通过。原生首轮 **1 failed / 27.12s**：测试 Activity 缺少 HumanApprovalInput 注解，SDK 解码为 dict；补齐类型后复验 1 项通过。完整 HTTP 命令曾误写不存在的测试路径，退出 4、未执行用例；更正路径后实际 36 项通过，原日志保留。

篡改反例一轮 **1 failed / 34 passed / 50.54s**：用例将原 JSON 媒体类型又设为 JSON，没有实际变更；改为相反的合法媒体类型并先断言字段确有变化，生产校验未放宽。

完整软件首轮 **65 failed / 4,132 passed / 446 deselected / 426.90s**，调用时未申请本地测试端口权限。逐条 XML 核对 63 个失败直接含回环 bind/test-server 的 Operation not permitted，另两个实际健康探针的 phase 已为 failed、未获得 ready。保留原日志/用例，不改生产代码、选择范围或断言，改用获授权的本地隔离测试权限后，同一 4,197 项全部通过，确认属于端口权限环境问题。两轮完整用例集合逐项核对，仅对原有三处函数的四个随机 UUID 参数字面值作明确归一，不隐藏排除或替换用例。Docker、PostgreSQL、前端和供应商模型仍未启动。

记录生成校验曾沿用中间格式文件数 1,172，与最终日志的 1,174 不符；按最终实际检查结果修正计数，原验证成功结果不变。

## 遗留与下一步

接通正式 Task publication 执行器、M1 原响应/结果和独立 Evidence、完整输出图/交付读取、取消/未知对账/补偿与人工处理后，再统一启用默认 publication Tool。当前只有内部发送服务完成，默认写入、完整 S4 与 M3-12/24 项签署仍未完成。真实主备、持久并发预算、计量/账单、完整 Fixture 和三轮评测、发布/灰度/回滚、部署/灾备与 S7 仍须完成；S8 另行授权。

[M2→M3 基线](../baseline/M2_M3_BASELINE_HANDOFF.md)的产品 `fd7bd4e`、内容接入 `e9304f5`、文档收口 `15c3df7`、验收标签及补齐资料保持。CNY 总/日/轮/Task **500/100/30/1 元**不变，累计真实模型生成 0；未读取供应商凭据、未推送。Docker/PostgreSQL 复验与前端/预览后台继续暂停，M3 目标保持活动。
