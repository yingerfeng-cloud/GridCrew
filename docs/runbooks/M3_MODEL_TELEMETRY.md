# M3 模型物理交换观测

正式 Agent Worker 的认知工厂现接入 `ObservedModelTransport`，在既有 Model Gateway 的一次传输周围采集 Span 和指标。目标／凭据解析、完整消息计量、预算、发送事务、原件归档和持久回执仍由原服务处理；观测代码不发送额外请求，不配置重试或切备。

## 来源与含义

Span 名称为 `gridcrew.model.exchange`，继承当前认知 Activity 的实际父上下文，只记录受过滤的 UUID、固定提供方、尝试号和有限结果。`received` 表示取得匹配目标的候选协议响应；后续语义验证、Task 结果、Evidence 归档及账单确认需分别核对。

结果还包括 `rate_limited`、`http_error`、`invalid_response`、`unknown`、`cancelled` 和 `interrupted`。超时／连接未知和取消异常按实际路径记录；观测组件失败只保留固定日志事件，不覆盖原返回／异常或扩大重发资格。

| OpenTelemetry 指标                 | 类型／单位        | 含义                                                                                                            |
| ---------------------------------- | ----------------- | --------------------------------------------------------------------------------------------------------------- |
| `gridcrew.model.exchange.attempts` | Counter／attempt  | 既有传输方法的一次进入，按 provider／outcome 分组；提供方是否实际接收请求仍查原发送与回执                       |
| `gridcrew.model.exchange.duration` | Histogram／秒     | 此次传输及协议观察耗时，不包括后续 SQL／对象存储的持久化时间                                                    |
| `gridcrew.model.reported.tokens`   | Histogram／Token  | 提供方实际报告的 input、output、cached_input、reasoning_output 分字段样本；已知零保留零                         |
| `gridcrew.model.usage.unknown`     | Counter／缺失字段 | 未报告的 Token 字段单独计数，token_kind 维度保持；缺失值不生成零 Token 样本                                     |
| `gridcrew.model.reported.cost`     | Histogram         | 规范化协议若提供金额则保留 actual／estimated 和币种维度；金额浮点样本仅供观测，资金事实以原账本与 Evidence 为准 |
| `gridcrew.model.cost.unknown`      | Counter／exchange | 没有可用金额来源的交换；当前两家规范化协议费用为 unknown，因此不会据此生成已确认费用样本                        |

指标标签仅为固定 provider／outcome／token_kind／cost_status／currency。tenant、Task、call、receipt、模型名称、端点、凭据引用和原文不作为指标标签。指标是本进程的最佳努力观测，重启／导出失败可能缺失；恢复或 Replay 不通过重复模型请求补齐观测，结算仍依原回执和账本进行。

## 私有读取边界

现有 `/api/v1/system/observability/metrics` 的 `system:diagnose` 仍按所选租户授权，默认解析会排除全部新增模型汇总。没有新增允许浏览器开启这些指标的参数，也没有扩大接口权限。

受控运维代码可使用 `parse_gridcrew_metrics(payload, include_model=True)` 或同名查询适配参数，读取已有私有 Collector 来源。这个选项只选择解析范围，不是 IAM 凭证；不得直接把跨租户用量／费用汇总接入租户接口。解析严格核对指标名、有限维度、重复／额外标签和直方图边界，错误样本整项拒绝。当前 Compose 的 Agent 服务与完整 Collector 元数据明确匹配，进程 instance UUID 不进入返回标签。

项目锁定 Collector 0.157.0 的[官方命名规则](https://github.com/open-telemetry/opentelemetry-collector-contrib/tree/v0.157.0/pkg/translator/prometheus#metric-name)将点号规范化、秒单位附加为 seconds、Counter 附加 total，并去除花括号内的计数单位。对应读取包含 `gridcrew_model_exchange_attempts_total`、`gridcrew_model_exchange_duration_seconds_*`、`gridcrew_model_reported_tokens_*` 等有限名称。

本次仅验证了进程内 OpenTelemetry、真实本机 Temporal 与协议软件端口及解析边界，未启动远程 Collector／Jaeger／Prometheus。完整运行与验证限制见[执行记录](../tasks/GridCrew_M3_S3_模型物理交换观测执行记录.md)；模型生成和前端预览保持关闭。
