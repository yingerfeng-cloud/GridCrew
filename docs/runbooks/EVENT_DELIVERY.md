# 技术事件投递与受控重放

## 边界

`gridcrew-event-publisher` 是独立的 PostgreSQL Outbox 技术投递进程。它通过有界租约认领已经提交的事件，调用显式注册的 durable consumer，并在 consumer 提交后确认 Outbox。它不连接 Temporal、不保存定时计划，也不推进 Task、Approval 或补偿生命周期。

投递语义为 at-least-once。InboxReceipt 与基础投影 checkpoint 在同一事务写入；publisher 在确认前退出时，租约到期后会重投，consumer 以 `(tenant_id, consumer_name, event_id)` 去重。基础投影仅接受已登记的基础聚合类型（含 M2 的 task/approval/task_command 元数据），旧版本记录为 `ignored_stale`，不会覆盖新版本。这不是执行投影，不推进企业任务生命周期。

## 运行与观测

Compose 的 `core` profile 会启动 `event-publisher`。进程从环境读取以下有界参数：

- `GRIDCREW_EVENT_PUBLISHER_POLL_INTERVAL_SECONDS`
- `GRIDCREW_EVENT_PUBLISHER_BATCH_SIZE`
- `GRIDCREW_EVENT_PUBLISHER_LEASE_SECONDS`
- `GRIDCREW_EVENT_PUBLISHER_MAX_ATTEMPTS`
- `GRIDCREW_EVENT_PUBLISHER_BASE_BACKOFF_SECONDS`
- `GRIDCREW_EVENT_PUBLISHER_MAX_BACKOFF_SECONDS`

指标包括 backlog、delivery outcome、failure、replay 和 delivery duration；标签只有 status/outcome，不包含 tenant、principal、event ID 或 payload。日志只记录批次计数，不记录 payload。

## 停止、启动失败与物理验证

独立入口接管 SIGTERM/SIGINT：请求不再开始下一批，当前已认领批次继续完成 consumer 事务和 Outbox ACK，然后关闭数据库与 OTLP provider。启动中的 engine/store/service 初始化失败也清理已经创建的资源；数据库清理失败仍关闭 OTLP，错误保持非零，不假称正常停止。dispatcher 复用同一个纯进程信号辅助，不增添业务执行、重试或定时权威。

publisher/dispatcher 的 Compose `stop_grace_period` 为 70 秒。当前批次依赖持续阻塞时，这一 supervisor hard stop 是最后边界，不是已完成优雅退出或新的业务超时；中断留下的租约/未知副作用仍由原正常协议核验。此配置没有重建或更改保留的验证容器，不能把文件检查当实际容器部署证据。

`tests/integration/test_m2_publisher_lifecycle.py` 使用精确核验的既有 PostgreSQL 服务中新建 UUID 空库、批准的迁移前 bootstrap、真实 OIDC Task 和 S3 输入。实际数据库 advisory lock 暂停 consumer 后发送 SIGTERM，释放锁后当前事件 delivered/Inbox=1，下一条真实接受事件仍 pending/attempt0。另一条用例在实际 Inbox 提交后以数据库行锁阻塞 ACK，仅强杀该自有 publisher 子进程；保留自然两秒租约并重启同一正式入口，实测 attempt2、Inbox=1、checkpoint=1。不可变事件 SHA 与原 Task 事实 SHA 均未变化，当前进程实例的实际 Collector delivered=1 已核对。

这两条是物理技术投递证据，不是业务 Task 完成：未启动 Worker/dispatcher，原 start transport 仍 pending，执行链/Run/执行投影/Activity operation/成果均为零。强杀 exit -9 只证明预期故障，重启自然 exit0 才是清理结果；首次测试配置/锁检查失败原库也保留。不得额外授权查看其他角色 SQL、回填租约、直接改状态或扫描投递保留回归 Task。命令、原引用、失败与剩余项见 [M2 实施计划](../tasks/GridCrew_M2_实施计划.md)第13节；S6 未整体通过。

dispatcher 在途启动的独立实证由 `test_m2_dispatcher_lifecycle.py` 提供：真实Server已接受的原启动回包暂扣后SIGTERM，产品进程等待当前请求，释放原回包后确认同一Run并自然exit0，不认领下一条真实Task。三个正式Worker随后继续原Task/Run，实际成果字节/hash、Artifact/Evidence、原生关闭与严格Replay已核验。此用例不会启动publisher，也不把publisher基础元数据checkpoint当执行投影；五文件最新完整11项零skip与原引用见[在途递送证据](../tasks/evidence/m2_s6_dispatcher_drain_references.json)。这不替代包含Temporal的同切点灾备或最终全新环境验收。

## 受控重放

只有 `quarantined` 事件可重放。操作人必须是目标租户中仍有效、持有租户范围 `tenant_admin` 系统角色的 human Principal 和 TenantMembership；命令不会接受普通成员，或 system、service、digital employee 代替人工操作。重放只重置 status、attempt、available time、lease 和 error 等投递字段，不修改不可变事件 envelope 或 payload，并在同一数据库事务追加 `outbox:replay` AuditEvent。

先从受控运维流程取得明确的 tenant、人工 principal、event ID 和非敏感原因，再执行：

```bash
uv run gridcrew-event-replay \
  --tenant-id 00000000-0000-0000-0000-000000000000 \
  --principal-id 00000000-0000-0000-0000-000000000000 \
  --event-id 00000000-0000-0000-0000-000000000000 \
  --reason "已部署对应 consumer 修复并批准重放"
```

示例中的 nil UUID 仅为占位，不能执行。reason 会进入不可变 AuditEvent，禁止包含令牌、凭据、文件正文或客户敏感数据。不存在、跨租户或非隔离事件统一拒绝；不得直接执行 SQL 绕过该命令。
