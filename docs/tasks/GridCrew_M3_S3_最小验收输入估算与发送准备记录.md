# M3 S3 最小验收输入估算与发送准备

日期：2026-10-24。起点 `e8b76a6f69b2677d5b4d1eed5bcdaed0cbf62003`，分支 `codex/m3-limited-parallel-20261004`。性质：默认关闭的软件准备；[ADR-014](../architecture/adr/ADR-014-m3-usage-based-acceptance.md)仍 Proposed，当前正式计量规则和运行权限不变。

## 实际实现

新增私有 `ModelInputTokenEstimate`、`EstimatedModelInputBinding` 和 `PreparedEstimatedModelExchange`。估算明确为 `estimated`／`chat_framing=unverified`，没有 `input_token_upper_bound` 或 `includes_chat_framing=True`。独立估算绑定使用 `input_estimate_checksum`，不能占用旧计数证明字段。

新增版本化的纯本地估算器，绑定原 request、精确目标、完整 messages、实际请求体及实现摘要。当前公式为完整请求 UTF-8 字节数除以 3 向上取整，再加 512 和每条消息 24 的余量。**这只是工程估算，不是供应商 Token 上界或隐藏封装保证**；未来必须先核验真实 usage 才接纳模型决定。原本过大的估算保留原值，编码准入拒绝，不截成 8000。

复用原文本请求编码及同一 `HttpModelTransport`，新增显式 `estimated_inputs_enabled=False` 分支。关闭时在读凭据和网络前拒绝；只有实际布尔 True、正确新类型、重新计算一致的估算，以及与真实 send 的 tenant／call／attempt／fence／请求／messages／payload 摘要完全一致的新输入绑定才能进入适配器。旧绑定和缺绑定均拒绝，估算不能冒充旧完整计数。

新分支保持原固定两家北京目标、纯文本、关闭思考、非流式、输出余量、单次 POST、无隐式重试／重定向／环境代理及原响应边界；方舟的新编码显式固定普通服务档。旧完整计数分支的有效请求字节保持原样，开启一个适配器选项也不会自动把旧请求改编码。

主要文件：`contracts/model_input_estimates.py`、`model_gateway/input_estimates.py`、原 `http_transport.py` 及新测试。未新增外部依赖、迁移、公开 API 或配置字段。

## 验证

同一最终软件来源 `b441c100e9af31940300e48f0d4e9f33235725eb72a28d9102da9c4170a700b2` 的 Gateway 全包、原发送／输入／准备读取和架构相关 **431 项唯一用例通过**，0 failed／0 skipped／0 unexpected。所有 HTTP 正向均为明确的进程内 MockTransport，不是供应商回执；完整 JSON／JUnit 与实际进程终态一致。

全库 mypy 1490 个源文件、Ruff、1915 文件格式、生成契约重现、原 20 份 S0 冻结来源、严格基线／原型／归档及密钥检查通过。机器结果和逐文件摘要见[验证索引](evidence/m3_s3_acceptance_input_estimates_20261024.json)，私有结果在既有验证目录 `acceptance-estimate-final-*`。前轮 123 项／514 条结果不与本轮累加。

开发中四个新正向 HTTP 测试首次因 Mock Response 提前消费正文而失败，改为真实流接口的 ByteStream，生产的原始流边界未放宽。单文件类型检查无法解析部分 editable 工作区导入，改用项目既有完整 mypy 入口后通过；一处测试字符串全角逗号的 lint 错误也已修正。早期结果和工具终态保留，不累加中间通过数。

## 当前停点与下一步

正式 Worker 工厂仍以默认 `HttpModelTransport()` 创建适配器，没有开启新参数；输入准备、归档、历史读取、账本测试费用收口、真实 usage 总量闸门和评测／发布尚未接通新模式。因此不能据此启动真实模型或声明最小方案已完成。

下一步补齐同一正式准备／回执链和原账本的集成，继续默认关闭准备；真正激活与真实验收仍等待原一次合并确认，不重复提出问题。原 500／100／30／1 元、旧占款、真实配置和 S0 冻结原件保持。本轮真实模型、原库、Docker、应用 Worker 和前端启动均为零，M3 仍为 S5 实施中。
