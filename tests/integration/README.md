# GridCrew Integration Tests

本目录只存放需要真实 PostgreSQL、Temporal 和 S3 兼容服务的测试，统一使用 `integration` 标记；不得用 Mock 结果替代 M0 真实链路验收。

- `test_migrations.py`：真实执行升级、降级、再升级；
- `test_platform_smoke.py`：真实执行 API → Temporal → PostgreSQL/S3，并验证重试与 Workflow ID 幂等；
- `scripts/verify_worker_recovery.py`：停止 Tool Worker 后发起 Workflow，再恢复 Worker 并确认原执行继续完成。

运行前必须显式提供 `GRIDCREW_DATABASE_URL` 与 `GRIDCREW_INTEGRATION_API_URL`，未提供时测试会跳过，防止普通单元测试误连本地或远程基础设施。
