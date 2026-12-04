# M3 S5 Temporal 追踪头边界修复

日期：2026-10-23。基线：`975c39a53952a4bbcbeb97f5229d8a1e996a9060`；分支：`codex/m3-limited-parallel-20261004`。

状态：实际 SDK 接线与定向软件／临时原生验证完成，M3 仍在 S5 实施，完整运行和隐私尚未验收。原存储探针／校准请求继续待原确认；本笔不执行该包，不重建身份或资金，不启动原业务服务、Docker、模型或前端。

## 原问题与实际修复

锁定的 Temporal Python SDK 1.30.0 中，`TracingInterceptor` 与 `TracingWorkflowInboundInterceptor` 分别使用默认 composite propagator，包含 W3C trace context 和 baggage。实际 SDK 反例确认：外部上下文的任意 baggage／tracestate 会进入 `_tracer-data` JSON。既有 `transport_span` 只接纳 traceparent，但不能约束所有 SDK 客户端、Activity 和工作流发送。默认 SDK 在没有可注入 span 时还会保留已有的同名头；Activity 解析不到父上下文时可能继承进程环境上下文。

新增可选 `gridcrew_temporal_workflows.tracing`，按 SDK 文档的双类扩展点配置同一 propagator 和专用头转换器，继续使用 SDK 的 span、extern、时间及 Replay 行为。只接受非零、规范小写的 version-00 traceparent 与 00／01 标志；保留 trace／span 标识和采样位，解码从新上下文开始，不继承 baggage、tracestate 或其他环境值。缺失／无效上下文使用不外传的固定私有标记，确保 SDK 的 Activity 作用域确实替换环境上下文。

专用转换器仅处理 SDK 预留头：JSON 4 KiB、深度 4、节点 32，精确 encoding 元数据；重复键、非有限数、错误编码／类型、过深或超大输入均退为无父追踪，不使业务任务失败，也不回显原值。编码只产生 traceparent。业务 payload converter、其他应用头及原始 protobuf 不改写。

客户端和 Continue-As-New 总是先去掉原同名头；工作流发送在 SDK 不建 span 或 Replay 时也先清理该头。单独覆盖 SDK update-with-start 在无 span 时不覆盖 update 头的路径。没有猴子补丁或全局 propagator 替换，不新建执行／授权内核。

API、Agent／Tool／Artifact Worker、Dispatcher 共五个正式连接入口改用该扩展；既有独占追踪复验脚本与 M2 Trace 集成、M3 原生 Task 测试同步接线。原 SDK 仅保留在明确的旧行为／出口隐私反例中。模块不从确定性包 facade 导入；实际子进程拒绝所有 OpenTelemetry 导入后，原 Workflow facade 仍能导入。原主机已有 SDK／OpenTelemetry 依赖，正式依赖及锁未改变。

## 修改与验证

修改包括新追踪模块、两个专项测试文件、五个正式连接入口、两项入口装配测试和上述三个复验／原生测试接线。文档索引、当前阶段及本记录同步更新；逐文件字节摘要、实际命令及原件见[证据清单](evidence/m3_s5_trace_header_boundary_20261023.json)。

最终 Python／运行来源 SHA：`6e8f3468edd012c618fcb9a5be941a344cfa2187f6e5644f2c1cebcd7b642550`。**140 项唯一测试通过，0 失败、0 跳过**：106 项入口、解码、原 SDK 反例、业务头保持、可选导入及既有追踪／出口隐私；34 项临时本机 Temporal／Replay，包括 5 类新旧头组合、27 项既有 M3 Task，以及 M2 smoke／审批流程。

五类组合为新客户端／新 Worker、旧客户端／新 Worker、完整旧 SDK 历史经新 Worker Replay、无效超大旧头、无父且不建 span。实际运行跨 Activity 重试、本地 Activity、子流程、子流程／外部信号、客户端信号／query／update 及 Continue-As-New。直接检查三个原生 Run 的完整 protobuf 头，核对每个新预留载荷只含 traceparent、Activity 环境无 baggage／tracestate、正常业务头保留。旧输入／控制头保持原字节；Replay 不再次执行任何 Activity，也不新增 span，历史原件逐字节保持。

全仓 mypy 1,403 个来源、Ruff 与 1,809 个文件格式检查通过；OpenAPI／TypeScript 可重现，20 项 S0 冻结来源保持。严格资料与密钥检查及原件摘要登记在证据清单中。本笔没有前端实现或契约变更，未把上轮前端检查算作本笔结果。

开发失败原件保留：第一批纯头测试 32 通过／1 失败，原因是仅含数字的测试 ID 转成大写后仍为合法原值，已改用真正非法的大写十六进制；首次单文件 mypy 因工作区 editable 包缺少独立 stub 而拒绝，最终采用全仓真实来源检查。原生测试中未绑定 Activity 方法及展开后的 ClientConfig 丢失类型信息，现使用真实 Activity 名、返回类型和保留 TypedDict 的配置副本，未添加忽略。两项后续断言错误分别是假定信号一定有发送方 link，以及假定缺失父上下文时也会存在 CAN 头；已依据原 SDK、实际 History 和下述限制修正，没有放宽产品边界或伪造上下文。

首轮严格资料检查还发现本记录新引用的证据清单尚未落盘，因缺少该文件失败；现先组装清单，再执行最终严格检查，原失败回执保留。

## 遗留与下一步

本临时链路原始 History 的三条 received signal 头均为空，实际 handler span 沿工作流父上下文但没有 sender link；本笔未确定其具体来源，也不据此声称完整信号发送方关联已通过。无效父上下文时，SDK 允许 orphan span，CAN 不虚构父标识。真实环境的完整 Trace／信号关联和采集窗口仍需验证。

本笔约束五个正式入口的 SDK 预留 trace header，不证明所有自定义业务头、Nexus、memo／marker／search attributes、原生 identity、Failure、全部 Activity／子链内容或全进程输出窗口都已完成隐私取证，也不能清除旧 History 已保存的文本。未改 `privacy_and_scope` 判定，不能因此生成整例通过或发布资格。

下一步继续其余原始 History 字段与实际来源语义绑定、完整日志／Trace／指标输出窗口及采集归档授权；既有真实主备／计量、有界校准、三轮真实评测、业务浏览器和 S6—S7 继续待完成。S8 仍需独立授权，冻结任务书、架构、预算和依赖不变。
