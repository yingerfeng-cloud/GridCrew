# 技术事件投递与受控重放

## 边界

`gridcrew-event-publisher` 是独立的 PostgreSQL Outbox 技术投递进程。它通过有界租约认领已经提交的事件，调用显式注册的 durable consumer，并在 consumer 提交后确认 Outbox。它不连接 Temporal、不保存定时计划，也不推进 Task、Approval 或补偿生命周期。

投递语义为 at-least-once。InboxReceipt 与基础投影 checkpoint 在同一事务写入；publisher 在确认前退出时，租约到期后会重投，consumer 以 `(tenant_id, consumer_name, event_id)` 去重。基础投影仅接受已登记的 M1 聚合类型，旧版本记录为 `ignored_stale`，不会覆盖新版本。

## 运行与观测

Compose 的 `core` profile 会启动 `event-publisher`。进程从环境读取以下有界参数：

- `GRIDCREW_EVENT_PUBLISHER_POLL_INTERVAL_SECONDS`
- `GRIDCREW_EVENT_PUBLISHER_BATCH_SIZE`
- `GRIDCREW_EVENT_PUBLISHER_LEASE_SECONDS`
- `GRIDCREW_EVENT_PUBLISHER_MAX_ATTEMPTS`
- `GRIDCREW_EVENT_PUBLISHER_BASE_BACKOFF_SECONDS`
- `GRIDCREW_EVENT_PUBLISHER_MAX_BACKOFF_SECONDS`

指标包括 backlog、delivery outcome、failure、replay 和 delivery duration；标签只有 status/outcome，不包含 tenant、principal、event ID 或 payload。日志只记录批次计数，不记录 payload。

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
