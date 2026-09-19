# Temporal 平台烟雾测试

## 执行

```bash
python scripts/gridcrew.py smoke
```

预期结果：`GridCrewPlatformSmokeWorkflow` 在 `gridcrew.platform.smoke` 运行；Tool Activity 在 `gridcrew.tool.default` 首次失败后按 Temporal Retry Policy 重试；Artifact Activity 在 `gridcrew.artifact.default` 完成 `system/smoke/<request_id>/` 写入、读取、SHA-256 校验和删除。

成功结果必须包含 Workflow/Run ID、Activity attempt、PostgreSQL/S3 状态、checksum、correlation_id、trace_id 和时间戳。用同一个 `request_id` 再次请求必须返回原 Run 与结果，不产生重复副作用。

## 恢复演练

```bash
python scripts/verify_worker_recovery.py --env-file .env
```

脚本停止 Tool Worker、发起 Workflow、确认请求处于等待、恢复 Worker，并验证原 Workflow 继续完成。脚本使用 `finally` 恢复 Worker；若仍异常，运行 `python scripts/gridcrew.py status` 并查看 Temporal UI History。

此 Workflow 仅用于 M0 平台烟雾测试，不得扩展为正式 Task Workflow。
