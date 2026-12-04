# M3 S3 模型协议回执解析执行记录

日期：2026-10-14；输入提交 `56f1837`。继续执行 M3，Docker 复验保持暂缓。本轮补实际 Gateway 所需的隔离协议解析基础，不签署真实调用或完整 S3 通过。

## 修改与边界

新增计划内第一方 `gridcrew-model-gateway` 包，当前仅依赖现有 contracts。实现百炼/方舟非流式 Chat HTTP 回包的有界解析：原始字节摘要、实际模型/完成标识与 HTTP 请求标识分开、单一 assistant 文本候选、供应商报告用量与未知费用。正文、模型及供应商标识不进入默认 repr。

重复键、非法 JSON/Unicode、超长/过深/过宽响应、截断、拒答、原生工具调用、非预期推理内容、非法/矛盾用量均不产生可执行候选。缺失计数保留未知，显式零保留零；缓存/推理是子集，不重复计入总 Token。文本候选仍需后续 Agent Schema 与语义校验。HTTP 错误保留可能已产生的用量，不能据此判断免费或安全重试。费用始终 unknown，公开或账户报价乘用量不能冒充实付账单。

原 S0 清单、冻结源与 Tool Gateway 采用回执保持。增加精确的第一方锁增量链：先核对原 S0→Tool 全量结构及原回执，再核对 Tool→Model 的唯一包/工作区边，仅允许 contracts 依赖；91 项外部 registry 记录逐项相同。新增预增量锁归档和本次摘要回执，禁止通过改当前摘要放行外部版本、哈希、锁头、未计划依赖或原链篡改。无需新增厂商 SDK、HTTP 依赖或服务。

协议依据已查阅[百炼官方 Chat 文档](https://help.aliyun.com/zh/model-studio/qwen-api-via-openai-chat-completions)、[火山官方完成响应类型](https://raw.githubusercontent.com/volcengine/volcengine-python-sdk/master/volcenginesdkarkruntime/types/chat/chat_completion.py)和[火山官方用量类型](https://raw.githubusercontent.com/volcengine/volcengine-python-sdk/master/volcenginesdkarkruntime/types/completion_usage.py)，查阅日期 2026-10-14。实现未安装或复制厂商 SDK。尚未编写/发送模型 HTTP 请求；未来发送器还须在读入时限制字节、设置获批非思考选项，并独立完成授权、预算、实际账户目标/价表和持久观察证明。

## 验证与失败

最终专项 72 passed：51 条协议边界和 21 条冻结保护。全后端软件回归 1533 passed，263 integration/e2e 未纳入，25.49 秒；使用锁定的本地 Temporal SDK 测试服务，未启动 Docker 或数据库。mypy 531 源文件、Ruff/533 文件格式、契约重现、S0 20 源冻结、严格基线、安全扫描通过。sdist→wheel 已离线构建，两个模块与源字节一致；frozen/offline 安装只新增这一第一方包，uv 依赖检查 106 项兼容。前端本轮未变更/未重跑。

原失败保留：首轮 mypy 的 usage_status 推断为 str，补显式 Literal 类型后通过；新增非法 Unicode 反例最初期望文本层错误，但公共 JSON 解码器提前拒绝，首轮最终回归为 1532 passed/1 failed，修正测试预期后 1533 passed。`python -m pip check` 因锁定环境未安装 pip 而失败，改用已有 uv 检查通过，没有安装 pip。Starlette 既有弃用提示保留；远程 CI 未运行。

日志保存在 `.tools/m3-model-wire-20261014/`，不入 Git；完整文件摘要见[机器记录](evidence/m3_s3_model_wire_20261014.json)。没有读取或修改实际私有凭据、`.env.m3` 或 Key；没有模型请求/费用、真实浏览器、评测、发布或部署。

## 遗留与下一步

这只是协议观察值，尚未接入持久回执观察证明、账单核验、ModelGateway.invoke、实际 Agent 决策与运行。账户目标/报价证明生产者、真实主备/并发预算、三轮完整评测和正式发布仍待完成。继续接入任务调用记录的只读界面，显示已有事实及未知语义；Docker 暂缓保持，24 项验收、500/100/30/1 元上限和 S8 另行授权保持。
