# M3 S3 受控模型发送执行记录

日期：2026-10-14；输入提交 `b25e868`。用户明确暂不需要运行前端，继续原计划 M3；独立预览配置暂存，Docker 复验继续暂缓。本轮交付单次 HTTP 发送适配器及其持久发送/观察编排，尚未装配正式 Activity 或发起真实模型请求。

## 修改与行为

新增私有 `PreparedModelExchange`、`CapturedModelExchange` 和共享 `ModelAttemptClaim`；凭据、消息和响应正文不进入对象 repr。原持久化模块继续显式导出同一 Claim 类型，既有调用无需更换身份。它们不是公开 API 请求体或执行授权。

新增 `JournaledModelSender`，顺序为受信输入准备、传输预校验、发送登记事务提交、单次 HTTP、独立 Evidence 保存、回执追加。沿现有 Journal 增加 `begin_send`，返回已提交的不可变发送快照；保留原 `mark_sending` 布尔接口。准备的目标必须与发送时重新核验的账号、端点、模型、报价版本和凭据绑定 descriptor 完全相同，漂移在任何发送事实写入前拒绝。领取失效不进入网络，预算/实际执行/输入外发核验仍由原 Authority 执行。

新增 `HttpModelTransport`，只允许获批的北京千问 Flash / 方舟 Lite 精确目标和端点，按协议生成文本 Chat Completions 请求。消息角色/字段/JSON/大小有界，不接受请求者附加 tools、媒体对象、模型或任意 HTTP 参数。输入准备端口必须提供固定模型完整消息及协议开销的 Token 上界；目前这个受信生产者尚未实现，不能把测试给定的数值当成真实计数或外发批准。

发送关闭思考、流式输出、自动重试、重定向和环境代理；连接上限 5 秒，总交换最多 60 秒且受原始 deadline 限制。只使用 `max_completion_tokens`，不同时发送 `max_tokens`。按[千问官方接口说明](https://help.aliyun.com/en/model-studio/qwen-api-via-openai-chat-completions)，实际输出可能较参数多最多 10 Token，因此千问请求参数扣除 10，保持原预算预留覆盖这部分余量。方舟使用[官方 Chat API](https://docs.volcengine.com/docs/ark/chat-api?lang=zh)的关闭思考和总输出参数；两家具体账号适用性仍须真实核验。

原始响应最多 262144 字节，按流读取并关闭；不自动解压不受控内容，不把截断/超量/压缩或中断响应当作完整模型结果。完整 HTTP 错误和重定向作为实际响应保存，均不发第二次请求。断连、总超时、响应拒绝进入 unknown；取消后仍尝试保存未知观察及回执，然后保持取消信号。适配器意外异常先记录 process_interrupted，再返回不含正文和凭据的错误。证据保存失败不产生成功回执，已提交发送登记仍阻止再次发送。进程硬退出或再次取消可能打断本地记录，原 sending 事实保留，须由后续对账处理，不推断免费或未发送。

凭据库存增加启用开关、租户、目标及本次加载绑定 ID 一致后才能调用的私有解析方法，返回隐藏值的 SecretStr；不在这里读取文件、探测账号或散列密钥。实际 `.env.m3` 和 Key 本轮未读取、修改或开启。

## 依赖与冻结

Model Gateway 增加对已锁定 `httpx==0.28.1` 的直接依赖，以落实超时、TLS、有界响应和无重试传输；没有新第三方包或版本升级。离线 lock 解析与 frozen 安装通过，只重建该第一方包。保存旧锁归档及[精确增量](evidence/m3_s3_model_transport_lock_extension_20261014.json)，冻结校验器仅接受这一条固定依赖及其元数据；全部其他第一方记录、第三方版本/来源/文件哈希须完全一致。旧 Tool Gateway / codec 增量及原 S0 源冻结链保持可校验。前端锁、生成 OpenAPI 和 TypeScript 正文均不变。

## 验证与限制

新增 51 项软件用例：31 项实际 httpx 适配器配显式进程内传输替身，10 项发送编排，6 项凭据绑定，2 项 Journal 快照/目标漂移，2 项锁增量反例。覆盖两家参数/输出余量、定时结束真实挂起协程、完整及中断响应、错误/重定向单次请求、取消信号、发送前拒绝、Evidence 失败及同 Claim 不重发。SQL、权限生产者和存储的既有组合仍有明确替身；这些检查不是实际提供方、PostgreSQL 或 S3 证据。

首轮全量为 1662 passed / 20 failed / 264 deselected：失败来自沙箱禁止本机监听及已锁定 Temporal SDK 测试服务启动，未修改用例来排除失败。取得运行权限后 1682 passed；补充总 deadline 与响应中断用例后最终 **1684 passed / 264 deselected**，25.87 秒；无 skip，保留 Starlette 既有弃用提示。本轮未调用 Docker。集成/e2e 排除项尚未验证，不能据此签署原生运行门禁。

mypy 检查 apps/packages/workers/tests/scripts 共 521 源文件通过，Ruff 和 523 文件格式检查通过；5 个第一方包离线 sdist→wheel 成功，6 个变更模块与 wheel 内容逐字节相同，wheel 中包含精确 HTTP 依赖。OpenAPI/TypeScript 契约重现、S0 20 源冻结、严格基线、安全扫描与差异检查通过。初次局部类型检查的导入范围和测试变量复用、长行问题已修正；失败输出保留。

日志：`.tools/m3-model-sending-20261014/`；机器索引见[本轮证据](evidence/m3_s3_governed_sending_20261014.json)。本轮未新启动或修改前端；按用户暂不预览的决定，已向此前自己启动的 Vite 会话发送中断并确认 `5173` 不再监听。未启动数据库/对象存储、真实账号请求、评测、发布、部署或远程 CI。本轮模型真实请求和费用均为 0。

## 下一步

实现受控输入构建、固定模型的实际 Token 计数与输出契约提示，补账号访问/价格证明生产者后再组合正式 Gateway/Activity。Agent 语义批准和实际账单仍需独立证据，不能将当前传输层候选直接变为 completed 或可执行决策。继续完成 Agent/Skill、真实三轮评测、发布/激活及恢复闭环。Docker 暂缓、24 项最终标准、500/100/30/1 元预算及 S8 另行授权保持；本轮不签署完整 S3 或 M3 通过。
