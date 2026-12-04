# M3 S4 Activity 追踪与指标采集执行记录

日期：2026-10-22。输入提交 `222f3a013770a767d71b25b5988d62e4f0cd77c5`，分支 `codex/m3-limited-parallel-20261004`。本轮补齐 M3 实际 Activity 的观测接线，落实任务书 M3-21 的一部分；M3 与各阶段完整运行门禁仍未通过。

## 修改文件与行为

- `workers/agent/src/gridcrew_worker_agent/main.py`：认知、评测和发布三个 Activity Worker 共用现有 `ActivityObservationInterceptor`，接入现有 tracer／meter；两个 Workflow Worker 不安装 Activity 拦截器。
- `packages/py/temporal_workflows/src/gridcrew_temporal_workflows/activity_observation.py`：补齐认知、评测、发布以及 Agent 交付、补参、审批、接续和补偿等有限操作名。只从类型化契约的固定字段、最多四层固定嵌套中提取 UUID；模型上下文仅在实际 owner_type 为 task 时映射 Task 引用。成功返回后补充实际返回的 call／receipt／Evidence 等引用，不读取原文、字典内容或任意序列。
- `packages/py/observability/src/gridcrew_observability/privacy.py`：逐项允许上述固定操作、已注册 SDK Activity／Workflow 类型及新增 UUID 引用。原来已有的 plan／capability 名称也能通过导出过滤；任意后缀、内容和未知名称继续过滤。
- 测试：新增 `tests/test_m3_activity_observation.py`；补充 `tests/test_m2_worker_startup_cleanup.py` 的实际启动接线断言；`workers/agent/tests/test_task_agent_native.py` 增加四个明确标注软件边界的原生场景。

只复用现有 Activity 指标 `gridcrew.activity.attempts`、`gridcrew.activity.retries` 和 `gridcrew.activity.duration`。标签仅为有限 operation／outcome，不将 tenant、Task 或调用 UUID 作为指标标签。Span 继承当前 SDK RunActivity 父上下文，引用用于关联和排错，不授予执行权限、不保存生命周期事实。

`completed` 表示 Activity 函数返回，不能解释为模型响应有效、费用已结算、评测通过或发布成功。软件正向专门包含 unknown 模型结果和 failed 发布门禁，保留原结果且只记录实际 Activity 返回；不会制造 ModelCall、Token、成本或业务成功计数。未知回执、预算拒绝和真实 Token／成本的完整专用指标仍待完善。

没有新增依赖、迁移、队列、审批规则或执行内核，没有改变 Workflow 命令、模型发送门禁或任何实际环境配置；因此本轮不新增架构决策。

## 验证结果

| 范围          | 实际结果                                                                                                                         |
| ------------- | -------------------------------------------------------------------------------------------------------------------------------- |
| 相关软件回归  | 213 项通过，0 skip／0 unexpected；覆盖隐私导出、引用提取、三类结果／异常、现有可观测性、启动／清理、认知与架构边界               |
| 本机 Temporal | 四项通过：成功、Activity 原生重试、原生取消、取消期间来源拒绝；均执行真实 SDK／服务、父 Span 关联和原 Task History 的严格 Replay |
| 旧 History    | 五项通过；两个旧 M3 History 及三个接续场景的六份父／子 History 严格 Replay，保留三条已有转换／沙箱警告                           |
| 类型与格式    | mypy 1253 源、全库 Ruff 与 1602 文件格式通过                                                                                     |

新原生场景使用实际 Task Workflow、认知 Activity、计划／能力读取和交付代码；SQL、IAM、消息计量、模型响应、工具实现及存储仍是明确的软件端口。每例 Replay 前后模型请求、工具调用、Evidence、业务事件、能力登记和观测 Span 数量保持不变。真实 SDK 和内存导出验证不代替远程 Collector／Jaeger／Prometheus 或完整部署验收。

原命令、退出码、JUnit、私有日志与逐文件摘要见[机器证据](evidence/m3_s4_activity_observation_20261022.json)，原件位于 `.tools/m3-activity-observation-20261022/`。严格资料基线、S0 原 20 源冻结、秘密扫描及差异检查以其中实际退出状态为准；重复轮次不累加为新用例。

## 真实失败及修正

- 首轮软件组合为 209 通过／4 失败，失败均为沙箱拒绝绑定临时 `127.0.0.1` 健康端口。获工具审批后按原用例复验，213 项全部通过；没有跳过或修改健康检查。
- 首轮原生两项通过／一项失败。原断言把“Workflow 已取消”当成 Activity 必然抛出取消异常；实际来源核验先拒绝迟到执行，Activity 因此失败。保留并明确断言该真实拒绝，再新增收到原生取消异常的独立场景，四项最终通过；没有修改业务拒绝或把失败改记为取消。
- mypy 先发现测试指标点联合类型与可空 SpanContext 未收窄；补齐实际类型断言及非空检查。Ruff 导入／行宽修正，原始失败日志保留。

## 遗留与下一步

继续完整 Worker CLI／运行资产、模型完整消息计量和真实主备／费用验证，再完成至少四候选的 720 case-run、浏览器和 S6—S7 全量。此次只补齐实际 Activity 的基本追踪和指标，不签署 M3-21 或任何整阶段通过。

前端已有员工装配、Registry／策略／知识、评测／版本对比、发布／空间治理、正式 Task 和 Schedule 功能界面，入口为 `/account`，经身份会话调用实际 API。当前以功能表单和管理面板为主，视觉完善和完整浏览器闭环未完成；最近前端验证记录仍为 47 文件／457 项及构建通过，见 [Schedule 执行记录](GridCrew_M3_S5_Schedule未决控制安全停止执行记录.md)，本轮未重跑前端。

前端预览仍按用户要求保持关闭。此次未启动 Docker、真实 PostgreSQL／OIDC／S3、真实模型或账单请求，也未运行远程 CI；原预算、模型开关、待决校准和 S8 授权边界保持。
