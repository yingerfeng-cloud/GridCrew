# M2 Worker 就绪与正常退出

状态：S6已单独提交 `614c130`，Worker健康与阶段合取证据见[最终S6引用](../tasks/evidence/m2_s6_final_gate_references.json)；S7完整实施合取已通过并随阶段提交冻结候选，见[执行报告](../tasks/GridCrew_M2_执行与验收报告.md)。本手册不是灾备介质或独立验收，S8尚未执行。Temporal 和 SQL 的执行权威分工不变，没有新增业务状态机或依赖版本。

## 就绪证据

三类 Worker 都在本进程内部 `127.0.0.1:9101` 提供两个只读 GET：`/health/live` 反映进程生命周期，`/health/ready` 要求本进程的全部 SDK Worker 正在运行、实际 Temporal 健康检查成功，以及 smoke/正式两条队列都存在本进程 identity 的近期原生 poller。Tool 额外检查 PostgreSQL SELECT 1；Artifact 额外检查 PostgreSQL 和 S3 bucket。健康探针不写 Task、命令、步骤、Schedule 或投影，也不推定任何业务终态。

原生 poller 时间最多 90 秒、未来时钟偏差最多 5 秒；空时间、旧记录和其他进程 identity 不算本进程就绪。每次探针最多 6 秒，默认间隔 5 秒；观测过期或失败返回 503，不能以 PID 存在、历史 poller 或未知数据冒充成功。API 的三个 Worker 依赖状态并发读取六条队列，要求每组 smoke/正式队列都有近期原生 poller；它是集群队列观察，不是单实例 PID 探针，也不能据此宣称零停机部署安全。

健康响应只含 status/phase，不回显 Header、异常、identity、队列载荷或凭据。端口不发布到宿主机，只有容器内 loopback 可用；请求总头部最多 2 KiB、读写期限 2 秒、同时服务最多 16 个连接。Compose 使用真实 `/health/ready`，不再使用 PID 存活作为三类 Worker 的健康门禁。

## 上限与退出

每条队列的 Workflow Task/Activity 并发默认各 16（允许 1—64），Agent 每个 SDK Worker cache 默认 256（允许 1—2048），每条队列最多 2 个 poller、不会超过其执行并发。每个进程承载两条队列，因此这些是每队列上限而非进程总数；它们是 M2 保守本地部署默认值，不是性能或 SLA 承诺。由服务端 Settings 约束，见 `.env.example`；Compose 的内部健康端口固定 9101。

正常 SIGTERM/SIGINT：立即撤销就绪 → 调用所有自有 SDK Worker.shutdown → 等待在途执行和完成回包 → 关闭健康连接、数据库资源和 OTLP provider → exit 0。SDK graceful timeout 为 20 秒，管理层 drain soft deadline 为 30 秒；超期仅取消自有 SDK 协程并保留失败，绝不将强杀记为优雅退出。对不响应取消的 SDK/外部依赖，Compose 的 70 秒进程 hard stop 仍是最后保护；此结果不算 drain 成功，也必须保留未知副作用供后续正常核验。

某个 SDK Worker 异常退出或初始化失败，管理层仍清理同进程的其他 Worker，进程以非零结果结束。连接、数据库初始化或 bucket 初始化失败也关闭已创建资源。观测失败只撤销就绪，不取消业务任务、不改数据库执行状态。Archived S5 兼容探针继续使用原 helper，转入同一个管理逻辑，不形成另一套退出内核。

锁定SDK先validate再is_running；初始化仍等待的自有协程只能取消，不能等候其尚不能完成的shutdown，已运行同伴仍正常drain。未捕获致命异常的安全进程hook仅释放已结束异常帧/循环引用，保留错误对象及非零结果，避免SDK对象留到解释器终结阻断退出。真实namespace拒绝由独立DescribeNamespace的NOT_FOUND证明，不要求日志输出原异常正文。2026-09-29修正后故障/健康15项组合通过，原40秒门槛未放宽；最终扩展组合见实施计划，不能以诊断进程被SIGTERM终止为成功。

运行期 fatal 另由 `test_m2_sdk_runtime_fatal.py` 验证，不以初始化拒绝替代：真实子进程的两个 SDK Worker 先观察四个实际自有 poller 和 ready=1；兄弟 Activity 已由 Server 确认 STARTED 后，另一条真实 Activity 提交触发标准线程池初始化故障。锁定 SDK 的 BrokenExecutor 致命队列实际包装成 `RuntimeError`，其 cause 为 `BrokenThreadPool`；原同一错误对象经 SDK fatal callback 与管理层继续传播。实际兄弟 Activity 完成、两个 SDK shutdown，failed/ready=0、健康端口关闭，进程自然 exit1，无 SIGTERM/SIGKILL。

原辅助 Workflow 分别 Failed/Completed；父 Workflow 如有未处理末次 WFT，正式 SDK 只处理原队列/原 Run，再读取实际关闭 History 并严格 Replay，不把 Activity 成功直接推定为父关闭。故障日志不含初始化错误正文/原 traceback，SDK失败 History 不被日志脱敏改写。`BrokenThreadPool` 只作为固定错误类型加入 allowlist，不允许任意模块名/异常正文外泄。这是共享生命周期的实际 SDK 执行器 fatal 证据，不是生产三类 Worker 的运输层故障、业务 Task 交付、灾备或生产 SLA 证明。

## 低基数指标

- `gridcrew_worker_poll_ready`：实际新鲜就绪为 1；启动、探针失败、陈旧、draining/failed/stopped 为 0。
- `gridcrew_worker_poll_observation_age_seconds`：最近一次实际探针的单调时钟年龄；从未观测时不导出，不伪造零年龄。

指标仅使用固定 `worker_role=agent/tool/artifact`，不包含 tenant/task/command/run/identity/队列 UUID。运维 API allowlist 已允许这些前缀和有界角色；它不能代表其余任务/命令/审批/Schedule 指标已完成。

## 可重复实证

在不触碰原业务服务的情况下，`infra/compose/observability-test.yaml` 使用与正式 Compose 完全相同的锁定 Collector/Jaeger 镜像和 Collector 配置，没有业务卷。执行前核对项目归属及 14317/18889/23133/26686 回环端口空闲，端口占用时停止核验，不覆盖原服务。

```bash
docker compose -f infra/compose/observability-test.yaml -p gridcrew-m2-s6-observability up -d --wait
GRIDCREW_TEST_OTLP_ENDPOINT=http://127.0.0.1:14317 \
GRIDCREW_TEST_OTEL_METRICS_URL=http://127.0.0.1:18889/metrics \
GRIDCREW_TEST_JAEGER_URL=http://127.0.0.1:26686 \
python scripts/verify_m2_s5_existing_project.py \
  --project gridcrew-m1-m2s3 \
  --database-name gridcrew_test_s4_regression_20260927 \
  tests/integration/test_m2_worker_health.py
```

该文件只启动观测验证服务，不是 M2 平台或最终验收启动器。测试新建自有一日保留 namespace，真实三个入口进程在其中轮询原生产队列名，不消费 default 中保留的回归任务。真实跨进程 smoke 核验原生重试、PostgreSQL、S3 往返/hash、History Replay；Collector 先收到全部角色的实际 ready=1，再收到正常退出后的 0。测试进程不继承无关 OIDC/管理凭据，日志核验实际 DB/S3 密钥未出现，正常停止后健康端口拒绝连接。

另外三项实际未注册 namespace 测试证明非零退出；在途原生 Activity 测试证明 draining 期间 HTTP ready=503、Activity 真正完成后退出，Workflow 是否关闭仍通过原生 Describe/History 核验；真实 SDK 初始化失败也核验有效同伴 Worker 完成 shutdown。所有进程只清理测试自己创建的实例；一日保留的真实命名空间/History 不删除。健康/清理的单元 double 和 protobuf predicate 反例不是业务 Task 执行证明。

默认 SDK 指标导出周期 30 秒，必须等待真实 Collector，不能仅拿内存仪表或 OTLP 连接拒绝作为成功证据。完整命令、第一次失败及修复、结果和剩余项见 [M2 实施计划](../tasks/GridCrew_M2_实施计划.md)第 13 节。保留观测测试项目供后续 S6 Trace/指标验证，本手册不授权删除用户资源或进入 S7/S8/M3。
