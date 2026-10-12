# M3 国内模型与凭据配置

日期：2026-10-09；更新：2026-10-12。适用范围：S0账号配置准备；真实调用须经过后续Model Gateway，不能通过本手册绕过执行门禁。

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
