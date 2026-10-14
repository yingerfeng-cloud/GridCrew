# M3 S4 持久 Gateway 与有界认知 Activity 执行记录

日期：2026-10-15；输入提交 `b9127e6`。本轮把既有发送/回执/决策生产者串入有界认知步骤。前端与 Docker 继续暂缓；没有启动替代 PostgreSQL。这里只交付和验证相应软件/原生 SDK 组合，不签完整 S3、S4 或 M3 通过。

## 修改文件及行为

- `packages/py/contracts/src/gridcrew_contracts/cognition.py`：紧凑的持久调用引用和认知结果，区分 candidate、failed、unknown、busy，校验原调用/回执/决策引用对应；不含模型原文或 Task 状态命令。
- `packages/py/application/src/gridcrew_application/model_invocation.py`、`packages/py/persistence/src/gridcrew_persistence/model_invocation.py`：既有 Sender、SQL Journal、观察生产者的统一编排入口，没有第二套调用账本、预算或 HTTP 实现。每次先注册/复核真实操作和当前授权，再领取尚未发送的 claim；已有回执从存储重验后复用。sending/unknown 只返回对账事实，不抢占、不重新 POST；未过期 claim 返回 busy；过期且确未发送才允许新 fence，仍受原 Task 总尝试数、预算和截止时间限制。
- 已保存回执核对租户、请求、尝试、摘要与原观察字节。同标量回执但模型内容不同也必须视为矛盾，不挑最后一个“成功”。等价重复观察复用原首个回执；超过有界读取数量交回对账。当前新调用使用固定已验证主模型，不宣称已完成备用路由或修复。
- `packages/py/persistence/src/gridcrew_persistence/agent_decision_evidence.py`：增加紧凑 invocation 到现有决策生产者的适配，继续从原件重建/核验，不接受调用者传 validity 或候选正文。
- 新包 `packages/py/agent_runtime/`：实际 LangGraph StateGraph 固定为 Gateway 调用→决策验证两步，单次调用及递归上限、单任务内并发 1、有界截止时间；无持久 checkpoint、cache、store、interrupt、工具或任务调度。返回 Evidence 引用，不把 rationale、参数和模型原件放入 Temporal History。失败/未知/占用状态跳过决策，不在图内重试、切备或修复。
- 自动追踪在本次上下文禁用，清除继承的远程 tracer/collector 并在退出时恢复；显式空 callbacks、关闭 parent/replicas。旧版或全局调试/verbose 配置拒绝执行，避免改动其他任务的全局设置。测试在环境 tracing 打开、继承 tracer 存在的情况下确认不构造远程追踪客户端。
- `workers/agent/src/gridcrew_worker_agent/cognition.py`：实际远程 Activity，检查类型/队列、尝试与心跳/执行时限；仅发技术心跳。取消传递至 Sender 以留存 unknown；身份/输入/校验/截止错误不自动重试，基础设施故障最多交由原生策略一次重试。异常边界隐藏原始细节。
- `workers/agent/src/gridcrew_worker_agent/main.py`：可注入认知服务时才增加独立两槽 Activity poller、对应健康探针和已有统一关闭；默认 M2 两个 Workflow poller 保持。**CLI 尚未装配生产认知服务**，不能因可注入而声称实际模型已开通。
- `packages/py/temporal_workflows/src/gridcrew_temporal_workflows/model_execution.py`：将准备阶段的认知队列名修正为冻结设计的 `gridcrew.execution.cognition.v1`；该认知队列尚无生产使用。原生 Query/Describe 与 pending activity 的尝试/上限/取消核对保持，没有改变 Task Workflow、M2 Activity 名称或历史。
- `tests/architecture/test_import_boundaries.py`：仅 agent_runtime 可导入这三项图/追踪控制库，其他核心包继续禁止；runtime 自身禁止直接 HTTP、数据库、Temporal、模型和工具适配器。它只调用 Gateway 端口。

## 依赖与冻结

新增第一方包按既有 M3 架构设计命名，不新增进程类别或服务。它直接引用已批准且已锁定的 LangGraph 1.2.12、langchain-core 1.6.6、LangSmith 0.14.4；后两项用于关闭/隔离框架追踪，未启用远程服务。Agent Worker 增加 runtime/application/contracts 的明确第一方依赖，保留原 LangGraph 精确声明。

离线 lock/sync 成功。新锁只增加这一包、workspace/worker 的上述依赖边及声明；**91 个原第三方记录（含来源、版本与文件 SHA）全部相同**，其他原包不变。原锁存于 `docs/tasks/evidence/m3_s4_before_agent_runtime_20261015.lock`，精确增量见 [lock 记录](evidence/m3_s4_agent_runtime_lock_extension_20261015.json)。S0 校验器按完整 TOML 比较这一确定增量，并继续验证原三段采用链；没有替换原 20 源冻结摘要或改写获批配置。新增反例检查远程来源、额外 SDK、浮动约束与宽泛许可声明不能通过，修改外层 SHA 也不能绕过。

## 验证与真实限制

新增 **53 项**：持久 Gateway/完整图组合 14、图及追踪隔离 16、Activity 边界 14、真实 SDK 2、架构 1、精确锁反例 4、Worker 注册 2。最终后端软件全量 **1932 passed / 267 deselected**，32.42 秒，0 skip；保留一个 Starlette 既有弃用提示。267 项完整环境用例未运行，不算通过。

原生探针真实启动既有本地 Temporal 测试服务器，注册实际 CognitiveActivities 和 StateGraph：

1. 第一次在原响应已落库后注入基础设施故障；第二次原生 Activity attempt 复用同一发送/回执，MockTransport POST 总数 1、持久发送尝试总数 1，随后返回校验证据。Graph 不负责原生重试。
2. 原生 Replay 不再次执行图/Gateway/HTTP，回执及证据数量不变，History 不含模型目标说明正文或注入的私密故障文本。
3. 取消在途 HTTP 后，真实 Sender 保存 unknown 观察/回执并传递取消；无决策证据、无第二次请求。

这些组合真实运行 SDK、图、HTTP 编码、Journal、当前授权计算、输入/响应与决策生产者，但 SQL、准备/分词、账户资格、部分服务使用显式替身，HTTP 是 MockTransport；不是正式 GridCrew Task、真实 PostgreSQL、真实模型、费用或业务交付实证。Native pending proof 在相应探针中连接真实 Query/Describe，没有用数据库状态代替它。

首个组合用例暴露测试夹具误用 slots dataclass `__dict__` 和预消费 HTTP 响应，已改为 replace/有界异步流；未放宽生产传输。首次原生用例还暴露 SDK Activity Info 的 retry_policy 可为 None，尽管服务端已设置最大次数；已撤回错误的“本地字段必须存在”判断，保留原本已有的服务端 pending maximum_attempts=1/2 及本地 attempt≤2、时限/心跳检查。复验两项原生通过。类型/格式检查指出的夹具和测试声明问题已修正，原失败保留。

mypy（含 migrations）586 源文件、Ruff 与 588 文件格式通过；六个包离线 sdist→wheel 成功，九个生产模块字节与源码一致；OpenAPI/TypeScript 可重现且字节不变，前端锁不变，严格基线、S0 冻结、安全及差异检查通过。没有新增迁移，head 仍为 0033，未执行数据库迁移。主要日志在 `.tools/m3-cognitive-runtime-20261015/`，原生专项复验在 `.tools/m3-cognition-native-check.log`，源码摘要见[机器记录](evidence/m3_s4_cognitive_runtime_20261015.json)。

未读取或修改 `.env.m3`、真实 Key 或私有预览配置。提供方实际请求/费用为 0；没有 Docker、替代数据库、真实对象服务、前端、真实评测、发布、部署或远程 CI。

## 下一步与门禁

下一步实现实际 Task 的 M3 认知分支、准备操作/预算请求的受控 Activity 和服务工厂，再接真实 Skill/Tool 调度与原有补参/审批/取消。当前图只处理一个已具备真实预留引用的 ModelCallRequest，尚未完成 AgentRun/SkillRun、repair 上下文、备用路由、累计计划执行/记忆、交付与生产发布。

真实发送还必须具备精确完整消息计数器、实际账户/报价及固定引用、真实存储/IAM/执行环境。候选可检查不代表已准许执行；正式 Task 生命周期仍唯一归 Temporal。完整主备、三轮评测、恢复、新克隆/空卷、浏览器及 S7 候选尚未通过；24 项最终标准、500/100/30/1 元预算、Docker/前端暂缓和 S8 另行授权保持。M3 目标继续执行。
