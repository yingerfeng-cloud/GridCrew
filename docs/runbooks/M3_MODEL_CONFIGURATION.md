# M3 模型与凭据配置

## 当前业务配置（2026-11-16）

本机 M3 只允许 OpenAI。主模型为 `gpt-6.1-terra`，使用文件核验 v56 已冻结的 `none` 配置及对应参考价。该候选的备选 `gpt-6-luna` 同属 OpenAI。百炼和火山已停用。业务 Worker 的普通启动不发校准请求。

新环境使用 `.env.m3.example` 初始化，现有环境使用权限为 0600 的 `.env.m3`。`GRIDCREW_M3_ALLOWED_PROVIDERS=openai` 约束业务、校准和凭据读取。进程可以进一步缩小允许范围。OpenAI 凭据来自业务进程的 `OPENAI_API_KEY`。离线查看有效配置可运行 `.venv/bin/python -m scripts.configure_m3_models check`。业务执行、读取历史回执和正式发布的条件见[最小运行包](M3_MINIMUM_RUNTIME_PACKAGE.md)。

以下为 10 月国内账号配置的历史记录。

## 2026-10-22 运行记录

配置字段齐备、目录可见和软件测试通过，尚不足以启动真实评测。当前仓库仍有以下实现/来源缺口；这些是需要继续完成的工作，不要求用户重新填写已提供的两家模型 Key。

此前已补上[原记录上界与供应商实测量的交叉核验](../tasks/GridCrew_M3_S3_输入计量上界交叉核验执行记录.md)：超过原上界不能使用该响应产生决策，历史已知矛盾即使无法加载分词资产也判失败。用户于 2026-10-22 明确批准[有界校准提案](../tasks/GridCrew_M3_S3_首轮模型校准与计量来源澄清提案.md)的设计与实现，要求保持关闭；[专用入口](M3_MODEL_CALIBRATION.md)已落实相关代码与软件验证，实际数据库、计量来源及运行包继续准备。本批准不包含实际模型、Docker 或前端启动，正式门禁保持。

| 环节          | 当前事实                                                                                                            | 进入真实运行前要完成的工作                                                                           |
| ------------- | ------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------- |
| 完整聊天计量  | `CognitiveBindings.counter` 必须显式注入；仓库只有计量端口及测试声明值，尚无两个固定目标的生产计量资产              | 落实固定模型、完整消息/聊天封装和可复核资产版本，覆盖初始、修复及人工修订；保持 8000/2000 Token 上限 |
| 账户目标/报价 | 已有百炼目录可见性记录，不能据此签发完整账户价格证据                                                                | 核实实际目标、北京区域、CNY、计价档及来源，再绑定原策略；不伪造 `account_quote_confirmed`            |
| 真实账单来源  | 已实现两家原生账单 JSON 的私有导入；`SqlModelChargeVerification` 能核验规范化账单，真实来源和受控确认生产者仍待接通 | 调用产生记录后取得受控原件，核实账户、模型、时间和原发送归属；汇总账单不能直接变成逐请求费用         |

对生产源码的构造点检查未发现已打包的计量器或账单生产者组合；包内测试的声明值不构成生产实现。此检查不扫描仓库外资产，也不宣称厂商不存在可用方案。代码位置、公开来源和检查边界见[本轮复核证据](../tasks/evidence/m3_s3_model_source_audit_20261021.json)。

官方资料确认，聊天模板的角色/边界标记也计入输入 Token，见[百炼文本生成说明](https://help.aliyun.com/zh/model-studio/text-generation)。官方 [DashScope 本地 tokenizer](https://github.com/dashscope/dashscope-sdk-python/blob/main/dashscope/tokenizers/tokenizer.py)按 Qwen 名称选用通用词表，这不能单独证明已覆盖本期固定模型的完整聊天封装。方舟[分词接口](https://docs.volcengine.com/docs/ark/tokenization-api?lang=zh)和[官方 SDK](https://github.com/volcengine/volcengine-python-sdk/blob/master/volcenginesdkarkruntime/resources/tokenization.py)接收文本，不是完整聊天计量回执。以上源码仅用于调查，没有安装 SDK、词表或新增依赖。

本次直接读取的[百炼公开价格](https://help.aliyun.com/zh/model-studio/model-pricing)仍列出该 Flash 日期版北京第一档输入 0.20/输出 0.80 元/百万 Token，与冻结参考一致。方舟[官方价格索引](https://docs.volcengine.com/docs/ark/model-pricing?lang=en&redirect=1)仍可见 Lite 常规文本 0.80/2.70 元，但直接页面只返回 JavaScript 提示；保持“索引参考、账户未验证”，不更新冻结价表或将其提升为实时账户报价。

[百炼账单说明](https://help.aliyun.com/zh/model-studio/bill-query-and-cost-management)按 API Key、业务空间、模型、输入/输出等维度列示账单，并存在出账延迟。火山[当前费用中心接口概览](https://docs.volcengine.com/docs/BillingCenter/APIOverview-10?lang=en)区分账单与明细查询；旧 `OpenAPIinterfacelist` 页面已声明停止维护，不能据此新建采集器。账单查询自己的 RequestId 也不能当成被计费模型调用的 RequestId。正式接入须验证真实来源粒度和原调用映射，缺项继续 unknown，不按公开单价推定实际费用或释放预留。

本次获准的独立数据库复验已完成，见[实际记录](../tasks/GridCrew_M3_S5_独立数据库复验执行记录.md)。接着落实完整计量和账户目标/报价依据，装配真实运行绑定，经 Gateway 验证主备与完整评测。账单是调用后的对账来源，不作为首次有界调用的前置条件；账单到达前实际费用保持未知，预留不释放。用户当前无需开通费用中心权限或导出本项目尚未产生的生成账单。取得真实记录后，再按官方控制台页面指导导出和核对。私有来源导入的格式、限制和待核验语义见[运行手册](M3_BILLING_SOURCE_IMPORT.md)。本轮没有读取实际 Key、调用模型/分词/账单接口或启动 Docker/预览。下面保留 10 月 17 日及更早的执行记录，不覆盖本段当前缺口。

日期：2026-10-09；更新：2026-10-17。适用范围：模型配置与本地目录核对；真实生成仍须经过正式 Model Gateway 的执行准入。

## 当前进展（2026-10-17）

S0 已按获批的阶段门禁澄清冻结，后续 Gateway、并发预留、发送/回执、明确拒绝切换、一次结构修复及费用核验软件已实现并测试；真实部署与阶段整体运行验收仍待完成。本文末尾的 10 月 12 日状态保留当时事实，不代表当前代码仍缺 HTTP 调用器。

新增本地目录核对入口：

```bash
.venv/bin/python scripts/inspect_m3_model_catalog.py \
  --output-dir .tools/m3-catalog-unique-run
```

该命令使用既有受控加载器，只允许生成开关关闭、已授权且字段齐备的配置。经 Model Gateway 向当前百炼北京域名发送一次精确模型目录 GET，不发送 Prompt、不创建正式 ModelCall/账户价表 Evidence。限制总时长、响应字节和 JSON 结构，不重试或跟随重定向；输出目录必须新建，权限 0700，响应及安全摘要均为 0600。终端只打印固定状态和摘要位置；不得提交原始响应文件或实际 `.env.m3`。

10 月 17 日实际请求返回 HTTP 200，指定 Flash 模型出现在目录中，包含结构化输出能力。响应价格单位为“每百万tokens”，解析器已补充该精确单位别名，并对原响应离线重解析，未再次联网。目录没有明确返回币种，不能据此生成 CNY 账户报价、证明实际生成可用或认定账单为零；元数据查询本身的计费状态保持未知。目录上下文上限不改变本期已冻结的 8000 输入/2000 输出限制。

协议依据：[百炼模型目录 API](https://help.aliyun.com/en/model-studio/list-models)、官方 SDK 的[目录请求](https://github.com/dashscope/dashscope-sdk-python/blob/main/dashscope/models.py)与[北京默认域名](https://github.com/dashscope/dashscope-sdk-python/blob/main/dashscope/__init__.py)。目录可见性、账户生成权限、账户报价和实际费用分别验证。结果与当前边界见[执行记录](../tasks/GridCrew_M3_S3_模型目录核验执行记录.md)。火山方舟尚未做本次目录请求；不假定其数据面 Key 等同于控制面签名凭据。

用户已批准正式依赖采用、合成非敏感验收文本外发，以及人民币总额 500 元、每日 100 元、每轮 30 元、每任务 1 元上限。配置中的额度只能降低，币种和外发范围不能扩大。配置上限校验不等于 S3 的并发预算预留、结算和未知费用账本已经实现。

## 已建配置

| 项目     | 本地配置                                            | 受控引用                          |
| -------- | --------------------------------------------------- | --------------------------------- |
| 主模型   | 百炼北京；`qwen3.7-flash-2026-07-15`                | `env:GRIDCREW_M3_BAILIAN_API_KEY` |
| 主地址   | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `GRIDCREW_M3_BAILIAN_BASE_URL`    |
| 备用     | 火山方舟北京；`doubao-seed-2-1-lite-260915`         | `env:GRIDCREW_M3_ARK_API_KEY`     |
| 备用地址 | `https://ark.cn-beijing.volces.com/api/v3`          | `GRIDCREW_M3_ARK_BASE_URL`        |

百炼旧北京域名已作显式配置；官方仍支持该域名，账户若使用新业务空间地址，可将主地址改成 `https://{WorkspaceId}.cn-beijing.maas.aliyuncs.com/compatible-mode/v1`。配置校验只允许上述北京地址，不自动切换区域。来源：[百炼兼容接口](https://help.aliyun.com/zh/model-studio/compatibility-of-openai-with-dashscope)、[方舟 Base URL/鉴权](https://docs.volcengine.com/docs/ark/base-url-and-authentication?lang=en)。模型 ID 是本期候选，账户开通和权限尚待实际核验；若只能使用 `ep-*`，须同步核定其背后的模型及版本映射。

当前项目的 `.env.m3` 已创建，权限 `0600`，Git 忽略。可提交的 [`.env.m3.example`](../../.env.m3.example) 仅含空密钥及配置模板。不要把实际 `.env.m3`、密钥或其内容哈希放进提交和验收证据。该文件只归当前 OS 用户读取；正式部署使用受控 Secret 注入，配置加载器无路径时只读本进程环境。

## 填入账号 Key

2026-10-12用户已填入两家Key，脱敏检查确认均存在；本次没有覆盖Key。下方保留首次初始化/其他环境的填写说明，本机不需再次填写。Key存在性尚不证明鉴权或模型调用成功。

`.env.m3` 是本项目M3模型配置文件，`.venv/` 才是Python虚拟环境。下面两个大写名称是配置变量名：在本机 `.env.m3` 对应行的等号后填入实际账号Key，不能把变量名本身当作Key。文件路径为项目根目录的 `.env.m3`。

若账号尚未开通或没有 Key：在[百炼 API Key 官方说明](https://help.aliyun.com/zh/model-studio/get-api-key/)对应的北京密钥管理页，创建本项目专用 Key，选择归属业务空间；北京 Key 与北京端点配套。火山方舟在控制台的 API Key 管理页建立独立 Key，见[方舟鉴权说明](https://docs.volcengine.com/docs/ark/api-key?lang=zh)和[Key 管理](https://docs.volcengine.com/docs/ark/manage-api-keys?lang=zh)。两者都使用本期模型调用的按量 API 配置；账户登录/身份验证由账号持有人完成，本次未代开服务或购买套餐。

在本机编辑 `.env.m3` 的以下两行，各自填入该提供方北京账户的实际按量 API Key：

```dotenv
GRIDCREW_M3_BAILIAN_API_KEY=
GRIDCREW_M3_ARK_API_KEY=
```

不要将 Key 发到聊天、命令参数、日志或截图中。不会从 Codex 订阅、个人目录或其他项目读取凭据。若 Key 已在另一受控系统里，只交接引用位置，由运行环境映射到上述两个独立变量；平台策略保存引用而非 Key。

本机和示例已填写`GRIDCREW_M3_BAILIAN_PRICE_VERSION=bailian-cn-flash-reference-20261012-v1`及`GRIDCREW_M3_ARK_PRICE_VERSION=ark-cn-lite-standard-reference-20261012-v1`，均解析为[公开参考价表](../architecture/M3_MODEL_PRICE_REFERENCE.json)中的确切模型/模式/报价。它们只供保守估算，账户映射/订单未验证，不能冒充账单或实际成本；无需用户自行编造版本号。正式执行前由实施者核对账户对应计费方式，实际费用与估算分列。

## 本地检查

首次建立文件（已有文件会拒绝覆盖）：

```bash
.venv/bin/python scripts/configure_m3_models.py init
```

读取已建文件并输出脱敏配置状态：

```bash
.venv/bin/python scripts/configure_m3_models.py check
```

也可用 `--env-file /受控路径/.env.m3` 明确指定其他文件。加载器拒绝符号链接、非当前用户所有、组/其他用户可读或超过 32 KiB 的文件；不执行变量插值。进程环境优先于显式文件，无路径时不自动读取项目 `.env` 或 `.env.localtest`。

退出码 `0` 表示配置字段齐备；`1` 表示合法但缺条件；`2` 表示文件或配置无效。输出只包含 Key 是否存在、引用名称、目标、预算和缺项；校验错误只列字段名称，不回显输入。字段齐备仍不表示模型联网可用、S0 已冻结或 S3 已通过。

本机配置字段现已齐备，`GRIDCREW_M3_CALLS_ENABLED=false`继续关闭。后续依次完成账户实际可用性和计价映射、S0 D01—D04冻结、统一Gateway适配及预算账本，再经Gateway验证真实主备回执，最后开展三轮完整评测。Flash/Lite仍须达到原60例/三轮/安全硬门槛；参考价表、Key存在或check退出0均不表示这些门槛通过。当前模型HTTP调用器未实现，模型请求和费用均为0。
