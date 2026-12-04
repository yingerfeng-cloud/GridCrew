# M3 Worker 采集身份引用

2026-10-22 的[实际登记](../tasks/GridCrew_M3_S3_采集权限与校准关联资产登记执行记录.md)已完成原服务的四项组织读取及 M2 关联资产。私有 `.tools/m3-api-assets-20261022/worker-collectors.json` 真实引用原 ServiceIdentity `73007709-baa4-590f-9687-b37da9b591d2` v1，三用途原解析器／绑定经真实 PostgreSQL 核验。新增权限不提供模型外发、资金或执行操作资格；完整 Worker 没有启动，后续具体运行包与独立执行身份继续准备。

服务配置 `GRIDCREW_WORKER_COLLECTORS_PATH` 可明确指向 M3 Worker 的私有身份引用 JSON。它属于平台服务配置，和两家模型 Key 的 `.env.m3` 分开。仅在 `GRIDCREW_RUNTIME_PROFILE=m3` 时读取；没有路径时保持已有显式绑定方式。

## 清单内容

根对象使用 `schema_version: 1`，`collectors` 为引用数组。每项必须有：

- `purpose`：`model`、`capability` 或 `delivery`，表示采集用途。
- `tenant_id`：实际租户 ID。
- `service_identity_id`：现有 IAM 中实际服务身份的 ID，区别于其 Principal ID。
- `version`：该 ServiceIdentity 的当前确切版本，正整数。

清单不接受权限、密码、API Key、Token 或 credential_ref。用现有 IAM 记录填写，不生成随机身份或占位 UUID。所有引用需要本人所有、0600 的普通 JSON 文件，最多 65536 字节及 128 项；不接受符号链接或多硬链接。引用不存在、版本变化、主体类型不符，或服务／主体／租户／成员资格停用时拒绝。

## 启动核验

Agent 需要 model 引用；Tool 需要 model 和 capability；Artifact 需要 model、capability 和 delivery。可以按现有绑定明确共用身份；不得根据名称或用途自动授予权限。每种用途的查询 Principal ID 必须与已装配绑定一致。

文件格式错误在日志／数据库／远端初始化前拒绝。数据库核验错误在 Temporal 连接和对象存储构造／建桶前拒绝，已创建引擎与可观测性资源退出时释放。Agent 使用预构造认知对象时，如要启用此清单还必须提供可核对的明确 `CognitiveBindings`。

当前校验不是外部服务登录，也不会读取 ServiceIdentity 的凭据。它只用于受控服务器装配，不能代替逐资源 IAM、原生 Task、预算、审批或 Gateway。身份在检查后变化仍由实际操作的当前授权检查处理，启动通过不授予业务资格。

默认 CLI 的完整计量／实现／身份资产装配仍待完成，不能只设置此路径就启动完整 M3。真实数据库应用配置须使用实际环境；原实现轮没有创建运行清单，后续真实清单见上述登记记录，没有修改 `.env`／`.env.m3`。原软件验证见[执行记录](../tasks/GridCrew_M3_S4_Worker采集身份引用执行记录.md)。
