# M3 OpenAI 服务商接入

2026-10-30 当前：File12 N04 已通过原生完成、5041 字节交付 SHA 和八项事实核验，真实前端下载校验一致。修复源为 9303（207f7e6），原库0086、凭据引用及预算保持；资料 Activity 经原生第二次尝试完成，原生总179.584秒会违反正式轮次的90秒门禁，完整720／S7／S8未过。见[当前执行记录](../tasks/GridCrew_M3_S5_授权证据编码与真实交付记录_20261030.md)。以下各段保留对应历史时点。

2026-10-29 当前：File12、两项资料能力新版本及七项持续授权IAM已真实登记，四角色统一a7baf4源；原库0086、预算保持。119项相关测试通过，单次_current诊断SQL454→158、耗时0.578→0.321秒。真实N04仍FAILED（1响应、2 Skill／2 Tool登记、0交付），现为发送授权commit前InvalidMutation，具体guard未知，失败已核对且未自动重跑。M3仍S5，完整720／S7／S8未过。见[当前实证](../tasks/evidence/m3_file12_runtime_20261029.json)。以下保留明确历史时点。

本增量复用现有 Model Gateway、httpx、唯一预算账本和 Temporal；不新增依赖或执行内核。用户已选择复用 `env:OPENAI_API_KEY`。它只从运行进程环境解析，不写入 `.env.m3`，不读取开发助手账户；旧主备目标、价格文件及已保存历史保持原字节。

候选目标 `openai.global.terra61.v1` 固定 `gpt-6.1-terra`、`https://api.openai.com/v1`、文本非流式 Chat Completions、`reasoning_effort=low`、`store=false`、`service_tier=default`。仅调用 JSON 文本模式，继续服务端同一Schema及语义校验、最多一次修复和原调用上限；不启用提供方工具。输出2000 Token包含可见输出和推理。`region=global`是此软件目标标识，不承诺北京区域处理或账户数据驻留。

仅显式选择 `GRIDCREW_M3_PRIMARY_PROVIDER=openai` 并配置 `GRIDCREW_M3_OPENAI_PRICE_VERSION=openai-terra61-usd-budget-20261029-v1` 后使用新目标；默认仍为百炼／方舟，`calls_enabled`默认关闭。备用继续为固定方舟。Key存在、软件选择和参考价格均不证明账户权限或运行就绪。

官方普通在线文本价为USD输入1、输出5／百万Token；官方缓存读取0.05、30分钟写入1.25。新不可变快照保留USD原价，以固定8 CNY/USD作为**测试预算保守假设**折为输入8、输出40，明确不是官方汇率、人民币报价或账单。估算、测试核算与官方actual账单继续分列；USD原始账单对账仍未实现，不得将USD数直接填入原CNY账单契约。

缓存请求固定 `prompt_cache_options={mode:explicit,ttl:30m}`且无显式breakpoint，按官方契约避免缓存写入。响应若出现非零或非法`cache_write_tokens`，或非default服务等级，归一usage保持未知，阻断候选并保留原占款；不会按普通价释放这笔未知费用。推理正文、原生tool调用、拒绝、截断、缺usage和目标不符继续按原规则保留失败／未知，不能执行动作。

最大8000输入、2000输出、6次调用的Task预留为0.864元，但60案例／轮51.84元超过原30元门槛。新OpenAI目标的可选择策略因此必须显式指定`max_model_calls=3`（超过3被服务端拒绝）；最大预留0.432元／Task、25.92元／60案例轮、77.76元／三轮，仍须扣除既有资金占用后核验真实余额。旧策略默认6次及其保存字节保持，预算500／100／30／1与输入／输出Token上限保持。本轮已真实登记绑定该上限的 ModelPolicy v3／File11 测试候选，尚未正式发布；运行中3次不足就真实失败，不能减少原60案例、必需切片或三轮覆盖。完整720 case-run的同口径最大预留为311.04元，不能把多轮合计当成同日100元内；仍由原共享账本逐次检查已有占用、日界及总余额。ADR-014仍采用前置估算后核验usage，超限响应可能已发生费用；上述数字是冻结上限下的测试预留，不是官方实际账单的绝对保证。

## 本轮真实运行与剩余门禁

- 原库已从0085升级到0086。首次采用在迁移前因365行会话表的列摘要变化而停止，行数不变且旧列值未存留，不能断言变化原因，未执行迁移；停止该API后建立独立严格基线再采用。全部138表逐字、资金、原函数OID／owner／ACL、触发器及Docker资源均已核对，只有版本号、calibration graph正文及target CHECK发生预定扩展。旧失败保留，没有排除会话表或放宽比对。
- File11 `f3530018…`、草稿修订12及ModelPolicy v3 `be8261a1…` 已登记并回读；七笔实际IAM变更及来源空间范围另有证据。登记不是评测通过、发布或执行授权，旧候选／历史保持原事实。
- 首次OpenAI直连启动probe为 `unknown_send`，usage缺失、空响应，占款保持。新显式代理运行包下OpenAI与方舟各一次启动probe取得真实响应及账户访问Evidence；原64输出Token上限未变。两份仍为`framing_unverified`、计量未核验、actual账单未知，hold未释放；不能将访问证明当成完整计量或账单验收。
- N04 Task `97b8e02f-afb0-599c-8d7f-5201462c5e53`／原生Run `01a18740…` 已真实FAILED：53 events、pending=0；1次OpenAI返回5256输入／1128输出（其中推理55）并形成`checked_candidate`。File Skill／File Tool各一条真实链；Doc Skill v3已登记，但未形成Doc Tool Call／Skill Attempt，交付为0。event47为generic `GridCrewInvalidTaskFact`，不能宣称任务成功。
- 失败时原Task期限尚余210.90秒、Activity仅18.64秒，工具次数仅1；已确认HTTP环境10秒被复用于整个Skill校验／登记的预算问题。原异常被generic隐藏，不能唯一证明历史首点就是TimeoutError。现已区分Skill治理60秒与原HTTP／工具10秒，并只记录固定拒绝事件和异常类；权限、Task期限、Temporal 60秒及重试语义保持。DocFact binding八份来源及Registry／候选／价表／迁移均未因此改变。随后同候选Task27复测仍失败，见文末；不回写旧失败。
- OpenAI自动故障切换仍为保守关闭：现有`rejection.py`只明确分类百炼未受理限流。认证、一般429／5xx或未知响应不推定未受理，不自动重发；OpenAI主备故障实证仍待独立完成。
- 本轮真实模型／原生History只证明上述单次运行与失败。完整720案例运行、恢复、浏览器、三轮及S7／S8仍未通过，不以启动probe或单例代签M3。

## 本次软件与数据库验证

最初接入阶段的主目录602项相关Python回归、1710文件严格mypy、22个改动Python文件的Ruff／格式检查通过。OpenAPI和TypeScript契约已重新生成并复现，Web／contracts类型检查和2项契约测试通过；使用锁定的Node 24.18.0、pnpm 11.17.0。首次前端校验被全局工具版本不符拒绝，改用既有锁定工具后通过，未改锁或安装依赖。这些结果保持原来源时点，不冒充后来代理／预算修复的全量重跑。

18项独立PG验证覆盖0085升降级、精确目标／报价图、完整图正例、不可变事实及OpenAI历史的降级保护。首次15项通过、3项因夹具重复创建全局资金池失败；复用同一合成上下文后仅复验原3项通过，没有修改生产约束。该阶段只访问唯一新测试库，本次新库和账号已精确清理，旧测试库／容器／网络／卷均保留；[原证据索引](../tasks/evidence/m3_openai_provider_20261029.json)是当时尚未调用模型／采用原库迁移的历史检查点。随后原库0086采用与真实调用单独记录于[本轮证据](../tasks/evidence/m3_openai_live_20261029.json)。

预算与安全诊断修复的56个不同直接测试、5个改动Python文件mypy、Ruff／格式通过；主目录另有governance／worker／proxy共58项回归通过，未把两组重叠用例相加。主目录相同5文件在显式`MYPYPATH`下复验通过；裸mypy缺少源码模块路径产生的`import-untyped`配置错误保留为验证接线问题。上述软件检查不代替待执行的真实重测。

初期协议与价格依据：[Terra模型与价格](https://developers.openai.com/api/docs/models/gpt-6.1-terra)、[Chat Completions参数](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create)、[缓存模式与无断点行为](https://developers.openai.com/api/docs/guides/prompt-caching)、[GPT-6参数迁移](https://developers.openai.com/api/docs/guides/latest-model)。后续真实数据面请求以本轮原始回执和History为准。


## 已观察本机代理的显式接续

默认仍direct。只允许在当前OpenAI配置快照中显式设置`GRIDCREW_M3_OPENAI_PROXY_URL=http://127.0.0.1:15236`，复用2026-10-29已观察的系统HTTP loopback代理。禁止外部代理、其他端口、域名别名、用户信息、SOCKS及自动发现；旧provider始终直连。实际目标仍固定官方`api.openai.com/v1`，TLS验证、`trust_env=False`、无重试／重定向及原预算保持。相同Inventory将此非秘密route同时传入正式与校准transport，不借测试注入端口或launcher monkeypatch。

首轮原Evidence为`timeout`，HTTP状态缺失、body为0；随后的无鉴权直连检查在TCP阶段5秒超时。既有代理的无鉴权CONNECT为200，随后使用同一certifi完成api.openai.com TLS1.3验证；这一步没有API／模型HTTP请求，不能单凭它判断Key／额度。其后已显式采用该代理路由，通过正规同Inventory运行包完成两家真实启动probe及上述N04调用。旧unknown_send和占款仍保留，不自动重发或改成零；真实访问成功也不等于actual账单已核验。

## 断连请求的对账

正式 OpenAI 网关在实际发送时携带 `X-Client-Request-Id`。编号由持久化的租户、调用及发送尝试生成，可从原账本复算。收不到服务商回执时，按这次发送的客户端编号查询服务商接收情况。服务商真实回执和未知用量仍依据原账本登记。[编号实现](../../packages/py/model_gateway/src/gridcrew_model_gateway/http_transport.py) · [OpenAI 请求编号规则](https://developers.openai.com/api/reference/overview#supplying-your-own-request-id-with-x-client-request-id)

网关从建立连接到接收响应头的过程中遇到故障时，记录本机观察到的请求头或正文写入进度，并区分连接、写入、读取、代理和响应协议错误。正文写完表示本机 HTTP 传输层完成写入。服务商是否受理仍由原始回执或查询结果确认。本机 TLS 测试中，服务端收完正文即断开，诊断记录 `body_written` 和 `RemoteProtocolError`。网关回归验证了断连结果保留未知，以及同一请求只发送一次。[连接诊断](../../workers/agent/src/gridcrew_worker_agent/model_connections.py) · [日志字段约束](../../packages/py/observability/src/gridcrew_observability/privacy.py) · [断连测试](../../tests/test_m3_worker_model_connections.py)

原 V58 首轮 N03 发送时未带该编号，已配置 `store=false`。从已存会话列表无法还原这次回复，账号用量汇总也无法定位到这笔请求。原库仍只有一次本地断连记录，确认接收和费用结算待原始回执。[原库核对](../tasks/evidence/m3_file_v56_source_index_20261117.md#receipt-81b3d124a594) · [已存会话查询条件](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/list) · [用量汇总口径](https://developers.openai.com/api/reference/resources/admin/subresources/organization/subresources/usage/methods/completions/)


## 技能预算修复后的实际复测

同File11新Task `27c3af31-80bf-51d6-827b-f24695df58a1` 已从真实界面登记并单独派发，FAILED、53事件、0待执行Activity；一次有效OpenAI决策5257／1150 tokens（含推理93），2 Skill／2 Tool登记、0交付。没有新增候选／IAM或重复启动探针。Tool实际加载8f6c8d源，API／Artifact仍为1ff261，Agent为cf8a10；旧179项未启动。失败已按实际原生终态核对。

资料dispatch登记后10.017秒出现TimeoutError，发送授权／transport未提交，独立源journal／receipt为空；Skill与原生60秒均未耗尽。网关仍把validate／credential／authorize_send置于HTTP10秒期限内，第二层预算范围正在修复，下一次模型请求尚未发送。前述“真实重测尚待”只属于第一层修复采用时点，现以此段及更新证据为准。完整720／S7／S8保持未通过。
