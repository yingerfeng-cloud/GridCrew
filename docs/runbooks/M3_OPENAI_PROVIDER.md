# M3 OpenAI 服务商接入

2026-10-29；最初以 `00451e9` 归档目录实施，审查版已采用到正式源码，默认关闭。原运行包尚未切换，未发起 OpenAI 模型或账户请求；源码接入不等于真实接入验收。

本增量复用现有 Model Gateway、httpx、唯一预算账本和 Temporal；不新增依赖或执行内核。用户已选择复用 `env:OPENAI_API_KEY`。它只从运行进程环境解析，不写入 `.env.m3`，不读取开发助手账户；旧主备目标、价格文件及已保存历史保持原字节。

候选目标 `openai.global.terra61.v1` 固定 `gpt-6.1-terra`、`https://api.openai.com/v1`、文本非流式 Chat Completions、`reasoning_effort=low`、`store=false`、`service_tier=default`。仅调用 JSON 文本模式，继续服务端同一Schema及语义校验、最多一次修复和原调用上限；不启用提供方工具。输出2000 Token包含可见输出和推理。`region=global`是此软件目标标识，不承诺北京区域处理或账户数据驻留。

仅显式选择 `GRIDCREW_M3_PRIMARY_PROVIDER=openai` 并配置 `GRIDCREW_M3_OPENAI_PRICE_VERSION=openai-terra61-usd-budget-20261029-v1` 后使用新目标；默认仍为百炼／方舟，`calls_enabled`默认关闭。备用继续为固定方舟。Key存在、软件选择和参考价格均不证明账户权限或运行就绪。

官方普通在线文本价为USD输入1、输出5／百万Token；官方缓存读取0.05、30分钟写入1.25。新不可变快照保留USD原价，以固定8 CNY/USD作为**测试预算保守假设**折为输入8、输出40，明确不是官方汇率、人民币报价或账单。估算、测试核算与官方actual账单继续分列；USD原始账单对账仍未实现，不得将USD数直接填入原CNY账单契约。

缓存请求固定 `prompt_cache_options={mode:explicit,ttl:30m}`且无显式breakpoint，按官方契约避免缓存写入。响应若出现非零或非法`cache_write_tokens`，或非default服务等级，归一usage保持未知，阻断候选并保留原占款；不会按普通价释放这笔未知费用。推理正文、原生tool调用、拒绝、截断、缺usage和目标不符继续按原规则保留失败／未知，不能执行动作。

最大8000输入、2000输出、6次调用的Task预留为0.864元，但60案例／轮51.84元超过原30元门槛。新OpenAI目标的可选择策略因此必须显式指定`max_model_calls=3`（超过3被服务端拒绝）；最大预留0.432元／Task、25.92元／60案例轮、77.76元／三轮，仍须扣除既有资金占用后核验真实余额。旧策略默认6次及其保存字节保持，预算500／100／30／1与输入／输出Token上限保持。该软件准备不登记、冻结或激活实际策略；运行中3次不足就真实失败，不能减少原60案例、必需切片或三轮覆盖。完整720 case-run的同口径最大预留为311.04元，不能把多轮合计当成同日100元内；仍由原共享账本逐次检查已有占用、日界及总余额。ADR-014仍采用前置估算后核验usage，超限响应可能已发生费用；上述数字是冻结上限下的测试预留，不是官方实际账单的绝对保证。

尚未完成的集成条件：

- 原File10运行包继续使用原源码；须为已采用的新源码建立完整来源包、候选及策略版本，重算源清单／评分代码摘要并按既有规则登记，不能修改旧Run或伪称旧来源覆盖新代码。
- `0086_m3_openai_provider`已通过 18 项独立 PostgreSQL 验证：0085 升降级、精确目标／报价图、不可变事实及有 OpenAI 历史禁止降级。首次 15 项通过、3 项因共享夹具重复创建全局资金池失败；复用同一合成上下文后仅复验原 3 项通过，生产约束未改。原应用库仍为 0085，未应用该迁移。其他来源固定／Suite 触发器仍须在最终候选来源摘要确定后核对。
- 启动进程须显式继承已授权的`OPENAI_API_KEY`；未复制凭据。新完整运行包、账户访问Evidence、同一Inventory绑定和原始回执尚未生成。旧64输出Token的诊断上限保持，low推理可能耗尽该上限；真实拒绝／截断应保留，不能临时增大Token上限。
- OpenAI自动故障切换仍为保守关闭：现有`rejection.py`只明确分类百炼未受理限流。认证、一般429／5xx或未知响应不推定未受理，不自动重发；OpenAI主备故障实证仍待独立完成。
- OpenAI 真实模型、原生 Temporal／恢复、浏览器、三轮及 M3 整体验收尚未验证；软件 HTTP 用例仅使用明确的内存 transport double。

## 本次软件与数据库验证

主目录 602 项相关 Python 回归、1710 文件严格 mypy、22 个改动 Python 文件的 Ruff／格式检查通过。OpenAPI 和 TypeScript 契约已重新生成并复现，Web／contracts 类型检查和 2 项契约测试通过；使用锁定的 Node 24.18.0、pnpm 11.17.0。首次前端校验被全局工具版本不符拒绝，改用既有锁定工具后通过，未改锁或安装依赖。

数据库测试只访问自有独立 PostgreSQL 中本次唯一新测试库；没有连接原应用库或其他旧测试库，没有启停容器或修改网络／卷。本次新库和测试账号已精确清理，既有 Docker 资源均保持。完整图正例使用合成 SQL 夹具，不是实际模型调用。原 15 项结果和 3 项复验分别留存；[证据索引](../tasks/evidence/m3_openai_provider_20261029.json)记录来源、结果和清理状态。此次没有新 OpenAI 策略、候选、账号访问回执或模型发送。

依据：[Terra模型与价格](https://developers.openai.com/api/docs/models/gpt-6.1-terra)、[Chat Completions参数](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create)、[缓存模式与无断点行为](https://developers.openai.com/api/docs/guides/prompt-caching)、[GPT-6参数迁移](https://developers.openai.com/api/docs/guides/latest-model)。本次只请求这些公开文档，不请求OpenAI数据面。
