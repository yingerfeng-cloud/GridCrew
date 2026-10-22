# M3 有界模型校准入口

2026-10-22：用户已批准校准仅设计与实现，保持关闭。依据为 [ADR-013](../architecture/adr/ADR-013-m3-bounded-model-calibration.md)及[校准提案](../tasks/GridCrew_M3_S3_首轮模型校准与计量来源澄清提案.md)。随后单独批准的 147 项数据库／基础初始化、单 API 真实登录及[七项采集／关联资产登记](../tasks/GridCrew_M3_S3_采集权限与校准关联资产登记执行记录.md)已完成；真实模型／校准、应用 Worker 和前端仍关闭，本文件不构成模型运行授权。

## 已实现的入口

后续[校准运行包入口](M3_CALIBRATION_PACKAGE.md)已补齐默认离线准备、真实前置只读核对和显式单进程装配。[独立执行身份已获准实际登记](../tasks/GridCrew_M3_S3_独立执行身份真实登记与权限核验执行记录.md)，最新预检仅缺原资金登记／单一来源，未读取模型 Key 或运行校准；当前 253 项相关软件及准备阶段 6 项临时本机 Temporal 软件通过不构成实际运行授权。

受信任进程可通过 `gridcrew_worker_agent.model_calibration.calibration_runtime` 组合独立诊断 Worker，再使用其 `worker`／`launch` 方法。普通 Agent Worker 主入口没有注册校准 Workflow。`CalibrationSwitch` 默认关闭；必须同时匹配明确运行包的 run ID、完整 plan checksum 和有效期，才允许构造运行组件或登记 Task。仓库内的批准文字不能替代运行时 IAM 或运行包授权。

组合函数只接受显式依赖，不读取环境文件、不加载凭据文件、不修改普通 `calls_enabled`。配置绑定复用租户绑定、自动生成 binding ID 的 `ModelTargetInventory`，不能手填旧 ID 来借用轮换后的快照；密钥只由网关的传输校验与实际发送代码取值，不进入清单、摘要、日志或 History。现有 `.env.m3` 和其中两家 Key 保持原状。

每份 Plan 最多两个真实 Task，关联当前有权读取的既有 Release；关联不会签发员工执行、评测或发布资格。每 Task 固定一个已批准北京目标，最多四个仓库探针，共最多八次物理请求。完整 messages JSON 不超过 512 UTF-8 字节，输出预算 64 Token；百炼实际请求参数预留原十 Token 超量余量。仅发送固定合成文本，不接收任意消息、文件、工具、搜索、缓存创建或流式参数。

## 资金、来源与恢复

登记事务复用 `m3-acceptance-v1` 原资金池、总／日账户和 Task 账户，并建立本清单上限 2 元的 round。两个 Task 及每 Task 1 元预留一起提交；任何拒绝使事务回滚。没有新资金池。冻结公开参考价原件仅提供诊断估算，8000 是诊断停止阈值，512 字节不能当作 Token 计数。

每次发送依次完成当前主体／组织／空间／真实 Release 所有者权限检查、固定输入私有归档及回读、原生父清单与 Task 的 query／describe／pending attempt 核验、原预算日与原占款核验，然后在同一事务中登记发送事实。Model Gateway 只在提交成功后发出一次请求；HTTP 与探针 Activity 均不自动重试或切备。commit 回执丢失、Worker 中止或超时按未知处理，不能重发原探针。

原输入、实际模型／请求标识／usage／时间和响应原字节分别保存到受保护对象与 Evidence。Evidence 保持未核验，实际费用保持未知；推理回执不能结算或释放占款。迟到观察另存 Evidence，保留首次回执及首次停止事实。请求方撤权后，已有发送仍可由具有当前权限的原独立采集服务留存；这不恢复执行资格。

父／子取消停止后续探针，生命周期和投影只来自原生 Temporal。未开始的 Task、原启动意图和未结占款保留可核对事实；重新运行 launcher 不能重置已存在的清单或复用已关闭的 Workflow ID。

## 当前严格停止点

生产解码器尚无两个日期模型的完整聊天封装解释资产，因此即使 HTTP、实际模型和 usage 正常，也会记录 `framing_unverified` 并停止本清单。不会为了凑八次请求自动继续。原生次数上限测试中的八次观察是明确注入的软件夹具，不能当成真实模型回执或完整计量证据。

普通 `ModelInputTokenCount` 仍要求真实完整聊天计量，未接受校准对象，也没有填入假的 `includes_chat_framing=True`。校准没有 Agent 决策、Skill／Tool、员工发布或评测评分出口。

## 运行前还需完成

原采集服务 v1、原组织内当前读取及 M2 关联 Release `4ab2bf3f-7650-47de-ad36-30c617a33cd4` 已真实登记／核对。具体私有清单 `.tools/m3-api-assets-20261022/calibration-prerequisites.json` 固定原来源和实际引用，只是前置资产清单，不是 CalibrationPlan。不得把它当作三轮评测／M3 发布资格，也不得用原采集 Principal 同时填写 executor；三个 Principal 必须不同。独立真实执行服务、唯一原资金来源和具体运行包仍须落实，不能以占位值使严格 Plan 通过。

[独立执行准备入口](M3_EXECUTOR_PREPARATION.md)已固定后续原组织内四项权限和确切 clientId，并真实查询到该客户端尚不存在，原资金 GET 仍为 404。它只准备／观察，不创建身份或登记资金，也没有真实执行 Principal。继续受控登记实现和来源核对后，才能装配可运行的具体校准包。

迁移 `0052_m3_model_calibration` 及新增两个数据库集成用例，已在单独获准的 147 项 PostgreSQL 复验中通过，原持久基础库也已迁移到 0052；来源见上述执行记录。真实模型、完整运行时 IAM／存储／原预算和未知／重启闭环仍待验证，不能把数据库通过当作校准已执行。

下一步先补齐、核对具体运行包：独立环境资源、实际当前身份／范围、原资金池、受保护对象存储、固定目标和凭据快照引用、清单 checksum、期限及取证读取方式。实际运行须取得相应范围授权。完整聊天计量、账户来源、真实主备、账单、720 case-run 与 S6—S7 门禁仍须继续完成；S8 另行授权。
