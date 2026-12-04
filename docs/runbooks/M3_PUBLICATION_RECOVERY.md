# M3 发布效果的人工处理与原 Task 恢复

适用范围：隔离合成发布 Tool 已授权 PUT 后，原 Task 停在 `compensation_pending`。默认源码目录及进程工厂已接通，实际部署仍待验证；本文是实现和受控验证手册，不代表已通过完整部署/数据库/灾备验收。沿用 [M2 固定恢复](M2_TASK_RECOVERY.md)，生命周期始终由原 Temporal Workflow 控制。

1. 使用当前人类会话读取原 Task、执行投影和命令，核对准确 Task/Run、原 `chain_sequence` 与 `compensation_pending`。确认外部系统可能已写入；取消请求或丢失回执不能证明撤销。
2. 由具备当前 `task:read`、`task:recover`、独立 `task:resolve_publication` 及来源/执行/Tool/Connector 范围权限的人读取 `GET /api/v1/tasks/{task_id}/publication-recovery`。普通自动角色基线不授予新权限，须走既有版本化治理。接口不执行 HTTP 对账。
3. 审阅原来源版本、登记和服务回执。`effect=recorded` 只能选择 `retain_recorded_effect`，表示保留已记录外部效果；`effect=unknown` 只能选择 `accept_unknown_effect`，表示明确接受外部效果未知的风险。两者均不撤销外部效果，不重发 PUT，不扩充 Tool 次数。
4. 向原恢复接口提交固定动作、当前投影并发版本、原因，以及查询实际返回的 `registration_id`、`frame_checksum` 和对应 `disposition`。示意中的 UUID/摘要须替换为实际查询值：

```json
{
  "action": "resume_compensation",
  "command_id": "本次恢复请求 UUID",
  "expected_projection_version": 7,
  "reason": "已核验原写入与未知风险，仅清理本 Task 本地成果",
  "publication_resolution": {
    "registration_id": "原发布登记 UUID",
    "frame_checksum": "原查询返回的 64 位摘要",
    "disposition": "accept_unknown_effect"
  }
}
```

5. API 的 202/persisted 仅表示保存命令。跟踪原命令；live Update 和实际补偿重新鉴权/核验。受保护处理证明被接受后，原固定补偿最多停用自己实际交付的本地最终 Artifact、关闭拥有的待办，保留全部外部及 Evidence 事实。
6. `publication_manually_handled` 回执和 `external_effect_reversed=false` 仅证明人工处理与本地清理完成。原 Task 随原原因原生取消或失败，须经原 reconciler 对实际关闭事实的核验；不能将其当作业务成功或“已回滚”。

若权限撤销、输入/事实/Run/摘要变化或原始响应迟到，旧选择拒绝或补偿继续待处理；重新读取最新投影和快照后审阅。不得修改旧命令正文；不确定回执使用原 ID、完全相同正文和查询，陈旧命令不能绕过当前核验。

丢失最终 Update 回执时，由既有 dispatcher 核对精确原 History 和受保护完成证明后补记原命令；不重发外部请求或重复清理。History 不可用、事实损坏、归属不明时保持待处理/未知并报告真实原因。禁止改数据库状态、删除 Evidence/History、增加调用额度、换端点、Terminate/Reset 或新建同名 Task 冒充恢复。

实现、测试范围及暂停决定见[架构增量](../architecture/M3_Task发布人工处理与原恢复增量_20261018.md)和[执行记录](../tasks/GridCrew_M3_S4_Task发布人工处理与原恢复执行记录.md)。
