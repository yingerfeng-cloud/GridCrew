# M2 任务与命令追踪子门禁

本手册记录 S6 的实际 API/审批浏览器、固定递送、三个独立 Worker 进程、Artifact/Evidence/Audit/Outbox 追踪子门禁。S6已单独提交 `614c130`，证据见[最终S6引用](../tasks/evidence/m2_s6_final_gate_references.json)；S7完整实施合取已通过并随阶段提交冻结候选，见[执行报告](../tasks/GridCrew_M2_执行与验收报告.md)。本手册不是灾备介质或独立验收，S8尚未执行，下文阶段未完记录为当时历史。

## 追踪边界

- API 只接受有界的 W3C version-00 `traceparent`，拒绝零 ID、错格式及任意扩展；不继承 baggage、tracestate 或任意请求头。保存的是当前实际 API Span 的上下文，不是把 `trace_id` 字符串伪造成 Span。
- `AuthorizationSubject`/`ActorContext` 的可选上下文仅作观测元数据。授权后带入既有 hash 覆盖的固定 start/update 递送 JSON；业务 Task/command 摘要、幂等键、审批规则和 Workflow 输入契约不因此改变。
- dispatcher 在真正调用 SDK 的有限 `gridcrew.temporal.dispatch.start/update` Span 内提取持久上下文；旧记录缺失或与 trace_id 不一致时创建真实新根，不借用另一任务的当前 Span。实际返回后记录 namespace/workflow/run 或命令处理结果；失败/未知不写成功。
- 保留锁定 SDK 的正式 `TracingInterceptor`，没有迁移到 experimental Plugin。SDK 的 Workflow Span 是有限事件标记，通常零耗时，不能当作 Workflow 全生命周期耗时，也不把一天等待保留为不结束的 Span。
- 新的 Activity-only observer 位于 SDK 边界，不运行在 Workflow 沙箱内、不执行 I/O、不改变 Workflow/Activity 参数和返回值。固定已注册名称映射为有限 operation；只摘取契约中真实 UUID 和原生 execution references，禁止序列化 values、reason、content_summary、文件正文或整个 DTO。
- `gridcrew.activity.*` 片段只覆盖真正执行的 Activity attempt，返回后关联实际 operation/output Artifact/Evidence。审批命令是独立 HTTP Trace，SDK Update handler 用真实 link 关联原 Workflow Trace，而不是把后来的人工作业塞进一个永久等待 Span。
- Audit/Outbox 仍是实际事务内的业务/传输事实，通过其原有 trace_id 与 Task/command/operation 引用关联；不产生虚假的 SQL 提交片段，不把日志或 Span 当作业务事实。

## 指标与日志

`gridcrew_activity_attempts_total`、`gridcrew_activity_retries_total`、`gridcrew_activity_duration_seconds` 只由实际 Activity 回调采集。retry 来自原生 `activity.info().attempt > 1`，不是 SQL attempt_count 推测。instrument 标签只有固定 operation、completed/failed/cancelled outcome；tenant/task/command/run/operation ID 只能作为 Trace 引用，不是指标标签。

受控运维查询增加精确 `gridcrew_activity_` 前缀，仍限制响应 1 MiB、返回 500 点、安全标签。超过 500 点时按 metric name 公平取实际样本，最多 64 个名称、每名称有界缓存，避免大量 HTTP/直方图点隐藏 Worker/重试。没有聚合伪造或缺失补零；完整指标后端与有界运维视图不同。

新的 metric adapter 异常不替换 Activity 的真实返回/异常，只输出固定无原始异常文本的观测不可用日志。SDK HTTP 客户端的 info/debug 原 URL 日志被收紧至 warning，防止 OIDC state/nonce/session code 输出；API 仍使用路由模板。日志不缓存已停止 runtime 的输出流。测试 capture 自己恢复输出，不关闭下一个用例的日志流。

## 实际验证

在已核实的 `gridcrew-m1-m2s3` 四个回环服务和 `gridcrew-m2-s6-observability` Collector/Jaeger 上，使用锁定 Node/pnpm/Python：

```bash
GRIDCREW_TEST_OTLP_ENDPOINT=http://127.0.0.1:14317 \
GRIDCREW_TEST_OTEL_METRICS_URL=http://127.0.0.1:18889/metrics \
GRIDCREW_TEST_JAEGER_URL=http://127.0.0.1:26686 \
python scripts/verify_m2_s5_existing_project.py \
  --project gridcrew-m1-m2s3 \
  --database-name gridcrew_test_s4_regression_20260927 \
  tests/integration/test_m2_trace_delivery.py \
  tests/integration/test_m2_worker_health.py
```

2026-09-28 上一轮 API/浏览器与健康子组合 `8 passed, 0 skipped, exit 0`（51.34 秒），包含：

- 两个专属空 UUID 库、两个新原生 namespace，迁移前采用既有 bootstrap 权限，迁移后的 append-only REVOKE 保持有效；不扫描/操作保留回归库的未完成任务。
- 实际 OIDC 双主体；HTTP 创建、变更追踪上下文的同键重复请求不改变原递送；真实父 Workflow/审批子 Workflow 的等待、命令和完成，以及父 History Replay。专项失败 fixture 接续另核验原父子两份 History Replay。
- 现有双用户审批 UI 的真实登录、提交、刷新、退出和重登；不是静态页面或新的任务创建 UI。初始 Task 由真实 API 创建，审批由真实浏览器提交。
- 等待时原生 Query 为 waiting_approval、Describe 未关闭、无成果，API/递送 Span 已在真实 Jaeger 结束。SQL 最近 Activity 投影此时可以仍为 validated，不能用它伪造完整 Workflow 等待状态。
- 最后两个 Task 各一份真实成果/Evidence，S3 字节 SHA-256、实际 operation/Run、8 条 Audit 和 8 条 Outbox 关联一致；原 Trace 28 个片段，独立命令 Trace 3 个片段，实际 link 可查。
- 受权 API 指标查询为200，Collector 实际接收 attempt failure/completion/retry；三个真实 Worker 正常退出为0、就绪1→0，以及在途 drain/初始化失败门禁。
- 输出和 Jaeger JSON 不含本轮正文敏感标记、实际 S3/OIDC 密钥或 OIDC URL 参数；新增片段的异常测试不导出原异常消息。

该轮成功的只含引用证据见 [运行引用](../tasks/evidence/m2_s6_trace_references.json)。本机原生 namespace 保留一日，Jaeger 为本轮运行服务；引用文件不是 History 归档，也不承诺这些临时后端永久保存。

前两次等待断言失败留下的两个原 Task 由 `verify_m2_s6_owned_trace_resume.py` 在静态限定库/Task/Run/namespace 上经真实 OIDC 和正常审批完成，原 Run/父子 History/成果哈希均核验。无取消、删除、降级、状态改写或替代 Task。初始化失败的空库也保留；该脚本不是通用恢复入口。

## 续 Run 与无客户端父的 Schedule

2026-09-28 新增真实路径：8 轮退回补参/追加 revision 后自然 Continue-As-New；同一个 Task/workflow_id、两代真实 Run、16 条中间 HTTP 命令 Trace、追加执行链和逐 Run Replay，实际同一成果字节/hash。SDK 的真实 `_tracer-data` 头贯穿两代 Run；两个有限 RunWorkflow 标记均带真实 run_id，不新增 Workflow 观测 I/O 或长等待 Span。

Agent 采用锁定 SDK 的 `always_create_workflow_spans=True`，使没有客户端追踪头的原生 Schedule 也生成真实有限事件标记。该选项不会创造客户端父；headerless RunWorkflow 标记和 StartActivity 可各有独立真实根，缓存重放后也可能成为独立根。它们用真实 Schedule/workflow/run 引用关联，不能假称所有事件天然属于一条永久 Trace。

Schedule start Activity 从真实当前 Span 带入可选观测元数据，经过原 TaskService 的授权后保存到固定 start transport。由此实际 schedule.start → Task start/Workflow/Activity → Artifact/Evidence 同 Trace；Audit/Outbox 的实际 trace_id 与该运行关联。没有上下文时保留旧 run_id 相关引用，不按执行 UUID 伪造父 Span；原 occurrence key、业务幂等与固定版本不变。

headerless 根标记通过真实 Jaeger v3 查询，精确 service/operation/workflow/run 条件、10 分钟时间窗与20深度、1MiB上限；读取的是实际返回的 Trace ID，再核验原 UI Trace。旧 search 路径在锁定服务返回404，未更换依赖或虚构根。参数及流式 OTLP JSON 依据 [Jaeger 官方 QueryService 定义](https://github.com/jaegertracing/jaeger-idl/blob/main/proto/api_v3/query_service.proto)，并以本机锁定服务实际响应复验。

实际高风险定时审批暴露原交付复核把 requester 硬编码为 human 的缺陷。现在从同租户 membership/Principal 事实解析当前 human/service 类型，再经原授权 reader 检查 active membership、服务身份、现有 grants/scope；审批人仍只能以 human 独立复核。没有信任请求体 actor_type，没有新权限、策略放宽、迁移或契约字段。配套软件边界只证明授权调用，不作为真实交付；实际正例核验成果，等待期间禁用服务身份的真实反例则核验原 Task Failed、包装流程按真实失败结束、S3输出对象404、零 Evidence、拒绝审计和 Replay。

两个前次失败断言/旧缺陷留下的包装 Run 由 `verify_m2_s6_owned_schedule_close.py` 静态限定处理。它只让正常 Worker 继续原包装流程观察已 Failed Task，再按实际关闭事实对账；保留原 Failed Task/Run，不以新任务或 Reset 冒充原 Task 恢复。组合门禁、最后运行引用与资源清单见实施计划第13节；不替代 S6 全量门禁。

最后组合使用相同既有隔离入口与三个真实观测 endpoint，依次指定 `test_m2_trace_delivery.py test_m2_worker_health.py test_m2_worker_upgrade.py test_m2_continue_as_new.py`。首次1 failed/15 passed（170.39秒），仅因查询时尚缺最后 task.record；同一 Trace 后续只读核验为190片段。改为有界等待全部必需片段后，复验 `16 passed, 0 skipped, exit 0`（110.84秒），包含软件 metadata 边界和上述真实路径；不会把该软件边界当作交付证据。既有成果/审批/Schedule/服务身份五文件回归 `36 passed, 0 skipped, exit 0`（193.07秒）。两组均保留2个上游 websocket 弃用提示。最新 [实际续 Run/Schedule 引用](../tasks/evidence/m2_s6_run_schedule_trace_references.json)记录真实 Task/Run/Trace/成果和拒绝执行，不覆盖旧失败记录，不是候选或灾备证明。

## SDK 故障隐私与进程边界

唯一OTLP exporter先建立只读导出视图：保留原Trace/Span/parent/link ID、时间、kind、状态码和有限已注册操作/执行引用，删除异常正文/栈、status.description、未知event/attribute及TraceState。原SDK Span和业务异常不修改，下游export失败仍为失败，不得吞掉异常制造成功。标准日志不格式化任意message/args/extra，structlog默认拒绝未知字段。SDK Core显式缓存Runtime通过官方LogForwardingConfig进入同一安全输出，仍保留WARN/ERROR，不替换default Runtime。

启动Settings验证隐藏输入环境。未捕获致命异常输出固定事件及有限类别，仍自然非零；仅该hook释放已结束异常链帧/循环引用，避免SDK对象留到解释器终结阻断退出。正常业务异常和History不走此清理。真实超时及修复见实施计划，不将强杀或延长期限视为成功。

`test_m2_fault_trace_privacy.py`使用独立一日namespace/queue、真实锁定SDK/Worker进程与Collector/Jaeger，覆盖重试、Activity/Workflow/Query/Update失败、validator拒绝、服务端超时和已启动Activity取消，以及uncaught非零。保留原输入/失败History、严格Replay和真实终态，核验实际异常event和日志无合成正文标记。Update失败/拒绝不等于Workflow失败；锁定SDK completed-span仅record_exception、不自动ERROR，检查不得伪造状态码。此fixture不创建正式Task/Artifact/Evidence，不能代替正常业务交付。

2026-09-29故障专项9项、故障/健康组合15项零跳过通过；扩展为故障/正常追踪/健康/旧源/续Run五文件组合25 passed/0 skipped/exit0（125.87秒）。真实业务成果hash/审计/Outbox、撤权零成果、两代Run、浏览器和正常Worker退出全部复验。既有业务回归和当前最终全仓尚在收口，见实施计划及 [故障增量运行引用](../tasks/evidence/m2_s6_fault_trace_references.json)。引用不是完整History归档或永久后端保留承诺。

最终同一隔离入口既有五文件业务/浏览器回归36 passed/0 skipped/exit0（219.73秒）；当前全仓346 Python与15前端及格式/类型/安全/基线通过。只读128个正式Task Run与11个包装Run全关闭、SQL一致，11个Schedule暂停；44个基础设施故障Run全关闭，首次失败Query自然TimedOut保留，不作为成功恢复。六验证服务健康，无本轮测试进程遗留；全部事实/History保留供后续S6。最终统计同样写入新增引用，不承诺临时后端永久保留。

## 未完成范围

正常续Run与无客户端父Schedule关联、SDK故障隐私已有扩展组合验证；其余M2积压/等待/投影落后/补偿/告警仍待验证。运行中fatal、dispatcher/publisher保障及包含Temporal主/Visibility的协调停写备份、空目标恢复仍未完成。S6不提前提交，不进入S7/S8/M3。
