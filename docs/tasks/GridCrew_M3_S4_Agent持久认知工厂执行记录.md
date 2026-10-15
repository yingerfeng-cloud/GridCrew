# M3 S4 Agent 持久认知工厂执行记录

日期：2026-10-16；输入提交 `93d1914`。承接[任务准备与调度工厂](GridCrew_M3_S4_任务准备与调度默认工厂执行记录.md)，本轮装配 Agent 的持久模型准备、Gateway 和决策证据链。用户要求前端/预览后台及 Docker 复验继续暂缓；本轮没有启动这些服务，也没有启动其他 PostgreSQL。

## 修改文件与行为

- `workers/agent/src/gridcrew_worker_agent/factory.py`：新增真实服务装配。组合现有 SQL/IAM、发布资格、策略、Registry、Artifact/S3、Connector 来源/外发证明、原轮次预算账户、账本、原生 Temporal 执行证明、目标证明、完整消息构建、发送准备、输入证据、调用 journal、单次 HTTP transport、响应观察及决策证据；最后注入既有两节点 BoundedCognitiveRuntime/CognitiveActivities。能力和 Workflow 目录来自实际已安装实现，输出 Schema 与决策校验器使用同一编译契约。
- `workers/agent/src/gridcrew_worker_agent/main.py`：`run_worker` 可接受仅限进程内的 CognitiveBindings，使用已连接的同一个 Temporal client 创建上述工厂，并负责自身 engine 的关闭。认知仍使用原独立两槽 poller；自有数据库不可用时健康检查失败。工厂、运行和释放失败均进入资源清理，数据库释放失败时也继续释放 telemetry；已有直接注入路径保留，两个配置入口同时提供则启动前拒绝。
- `workers/agent/pyproject.toml`、`uv.lock` 和冻结校验器/锁回执：登记实际直接依赖，详见下节。
- `tests/test_m3_cognitive_factory.py`、`tests/fixtures/m3_cognitive_composition.py`、`tests/test_m3_design_freeze.py`、`workers/agent/tests/test_task_agent_native.py`：装配行为、恢复/拒绝、资源释放、原生执行及锁定反例。
- 本记录、任务索引及[机器记录](evidence/m3_s4_cognitive_composition_20261016.json)：登记本轮范围和证据。

CognitiveBindings 必须由受信服务端提供：同租户的 service collector、原加载的目标 inventory、完整聊天计量器、费用凭证核验器及受控 Connector 目标目录。跨租户、零 collector、human、非 trusted_system 和缺项拒绝；配置本身不授予权限，每次读写仍需要当前范围 IAM。构建对象不读取配置文件、建立账户、探测提供方或发送模型请求；关闭调用的 inventory 仍可用于受控回读已有事实。

**CLI 默认仍未启动认知 poller**：`run()` 没有实际部署资产可装配，因此继续保持关闭。没有增加自动取 Key/默认计数器、伪造费用凭证或放行开关；本轮交付是持久服务组合入口，不是实际运行条件已满足，也不是 S3/S4 通过。真实账号/价格证明生产者、完整聊天计量资产和费用核验器尚未落地。

## 依赖与安装

Agent 增加对现有 domain、model-gateway、object-store、persistence、tool-gateway 五个内部包的直接依赖，用于身份类型、实际协议适配、对象字节、SQL adapter 和能力目录；增加已在项目中锁定的 `sqlalchemy[asyncio]>=2.0,<2.1` 直接边。没有新包或版本选择，**91 条第三方记录逐字段保持**，其他包和锁顶层字段也保持。

改动前公共锁保存在[锁存档](evidence/m3_s4_before_cognitive_composition_20261016.lock)，精确增量见[锁回执](evidence/m3_s4_cognitive_composition_lock_extension_20261016.json)。冻结校验先验证该存档仍符合之前全部规则，再仅允许上述六条边及对应 requires-dist；原 20 源清单不改。五项反例覆盖扩大 SQLAlchemy 约束、额外/缺失边、回执额外字段及前锁变化，重新计算新锁摘要仍拒绝。

离线同步只重建 Agent 一个内部包。Agent sdist/wheel 离线构建成功，新增 factory 和修改的 main 两模块与 wheel 字节一致。没有新迁移，数据库 head 保持 0036。

## 验证结果

新增 **27 项软件测试**：20 项装配/配置/当前事实/资源和健康检查，5 项冻结反例，2 项原生 Task 扩展。相关软件专项 **66 passed**，22.52 秒；新增原生专项 **2 passed / 13 deselected**，1.79 秒，包含严格 Replay。完整后端软件 **2257 passed / 273 deselected**，69.17 秒，0 skip，1 个既有 Starlette 弃用提示；273 项 integration/e2e 未运行，不能据此宣称完整运行验收。

恢复专项先通过真实编解码和 MockTransport 留存一次软件响应，再使用新建的关闭 inventory 和装配后的实际 Gateway/调用 journal/目标门禁/输入与观察回读/决策证据验证代码重新读取。正常情况得到原决策证据；撤权、取消、原响应字节变化拒绝，未发送和尚未发送的领取在关闭配置下拒绝；原未知结果保持未知。所有恢复路径没有第二次 POST。

两个原生扩展在原 DigitalEmployeeTaskWorkflow 内使用实际 SDK Activity、装配的 Gateway/journal/目标证明和真实 Query/Describe：原调用 unknown 时 Activity 历史明确返回 unknown 且无决策，新请求因关闭配置拒绝，均不调度计划/工具/交付。严格 Replay 不新增任何调用或证据。SQL、当前 IAM/发布资格、输入准备/预算、外发、对象存储、计量仍是明确替身；没有提供方或生产数据库验收。本测试没有新增运行用 Workflow 或第二套状态机。

mypy **640 源文件**、Ruff、**642 文件**格式、严格资料基线、S0 冻结、OpenAPI/TypeScript 可复现、差异检查及密钥扫描通过。许可证检查 **380 Node / 89 Python** 通过。M2 历史回放/默认入口回归包含在软件全量中；本轮没有修改 Workflow 实现源或重录历史，也没有新增 API/前端。

初次局部 mypy 只传两个模块，因工作区源码未纳入而报未声明 typed；改用项目规定的全源码检查通过。初次测试误用了不存在的认证枚举，两次运行分别报错后改为实际 browser_session；busy 用例原预期忽略了关闭 inventory 的当前目标检查，已改为验证拒绝且零发送。新增原生断言最初误认为无副作用失败应进入补偿，实际仅准备即终止；更正后验证原 unknown 返回和零工具/交付，并严格回放通过。资料严格检查还曾在机器记录文件生成前启动，报该链接缺失；文件生成后已按顺序复验通过。这些失败均不计通过，没有调整产品门禁去迎合测试。

公开 Tokenization 能力尚不能直接替代完整聊天计量：[百炼文档](https://docs.modelstudio.console.alibabacloud.com/en/model-studio/text-generation)说明角色和模板边界也占输入 Token；[火山分词接口](https://docs.volcengine.com/docs/ark/tokenization-api?lang=en)展示的是文本分词。当前未取得这两个固定模型的完整聊天计量依据，不以字数/文本 Token 猜测并标记 includes_chat_framing。此项仍待完成，没有放宽冻结输入/预算上限。

没有读取、复制、输出、摘要或修改真实 `.env.m3`/Key；真实模型请求、费用均为 **0**。没有运行远程 CI。离线包和许可证报告保存在忽略目录 `.tools/m3-cognitive-composition-20261016/`。

## 遗留与下一步

继续补齐计划回读控制工厂及正式 Skill/Tool 执行、交付回执和权限/幂等闭环，同时落实当前账号/价格、完整聊天计量和费用资产。实际资金/输入登记、主备/修复/结算、补参/审批/接管/Continue-As-New、真实来源、三轮评测/比较、正式发布及浏览器仍待验证。实际评测启动入口保持关闭。

M3 未完成；24 项最终标准、500/100/30/1 元预算及 S8 另行授权保持。前端是否适合预览，以真实后台和用户流程可运行的证据为准；现在不启动预览或 Docker。
