# M3 进程运行模式与队列就绪

日期：2026-10-21。适用 API、Agent/Tool/Artifact 三类 Worker；不启动服务或开启模型调用。

## 显式配置

服务环境变量 `GRIDCREW_RUNTIME_PROFILE` 只接受 `core` 或 `m3`，默认 `core`。`core` 保留原六个队列的就绪语义；验证完整 M3 部署时，API 和三类 Worker 均应明确设置：

```dotenv
GRIDCREW_RUNTIME_PROFILE=m3
```

该项属于平台服务配置，不是模型 Key，也不替代 `.env.m3` 的模型授权、目标、预算或生成开关。本轮没有修改本机环境文件。当前默认 CLI 尚无完整的 M3 运行资产加载器，直接配置 `m3` 而不提供绑定时会明确报错；后续受控启动器仍需装配完整资产。

## 启动条件

| 进程     | M3 模式需要的受控绑定                                       | 缺失时                                                   |
| -------- | ----------------------------------------------------------- | -------------------------------------------------------- |
| Agent    | 显式 CognitiveBindings 或服务端已构造的 CognitiveActivities | 在日志/追踪、数据库、Temporal 初始化前拒绝               |
| Tool     | 显式 CapabilityBindings                                     | 在日志/追踪、数据库、Temporal 初始化前拒绝               |
| Artifact | 显式 DeliveryBindings                                       | 在对象存储建桶、日志/追踪、数据库、Temporal 初始化前拒绝 |

绑定仍须通过已有服务身份、租户和运行资产校验；构造配置不等于获得 IAM、模型发送、工具或发布权限。[校准专用入口](M3_MODEL_CALIBRATION.md)已获准仅实现并默认关闭，普通 M3 Worker 配置不会注册或开启它。

## API 如何判断就绪

M3 进程为 Temporal Client 使用 `gridcrew-m3-{role}:` 加独立 UUID4 实例标识；其所有 Worker 继承同一 Client identity，进程自身健康检查仍核对自己的精确 identity。

API 在 M3 模式下并发读取十个精确的队列/类型组合：

| 角色     | Workflow 队列                  | Activity 队列              |
| -------- | ------------------------------ | -------------------------- |
| Agent    | 平台 Smoke、正式 Task Workflow | 认知、评测、员工发布       |
| Tool     | 无                             | Smoke、正式控制、实际 Tool |
| Artifact | 无                             | Smoke、正式成果/交付       |

每个查询仍有 3 秒超时。轮询时间须处于原允许窗口（过去不超过 90 秒，未来不超过 5 秒），identity 必须属于对应 M3 角色及有效 UUID4 实例。旧 core 进程、其他角色、无效标识或仅在同名队列上提供错误类型的轮询，都不能满足 M3 要求。任一必需项不可用，则原对应 `worker_agent`/`worker_tool`/`worker_artifact` dependency 不就绪。现有 `/health/ready` 在 PostgreSQL／Temporal／S3 均可用时合并为 HTTP 200、body `degraded`；核心依赖不可用才是 unavailable／503。2026-10-22 的[真实单 API 观察](../tasks/GridCrew_M3_S3_单API真实登录与受保护资产核对执行记录.md)核对了该契约，不能仅凭 HTTP 200 签完整 M3 就绪。

队列和 identity 只提供进程接收能力的观测，不证明服务身份已获业务权限、具体模型可用、计量/报价正确或真实评测通过。仍须运行正式任务和完整门禁。此前的三类角色、队列名称、Temporal 权威和公开响应 Schema 不变。

## 实际验证范围

本轮软件反例和已有回归、独立本机 Temporal 验证见[执行记录](../tasks/GridCrew_M3_S4_进程运行模式与队列就绪执行记录.md)。精简的 time-skipping 测试服务不实现 `DescribeTaskQueue`，该测试改用本机已有 Temporal CLI 的完整独立服务；没有延长原 15 秒等待或放宽轮询条件。

原生验证只启动空测试 Workflow/Activity 的轮询器，不提交 Workflow，确认业务 Workflow 数量为零；不包含 PostgreSQL、S3、OIDC、模型或完整三个部署进程的实际验收。SDK 测试上下文在结束时关闭这些自有 Worker 和服务。Docker、前端和生成调用继续遵守原限制。


## 默认关闭的新规则兼容准备

2026-10-24 已准备[API 与运行规则接线](../tasks/GridCrew_M3_S5_API准入与运行规则接续记录.md)；ADR-014 与原最小运行方案仍待确认。默认 app／CLI 继续使用上述模式，不能通过请求字段或只改 `GRIDCREW_RUNTIME_PROFILE` 开启新规则。

准备组合选择 v2 时，三个角色使用 `gridcrew-m3-{role}-usage-v2:` 加规范 UUID4。Agent 启用发送时该 UUID 仍是本进程的 Inventory 绑定；Tool／Artifact 的声明来自实际决定读取资产，不读取模型凭据。队列、Temporal 权威和就绪响应 Schema 不变。

准备 API 要求 Suite／固定模型策略／部署模式一致，并在原十个队列／类型上核验当前接单进程。兼容进程与旧版进程同时活跃时也拒绝；只有过期旧观察不会阻断新的有效观察。原 90 秒／未来 5 秒窗口与每 RPC 3 秒超时保持，旧 identity 不能充当 v2 能力证明。

实际建单仍使用原事务：当前两模型访问证据必须匹配所有 Agent 绑定；v2 使用固定公开参考价与原账本做只读预测，实际预留／发送／用量／未知停止仍由原 Gateway 完成。identity、预测或私有配置都不是业务授权、账单证明或阶段验收。准备入口尚未启用；原配置和持久环境未改。
