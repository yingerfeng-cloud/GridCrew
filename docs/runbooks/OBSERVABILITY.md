# 可观测性

## 本地入口

- Jaeger：http://127.0.0.1:16686
- Collector 健康：http://127.0.0.1:13133
- Prometheus 格式指标：http://127.0.0.1:8889/metrics

API JSON 日志包含 correlation_id、request_id、trace_id、路由、状态与耗时。敏感配置使用 `SecretStr`，不得写入日志、Span、Workflow History 或普通错误详情。

## 追踪烟雾链路

1. 从健康页或 `python scripts/gridcrew.py smoke` 发起测试；
2. 复制返回的 `trace_id`；
3. 在 Jaeger 查询该 Trace；
4. 确认存在 API、Start/Run Workflow、Tool Activity 与 Artifact Activity Span。

Temporal 使用 SDK OpenTelemetry Interceptor 传播上下文。Workflow Replay 不重复执行 Activity I/O，Workflow 代码不添加非确定性业务日志。

## 指标

`gridcrew_http_server_requests_total` 与 HTTP duration 覆盖 API；`gridcrew_service_starts_total` 按 `service.name` 区分 API、Agent Worker、Tool Worker 和 Artifact Worker。若指标缺失，检查服务的 OTLP 地址、Collector metrics pipeline 和约 30 秒的导出周期。

M1 增加以下低基数指标：

- `gridcrew_authorization_decisions_total`：只使用 `result`、`actor_type`；
- `gridcrew_artifact_operations_total` 和 duration：只使用 `operation`、`result`；
- `gridcrew_events_backlog`、delivery outcome/failure/duration：只使用 `status`、`outcome`。

租户、Principal、Artifact/Event ID、文件名、Token 和文件正文禁止成为标签。持有 `system:diagnose` 的主体可在最小 Web 的“平台运行指标”区域，或通过 `GET /api/v1/system/observability/metrics` 查询 Collector 的真实导出样本；该 API 只转发 GridCrew allowlist 指标和 allowlist 标签，最多 500 个样本，不返回原始任意 Collector 内容。

异常验证至少产生一次授权拒绝和一次 Artifact 成功/失败操作，等待导出周期后查询指标；再用响应的 `X-Trace-ID` 在 Jaeger 查询对应 Trace。将测试用唯一敏感标记与 Collector 文本、Jaeger JSON、API 日志、Audit 和前端构建逐一比对，任何命中都阻止验收。

## M2 S6 Worker 子门禁

三类 Worker 新增原生双队列/自有 identity 的就绪探针、正常信号 drain、启动与同伴异常清理；真实 Collector 验证 `gridcrew_worker_poll_ready` 和 observation age，固定 `worker_role` 不包含执行标识。API 同时检查 smoke 和正式队列，健康不会驱动业务生命周期。默认上限、退出期限和实证命令见 [Worker 健康手册](M2_WORKER_HEALTH.md)。

实际 API/审批浏览器→固定递送→三个独立 Worker→operation/Artifact/Evidence/Audit/Outbox 的 Trace 和 command link 子门禁通过；增加实际 attempt/retry/duration，500点查询改为按名称公平采样，不让繁忙直方图隐藏健康。两代续Run、无客户端父Schedule和撤权拒绝交付已验证。SDK故障导出只读视图保留真实事件/状态，删除原异常正文/栈；标准/structlog/Core进入安全输出，致命异常仍自然非零。2026-09-29扩展组合25项零跳过通过。headerless标记仍可为独立有限根，不视作长等待Span。边界、命令、首次失败、引用和当前回归见 [M2追踪手册](M2_TRACE_OBSERVATION.md)。其余M2指标/告警、运行中fatal/递送保障及包含Temporal的协调灾备未完成，不能把子门禁当S6整体验收。
