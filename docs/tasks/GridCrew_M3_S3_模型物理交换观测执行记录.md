# M3 S3 模型物理交换观测执行记录

日期：2026-10-22。输入提交 `37c986e0b300752469a256f0150bf6a5331f71c2`，分支 `codex/m3-limited-parallel-20261004`。本轮完成发送层实际尝试、耗时、协议结果、缺失用量和报告金额的观测接线，接续 M3-21；完整可观测性与 M3 各阶段合取门禁仍未通过。

## 修改文件与行为

- `packages/py/observability/src/gridcrew_observability/model.py`：固定提供方、结果和字段维度，使用真实 tracer／meter 采集物理交换。Token 未报告时单独计数、已知零保留零，金额保留来源状态／币种；观测不结算、不授予运行资格。
- `workers/agent/src/gridcrew_worker_agent/model_telemetry.py`：包装既有 `ModelTransport`，只委托一次原 `validate`／`exchange`。只观察一致的原请求／发送和规范化协议，返回原 CapturedModelExchange；取消、适配异常和观测失败保持原路径，原消息、响应字节及敏感异常文本不进入 Span。
- `workers/agent/src/gridcrew_worker_agent/factory.py`、`main.py`：明确绑定认知进程的现有 tracer／meter，经原 Sender／HTTP adapter 接入。显式旧工厂调用可不提供观测，Model Gateway 的权限、预算、发送与持久回执顺序保持。
- `packages/py/observability/src/gridcrew_observability/privacy.py`、`prometheus.py`：有限 Span 和日志事件过滤、私有模型样本解析。默认租户诊断排除全部新增模型汇总；没有开放 HTTP 选择参数、路由或新权限。
- 五份测试源覆盖真实内存 OTel、两家实际 HTTP 适配器的软件响应、原 Gateway 恢复／取消／拒绝、观测故障、精确启动接线、私有读取及原生 Task／Replay。详细路径和 SHA 见[机器证据](evidence/m3_s3_model_telemetry_20261022.json)。

两家响应的现有规范化结果费用为 unknown；本轮不能据观测样本释放预留或声明实际账单。协议候选 `received` 也不代表语义决定通过。尝试计数表示进入原传输方法，实际提供方接收、持久归档、最终费用和 Task 结果仍各查原事实。指标语义和有限名称见[运行手册](../runbooks/M3_MODEL_TELEMETRY.md)，名称依据锁定版本的[官方规则](https://github.com/open-telemetry/opentelemetry-collector-contrib/tree/v0.157.0/pkg/translator/prometheus#metric-name)核对。

本次没有新增依赖、迁移、队列、权限规则、模型调用前置例外或执行内核，未修改任何实际环境／凭据文件及 S0 原 20 份冻结来源，因此不新增 ADR。

## 实际验证

| 范围          | 结果与边界                                                                                                                                                |
| ------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 最终相关软件  | 469 项通过，0 skip／0 unexpected；观测、两家协议、认知／原 Sender、恢复与清理、模型资产及架构边界                                                         |
| 本机 Temporal | 四项通过：成功、原生重试、原生取消、取消期间来源拒绝；SDK RunActivity → Cognitive Activity → Model exchange 父子身份真实核对，原 Task History 严格 Replay |
| 历史兼容      | 五项旧场景严格 Replay 通过，覆盖八份原 History；保留三条已有转换／沙箱警告                                                                                |
| 类型与格式    | mypy 1257 源、全库 Ruff 及当前格式检查通过；精确数量和日志见机器证据                                                                                      |

两家 200／429／503／无效正文的测试真实调用现有 HttpModelTransport 编解码，网络为明确 MockTransport。原发送前拒绝不产生交换观测；实际发送后超时、取消及适配异常保留原未知事实。原调用恢复不增加 HTTP、Evidence、回执、Span 或尝试计数；观测启动、结束和指标适配故障也不会触发第二次发送。

原生验证实际使用本机 Temporal／SDK、Task Workflow、认知、计划／能力读取及交付代码，SQL、IAM、完整消息计量、模型响应、工具及存储仍为明确的软件端口。没有把本机 SDK 或 OTel 内存导出当成真实模型／账单／远程 Collector 的验收。

## 失败与修正

- 首轮定向 43 通过／2 失败：原 Worker 测试仍要求四个工厂参数，未包含新增服务端观测对象。补齐前四个原对象精确一致、第五个类型与无额外关键字的断言；未减少启动或健康检查。
- mypy 初轮发现指标点联合类型及有限结果文字类型未收窄；明确实际 NumberDataPoint 和 ExchangeOutcome 后通过。Ruff 的三处测试字符串行宽已修正，原失败日志保留。
- 权限核对确认现有诊断是租户范围，新增全进程模型汇总必须私有；因此默认解析排除这些指标，并新增混合样本反例验证。没有放宽权限或把费用／用量样本混入其他租户响应。

所有原命令、退出码、JUnit、源摘要和失败原件位于 `.tools/m3-model-telemetry-20261022/`。重复运行只作复验，最终 469 个软件用例、四个原生场景及五个历史场景分别计数。资料基线、秘密扫描、S0 及 diff 最终退出状态由机器证据记录。

## 遗留与下一步

完整 CLI 仍需可用的固定目标完整消息计量与受控运行资产，现有两家推理 Key 已就绪。首轮校准的设计／实施确认未收到明确答复，本轮未实现或启用例外。继续完成运行资产、真实主备／预算／费用、至少四候选 720 case-run、浏览器及 S6—S7 全量；预算拒绝与已确认账单指标仍需接入相应实际来源。

真实模型、账单、Docker、前端预览、真实 PostgreSQL／OIDC／S3、远程 Collector 与远程 CI 本轮均未运行；原预算、暂停范围及 S8 另行授权边界保持，M3 目标继续。
