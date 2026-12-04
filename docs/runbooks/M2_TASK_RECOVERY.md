# M2 正式任务取消与补偿恢复

适用范围：固定文件核验员工的真实、可逆成果交付。S6已单独提交 `614c130`，S7全新克隆/取消浏览器/恢复及完整实施合取已通过并随阶段提交冻结候选，见[执行报告](../tasks/GridCrew_M2_执行与验收报告.md)及[最终S7引用](../tasks/evidence/m2_s7_final_gate_references.json)。S8尚未执行，本手册不代表生产灾备认证；跨build/归档的阶段证据保留在[最终S6引用](../tasks/evidence/m2_s6_final_gate_references.json)。执行权威始终是Temporal，数据库仅保存事实、回执和投影。

## 1. 取消请求与实际取消

读取授权范围内的 `GET /api/v1/tasks/{task_id}`，取执行投影的 `chain_sequence` 作为并发版本。向 `POST /api/v1/tasks/{task_id}/cancel-requests` 提交：

```json
{
  "command_id": "本次请求的 UUID",
  "expected_projection_version": 3,
  "reason": "说明取消原因"
}
```

请求需真实会话/CSRF、当前 `task:cancel` 和任务组织/空间范围。API 的 202/persisted 仅表示命令入库；Worker 在实际发送前再次检查当前权限及版本，绑定服务端确认的精确 Run。`cancel_requested` 仅证明 Temporal 已接受该取消请求，不能当作 Task 已 cancelled。

通过 `GET /api/v1/tasks/{task_id}/commands/{command_id}` 跟踪原命令。HTTP/Update 回执不确定时保留原 ID 和完全相同的正文查询/重送，不另造 ID 掩盖未知结果；同 ID 异参返回 409。并发版本过期先读取新投影并核对原命令，再决定是否创建新的独立命令。

Workflow 等待在途 Activity/审批子流程与已接受消息收尾，执行固定补偿后才原生取消关闭。只有可信 reconciler 核验精确 Run 的 Describe/History 关闭事件后，任务投影才能显示 cancelled。最后 Activity 成功、RPC ACK、数据库 status 或人工口述都不是关闭证据。服务断开、History 不可用时保留非终态或明确 unknown/stale，不能补造成功/取消。

## 2. 补偿失败后的固定恢复

补偿有界重试仍失败时，原 Workflow 保持等待，不变成 cancelled 或“回滚完成”。正常投影显示 `compensation_pending`；若 pending 投影写入也失败，内部只读 Workflow Query 显示 `compensation_pending_projection_unknown`，必须由有管理权限的值班人员核验真实执行，不能假装业务页面实时。Query 不授权、执行或选择恢复步骤。

先确认存储/Worker 依赖恢复，再由具有当前 `task:recover` 和相同范围权限的人类操作者向 `POST /api/v1/tasks/{task_id}/recovery-commands` 提交：

```json
{
  "action": "resume_compensation",
  "command_id": "本次恢复请求的 UUID",
  "expected_projection_version": 4,
  "reason": "已核验依赖恢复，仅重试固定成果补偿"
}
```

只开放该固定动作。任意 status、脚本、actor/tenant/Run/队列、绕审批或其他未实现动作拒绝；service actor 不能接管。API 和 live Update 的授权 Activity 都检查当前权限/范围，只有 Workflow 的实际 pending wait 可被释放，数据库扫描不执行补偿。新 member 基线允许取消，但不自动授予恢复；旧不可变策略不被悄悄改写，权限配置走现有版本化治理流程。

恢复再次失败返回 `compensation_retry_failed`，原 Workflow 仍可查并等待；确认原因后使用新版本、新命令尝试允许步骤。`compensation_resumed` 必须核验原 operation、真实 completed CompensationReceipt 与 digest。若补偿已完成但最终回执写失败，dispatcher 只在精确 History 证明原 Update 及固定完成步骤后修复原命令回执；不能靠 DB pending 或成果停用状态重做步骤/声称完成。

## 3. 成果与证据保留

补偿以稳定 operation ID 追加废弃事实，并停用自己实际交付的 Artifact；重复补偿返回同一回执，不再次增加编辑版本。Task 详情中该成果显示 `delivery_status=abandoned` 和 `compensation_operation_id`，来源是已核验补偿事实，不是任意 Artifact 停用。

ArtifactVersion、Evidence、交付关联和对象字节均保留。`delivered` 表示真实交付事实，不表示整个 Task 已完成；Failed/TimedOut/Terminated 必须与 Completed/Cancelled 分开。未知/缺失/异主体/错误 digest 的副作用回执禁止新写入或冒称已补偿，应保留未知结果并核验。

## 4. 禁止的应急捷径

普通业务 API 不提供 Terminate/Reset。Terminate 不运行 Workflow 清理逻辑，不等价于 Cancel；紧急运维若必须使用，另需明确授权、副作用核验和审计，不能宣称已回滚。不得直接改 Task/Run/投影状态、删除 Evidence/对象/History、撤掉权限检查或新建同名 Task 冒充原任务续跑。

测试复验入口 `scripts/verify_m2_s5_existing_project.py` 仅针对已核验的 `gridcrew-m1-m2s3` 回环服务与 `gridcrew_test*` 库，凭据仅在内存。实际 Worker/DB/S3 故障仅在此隔离测试范围注入；异常恢复原服务，不操作用户其他项目或卷。专项 owned-pending cleanup 工具只允许已记录的四个失败 fixture，不是通用运维入口。

阶段证据、首次失败和剩余门禁见 [M2 实施计划](../tasks/GridCrew_M2_实施计划.md)第 12 节。
