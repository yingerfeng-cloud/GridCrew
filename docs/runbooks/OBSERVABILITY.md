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
