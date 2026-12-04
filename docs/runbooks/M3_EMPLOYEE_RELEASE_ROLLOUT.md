# 数字员工发布、空间灰度与回滚

发布按员工版本办理，激活和回滚按业务空间办理。在员工详情记下员工 ID、候选 Release ID、依赖摘要和目标业务空间。M3 文件核验的目标空间为 `d7699eac-b217-5fec-aa0a-df4ea6dd789e`。当前候选及实际进度见[接续交接](../tasks/GridCrew_M3_接续交接_20261113.md)。

## 首次发布与入职

1. 在装配快照核对执行身份。评测使用候选自己的服务账号，正式任务使用该员工的 `digital_employee` 身份。文件核验需在 Release 和 DataScopePolicy 的固定权限中分别允许该员工读取执行结果。再核对员工在实际组织读取模型策略、在目标空间读取输入和交付成果的权限，以及采集身份关联 Artifact 和 Evidence 的权限。首次激活会创建空间成员关系，业务权限仍由 IAM 判定。
2. 在该候选的评测页选择自己的三轮正式 Run 和合格结果。首次发布可无基线。升级时选择同一员工最近已发布版本的原 Run 和结果，核对规则、资料及两个版本的差异。
3. 在“发布版本”点“提交发布核验”，记下操作 ID。收到 HTTP 202 后点“刷新发布回执”。核对原生发布流程已完成、回执 `decision=passed`，且有 `publication_id`。若判定失败或未知，保留原操作和原因。接口为 `POST /api/v1/employee-releases/{release_id}/publication-requests` 和 `GET /api/v1/employee-publication-operations/{operation_id}`。[发布契约](../architecture/M3_员工版本原生发布增量_20261021.md)
4. 在“入职与空间版本”选中目标业务空间和已发布版本，点“激活到所选空间”。核对操作回执的空间、目标 Release 和修订号，再刷新确认当前映射已启用。操作与回读共用 `/api/v1/digital-employees/{employee_id}/workspace-activations`。
5. 在“为数字员工创建任务”选择同一空间。核对目标列表显示的版本和激活修订，选定目标文件和来源文件的实际版本，点“提交员工任务”。记录 Task ID、绑定的 Release、原生工作流和 Run ID。任务结束后下载实际 Artifact，核对字节数、SHA-256 和文件事实，并通过单独的 Evidence 核对来源、版本及关联。目标列表、登记和执行详情分别为 `GET /api/v1/workspaces/{workspace_id}/formal-task-targets`、`POST /api/v1/tasks`、`GET /api/v1/tasks/{task_id}/execution`。[正式任务契约](../architecture/M3_正式Task版本绑定与启动增量_20261021.md)

## 灰度、回滚及在途任务

1. 两版均取得正式发布回执后，在旧版激活的空间留一项仍在执行或等待人工的正式 Task。文件核验可选用已上传的「文件核验灰度验证：待补文件引用」v1 作为目标，暂不提供待核验的文件。请求人已有补参权。待实际页面出现补参请求，核对原生 Run 仍在途，记下 Task、Release、依赖摘要、Run ID 和补参轮次。[业务目标原件](../tasks/evidence/m3_file_v56_source_index_20261117.md#receipt-becf684da0f1) · [历史补参回执与当前权限](../tasks/evidence/m3_file_v56_source_index_20261117.md#receipt-c9640219311d)
2. 在“入职与空间版本”勾选本次灰度的空间，选择新版，点“按所选空间灰度切换”。核对回执包含所选空间的旧版、新版及新修订。刷新正式任务目标列表，确认新任务会选新版，回读原 Task 并核对它仍使用旧版。
3. 选择同一空间及此前已发布的旧版，点“回滚所选空间”。核对回执中的两个版本、递增的空间修订，刷新目标列表确认已恢复旧版。在途 Task 继续按原任务办理，复核其 Release、依赖摘要和原生 Run ID。使用补参用例时，由原请求人按该轮实际字段提交已登记的源文件 v1、媒体类型 `text/plain` 和长度 37 字节，再跟踪该 Task 至真实终态。[原文件与来源登记](../tasks/evidence/m3_file_v56_source_index_20261117.md#receipt-1c5650824813)
4. 灰度和回滚分别使用 `POST /api/v1/digital-employees/{employee_id}/rollouts` 和 `POST /api/v1/digital-employees/{employee_id}/rollbacks`。写入携带读取时的员工 `If-Match`、所选空间原映射及修订。连接中断时凭原操作 ID 查 `GET /api/v1/employee-activation-operations/{operation_id}`，或用原内容及原幂等键确认。若修订冲突，刷新当前映射，再决定是否仍需切换。[空间治理契约](../architecture/M3_空间版本治理增量_20261021.md)
