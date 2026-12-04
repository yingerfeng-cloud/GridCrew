# M3 三类 Worker 的显式资产装配

日期：2026-10-24。本文说明当前实现的启动装配，不授予启动原环境、模型或校准的许可，不修改 ADR-013 或任务书。

**三个 CLI 已接入角色加载器，但当前两个指定模型的完整计量后端和资产尚未部署，实际 M3 启动仍会拒绝。配置文件或测试包不能把该缺项改成就绪。**

## 配置入口

原 `core` 模式保持原入口，不读取以下 M3 资料。`GRIDCREW_RUNTIME_PROFILE=m3` 时，各进程需要：

| 环境变量 | 来源 |
| --- | --- |
| `GRIDCREW_WORKER_RUNTIME_PATH` | 当前角色的私有运行 JSON |
| `GRIDCREW_WORKER_COLLECTORS_PATH` | 既有版本化采集身份引用 JSON |
| `GRIDCREW_CONNECTOR_TARGET_MANIFEST_PATH` | 既有受治理 Connector 目标 JSON |

角色文件的结构示例（占位内容不能用于运行）：

```json
{
  "schema_version": 1,
  "tenant_id": "<已登记租户UUID>",
  "role": "agent",
  "metering_assets": {
    "directory": "/absolute/private/chat-counter-assets",
    "checksum": "<该目录manifest.json原始字节的SHA256>"
  },
  "model_env_file": "/absolute/private/approved-model.env"
}
```

角色固定为 `agent`、`tool` 或 `artifact`，必须与运行入口相符。角色文件为当前用户所有的 0600 单链接普通 JSON，最大 64 KiB；拒绝符号链接、重复和未知字段、非有限数、过深内容、相对路径、父目录遍历及读取中变化。目录／模型文件在此只作为引用，实际内容由其专用加载器处理。

只有 Agent 可指定 `model_env_file`。省略或设为 `null` 表示只使用进程环境；不会自动寻找 `.env.m3`、个人 SDK 目录或其他凭据。Tool 和 Artifact 的非空模型文件引用会被拒绝。

## 完整聊天计量资产

资产目录及子目录要求当前用户所有、0700，文件要求 0600、普通且单链接。目录只能包含 `manifest.json` 及清单列出的资源；逐一校验完整字节、大小与摘要，并在装配后复核目录、文件和内容。单资源上限 64 MiB，全部资源上限 256 MiB，清单上限 256 KiB。

清单使用 `gridcrew.model.chat-counter-assets.v1`：

- `resources` 列出安全相对路径、字节数和 SHA256。
- `profiles` 绑定精确目标、模型、提供方协议、计量版本、实现 ID／版本／摘要、资源列表及独立的来源／完整封装说明资源。
- 每个 `tokenizer_profile_checksum` 绑定该版本的语义配置、实现以及全部引用资源的大小和摘要；不是任意填入的版本标签。
- `current` 分别选择百炼 Flash 和方舟 Lite 的一个精确版本；其他已安装版本保留给历史读取。

清单不能指定 Python 模块、命令或下载地址来执行。加载器只使用随代码安装的受信后端；后端还必须验证精确模型适用性、词表／模板／特殊 Token、完整聊天封装及来源依据。**当前固定后端表为空**，没有把字符数、字节数、文本分词或一次 usage 回执作为替代。默认入口因此报固定的 `Complete-chat counter backend is unsupported`，不生成计量结果。

装配后的计量结果必须与完整原消息摘要、请求摘要、精确目标及原计量版本完全匹配；不会补写 `includes_chat_framing` 或其他证明字段。正式读取使用原始输入记录中的版本；缺原资产就拒绝，不用当前发送版本重写历史。

## 启动次序与职责

1. 本地加载角色、采集引用、完整计量资产及 Connector 目标。缺项在数据库、日志、Temporal、对象存储和模型配置读取之前拒绝。
2. 使用短生命周期数据库连接，只读解析现有活动租户／服务／成员及精确身份版本。成功、失败或取消都关闭该连接；不创建身份、不赋权、不登记资金。
3. Agent 才读取明确选择的模型配置，创建新的 `ModelTargetInventory`。调用开关保持配置值，装配不发送模型请求。每次加载产生新的绑定 ID，旧进程或校准的账号／价表证据不能自动借用。
4. Tool／Artifact 通过 `DecisionReadAssets` 装配原输入、响应、决定和修复核验，使用固定编码／规范化／解码实现；不获得模型凭据或发送能力。交付采集者与能力采集者分别绑定。
5. 将实际绑定交给原 Worker 工厂；原 Worker 在连接 Temporal／存储前再次核验当前采集身份。原 Task、Gateway、预算、权限、回执和就绪判定继续生效。

当前只解决装配路径及原计量版本选择。完整模型计量后端、当前进程账号／价表来源、真实费用、实际运行及阶段验收仍须完成；本文不是可直接启动三个正式进程的交付声明。

## 未启用的 v2 配置准备

[最小验收方案](../tasks/GridCrew_M3_真实验收最小执行方案.md)与 ADR-014 仍待确认。下面只说明已准备的软件格式，不是当前 CLI 可运行的配置或启动许可。原 CLI 仍使用上述 v1；单纯把文件改成 v2 会被拒绝。

准备加载器要求显式开启，且配置必须同时声明 `schema_version: 2` 和 `input_verification: "observed_usage_reference_v2"`。Agent 结构示例如下（租户与路径均为合成占位）：

```json
{
  "schema_version": 2,
  "input_verification": "observed_usage_reference_v2",
  "tenant_id": "11111111-1111-4111-8111-111111111111",
  "role": "agent",
  "model_env_file": "/absolute/private/approved-model.env"
}
```

新模式的 Agent 必须显式指定模型文件，不能省略后使用进程环境。Tool／Artifact 将角色改成相应值，并省略 `model_env_file`；它们只读取原模型证据，不加载模型凭据。采集身份、Connector 目标和当前权限仍使用原引用。

`metering_assets` 在 v2 可选；声明时与 v1 一样完整核验，不声明表示没有旧完整计量资产，不能读取或继续需要这些资产的旧输入。新输入是否采用估算仍由 Task 原固定策略版本决定，不由清单单独决定。准备好的 Agent 组合让认知、独立评测、journal 和发布使用一致规则；默认入口未选择它。

本配置不允许跳过当前 IAM、预算、真实 usage、未知停止或完整评测。API 准入与正式模式选择、Task 结束后的核算收尾及实际运行包仍需接续，当前不能据此宣称可直接启动整个 M3。软件验证和边界见[执行记录](../tasks/GridCrew_M3_S5_启动配置与完整验收组合接续记录.md)。


## 未启用的 Task 结束核算接续

准备的认知组合持有一个默认关闭的 Task 结束核算收集器；准备评测使用同一实例及原账本，在原 `observe` Activity 确认父任务原生关闭后调用。没有增加 Workflow、队列、数据库调度器或公开收费接口。

收集器复核当前读取权限、原关闭投影、最多 6 个原调用、准备与资金引用。只对已发送 v2 做原账本测试核算；旧准备、未发送占款或缺 usage／回执不改成零费用。权限与来源矛盾继续报错。`closure_recorded` 是入账来源状态，不决定 Task 生命周期；投影滞后时原生完成判断保持，最终费用／预算仍由独立来源判定。

普通 Task 的具体运行包可在任务结束后调用同一接口。实际环境尚未运行，0054 未应用；账号取证生产端及同一进程绑定接续已具备默认关闭的软件准备，见下节。见[执行记录](../tasks/GridCrew_M3_S5_任务结束核算收尾接续记录.md)。

## 未启用的账号回执与同进程接续

准备入口 `prepared_reference_account_access` 读取已提交的校准首回执及输入／输出原件，不发送请求。它经原 Task／预算及当前权限核验后生成仅限账号访问的 Evidence 和来源审计；原 `framing_unverified`、未知账单与占款保持。错误、未知或迟到响应不能覆盖首回执，不能据此签发计量或价格资格。

`CalibrationRuntime` 保留原 Inventory；取证入口要求它与已经加载的 Agent 绑定为同一个对象。后续 `prepared_reference_agent_worker` 可通过 `configured` 接收这份原绑定而不再次加载模型文件。重启或重新加载产生的新绑定需要重新取证，不能复制旧 ID。现有默认 CLI 没有选择这些入口，原最小方案获批前不启用。

账号证明固定 24 小时观察有效期；调用前当前权限、预算与凭据检查继续。具体运行包需要两家各一项固定首轮取证，合计最多 2 Task／2 次请求／2 元预留，计入原预算；它尚未执行，不能将两个正常响应代替主备故障切换验收。见[执行记录](../tasks/GridCrew_M3_S5_账号回执取证与同进程接续记录.md)。

原专用环境的具体运行包及角色入口现已准备，见[最小运行包手册](M3_MINIMUM_RUNTIME_PACKAGE.md)。只完成离线来源绑定，实际盘点、0054、模型及进程启动仍待原最小方案确认。
