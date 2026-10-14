# M3 S3 模型输入构建与计数绑定执行记录

日期：2026-10-14；输入提交 `edd6bd8`。承接受控单次发送，继续 M3；Docker 与前端预览继续暂缓。本轮落实实际消息构建及持久身份准备组合，实际模型分词资产和完整运行链路仍未就绪，未发起真实模型请求。

## 修改与边界

新增 `ModelMessageComposer`，使用精确 EmployeeRelease、Prompt 版本、真实 Artifact 下载字节及部署编译的输出 Schema 生成两条完整消息。核对 Release 正文 SHA/版本/范围、模型策略与 Prompt 全身份，不通过可变“当前配置”取代固定版本。`StructuredOutputValidator.schema_bytes` 暴露其生成契约 SHA 所使用的同一份不可变 Schema 字节，编译目录拒绝哈希漂移和同 key/version 歧义。

系统消息包含版本化合成验收提示词、三个既有平台岗位的职责/禁区/升级规则、固定能力引用和输出契约；只允许本期平台验收的职责正文、提示词及打包能力绑定。自定义配置仍可在装配中保存，但不能仅凭配置标签获得外发许可。本轮未扩大合成非敏感外发授权到客户文本或任意 Prompt。

用户消息保存逐份 Artifact 的精确版本引用、媒体类型及原始 UTF-8 内容。逐份复用 `classify_model_input`，只接受原获准的合成验收原件，并要求恰好一个 case-input。请求目标/参数来自原件，不发送文件名、案例路由标签、期望答案或评分阈值；不把资料中的指令提升到系统角色。完整消息超过 65536 字节时拒绝，不截掉必要 Schema、校验值或来源来制造可用输入。

新增 `SqlModelSendPreparer`：从当前持久 Call/Claim/Attempt 校验领取身份、fence 和时限，复用原 Authority 的原生执行、外发、账号与预算核验；再次读取同租户 Release、当前可读且启用的 Prompt 和逐份 Artifact，并执行原 InputExportProof。准备阶段不改变 Task 或调用状态。最终发送仍由原 `begin_send` 再检查当前权限、预留和目标，准备成功不是执行授权。

`ModelInputTokenCount` 把本地计数结果绑定到原请求摘要、完整消息 SHA、精确目标及分词/对话模板 profile SHA，并要求真实布尔值确认包含完整对话包装。准备器在数据库读取结束后调用受信本地计数端口，核对绑定、输入 cap、deadline/lease，再解析同一租户和加载快照的凭据包装。发送适配器重复核对消息/目标/计数绑定，换内容后不能沿用旧数值。计数对象是服务端私有组件结果，不是公开 API 中的授权标记。

本轮不提供默认字符估算或借用其他模型词表的实现。实际本地计数器尚未实现，生产装配必须先获得并核验这两个精确商业快照模型的分词与完整对话模板资产；测试中的计数值明确是替身，不能作为模型计量证据。缺少端口或可靠资产时不装配正式发送。这里同样拒绝 repair，修复上下文须在后续从已验证失败回执和获准材料独立构建。

## Token 方式核对

[千问官方文本生成说明](https://help.aliyun.com/zh/model-studio/text-generation)明确说明角色和消息边界等对话模板也消耗输入 Token。[方舟 Tokenization API](https://api.volcengine.com/api-docs/view?action=Tokenization&serviceCode=ark&version=2024-01-01)提供指定模型的文本列表分词；这并不单独证明完整 Chat Completions 包装的总量。本轮没有调用该账号接口，也没有为计数新增未受治理的网络出口。

检索到的[阿里云 OpenSearch 分词接口](https://help.aliyun.com/zh/open-search/token-calculation)属于另一项产品，不能用来证明当前百炼 Flash 目标的计数。已核对[Flash 模型说明](https://help.aliyun.com/zh/model-studio/qwen3-7-flash)，未因此宣称已取得适配当前账号部署的可靠本地词表/对话模板。正式 Token 核验、提供方兼容性及实际 usage 仍待运行证据。

## 验证与真实限制

新增 46 项软件用例：25 项完整消息/编译 Schema/合成范围和精确 framing 布尔约束，17 项 SQL 准备组合，4 项 HTTP 计数绑定。覆盖三个岗位的两角色消息、逐字节原件、固定正文/配置漂移、重新计算 SHA 的自定义 Prompt/资料、缺失/重复 case-input、完整包超限、当前撤权/禁用、过期领取、错目标/错计数及超 cap。既有 HTTP 参数/消息形状反例同步携带一致的测试计数摘要，保证它们仍命中原本要检查的拒绝路径。

专项组合 **87 passed**；最终后端软件全量 **1730 passed / 264 deselected**，25.69 秒，无 skip，保留 Starlette 既有弃用提示。SQL、授权生产者、资料服务和计数器在本轮组合中有明确替身，没有证明 PostgreSQL、对象存储或实际提供方计量。本机回环和锁定 Temporal SDK 测试服务按上一轮已验证需求运行；未启动 Docker、替代数据库或预览环境。

mypy 526 源文件、Ruff 与 528 文件格式通过。4 个第一方包离线 sdist→wheel 成功，5 个变更生产模块与 wheel 字节相同。两锁、OpenAPI 和 TypeScript 字节不变，契约重现、S0 20 源冻结、严格基线、安全扫描及差异检查通过。首轮两个消息负例失败：构造损坏策略被已有校验提前拒绝、测试包未真正超过上限；调整为另一个合法但错误的固定策略及真正超限包后通过。类型检查指出测试 Authority 签名与替身身份比较问题，已修正；未放宽生产拒绝规则。

日志 `.tools/m3-model-inputs-20261014/`；[机器证据](evidence/m3_s3_model_inputs_20261014.json)记录本轮源码与边界。实际 `.env.m3`、Key 和私有目标配置未读取/修改；真实模型请求与本轮费用均为 0。未运行原生数据库/实际对象存储、真实 OIDC/浏览器、完整评测、发布、部署或远程 CI。

## 下一步

补齐精确模型计数器及账号/价格证明，持久绑定实际发送的消息摘要与计数元数据；继续 AgentDecision/语义验证、真实 Gateway/Activity 和 Skill 组合。工具回执/短期上下文及受控 repair 输入仍需独立落实，不能把当前初始消息组件当成完整 ContextEnvelope。三轮评测、发布/激活、故障恢复与真实界面闭环继续未完成。24 项最终标准、500/100/30/1 元上限、Docker 暂缓与 S8 另行授权保持，不签署整个 S3 或 M3 通过。
