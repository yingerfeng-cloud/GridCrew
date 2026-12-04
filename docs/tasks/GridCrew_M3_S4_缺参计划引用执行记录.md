# GridCrew M3 S4 缺参计划引用执行记录

日期：2026-10-17。输入提交 `8a97f179b99dda5dd2560201078f08b5aca4527d`；分支 `codex/m3-limited-parallel-20261004`。目标保持活动，S8 仍需另行授权；Docker/PostgreSQL 复验与前端预览继续暂缓。

## 交付与基线

[M2→M3 对应记录](../baseline/M2_M3_BASELINE_HANDOFF.md)已补齐验收过程资料及权限矩阵。M2 已验收产品 `fd7bd4e8bc42fb8b2f63b99bdbd3c43a10cf49c2`、文档收口 `15c3df75a4223525bc4a0dacff168b0fbc0ffa86` 与 accepted 标签保留，产品通过 `e9304f5eda64a1480dfd97a53d8a6d392d6b84d0` 内容接入；未合并或重写历史，未修改 M2 独立工作树。

本次发现受检 Agent 决策的缺参明细在 Task 计划投影时被遗漏；现增加最多 8 条引用，精确绑定步骤、能力、参数及服务器输入/字段 Schema 摘要。纯投影函数核对原决策身份、受检步骤和缺参集合；持久读取器保留前后当前权限及原生 Run/Activity 验证。模型理由和原参数不进入 History。细节见[架构增量](../architecture/M3_缺参计划引用增量_20261017.md)。

旧计划缺省 `None` 并省略字段，旧缺参明细保持未知；执行/交付摘要与旧历史兼容。不改变工作流命令、公开 API、迁移、依赖、调用开关或冻结源。

## 实际验证

| 范围 | 实际结果与边界 |
| --- | --- |
| 定向契约/应用/持久读取 | **86 passed / 1.99s**；实际 Schema/投影/原始证据回读，SQL/IAM/blob/native 端口为明确替身 |
| 完整软件范围 | **3197 passed / 369 deselected / 0 skip，298.33s**；排除 integration/e2e，有 1 条既有 Starlette 弃用警告，不代表完整 M3 验收 |
| 原生 Task/History | 软件范围含 22 个本地真实 SDK Task 案例；新增缺参案例的精确引用可从原生 History 再读，仍报 intervention_required，工具/交付/结果记录为 0；SQL/IAM/blob/模型 HTTP 仍为替身 |
| Replay | 全部原生案例严格 Replay，另有 2 份旧 M3 固定 History 和旧 M2 回放回归；Replay 前后模型/工具替身计数与业务事实不增加 |
| 静态/契约 | mypy **773** 源文件；Ruff 及 **980** 文件格式通过；OpenAPI/TypeScript 重新生成逐字节一致 |
| 打包/基线 | 3 个离线 wheel 的 3 个修改生产模块逐字节匹配；锁检查、20 份 S0 冻结源、严格文档/DOCX/原型/归档检查通过；M2 accepted 标签仍指向原收口提交 |

源文件清单、SHA、日志和构建索引见[机器记录](evidence/m3_s4_input_requirements_20261017.json)；本地日志位于 `.tools/m3-task-input-requirements-20261017/`。凭据扫描和最终文档检查在机器记录中单列。

首次定向收集因 application/persistence 测试同名而失败，已给新增测试使用唯一文件名。随后 85 项通过、1 项失败，原因是测试比较时重建了不同随机 Evidence 身份；改为使用同一引用后 **86 项通过**。初次 Ruff 导入排序失败已修复。以上是测试/格式问题，失败不删除或计为成功。

## 尚未完成与下一步

本次实现的是缺参来源的受控传递。人工输入开单、提交、当前资源校验、输入修订、新一轮决策及跨代际续办还未接入；Task 原生缺参案例仍按预期报 `GridCrewAgentInterventionRequired`，工具和成果调用为零，不能写成人工等待通过或 S4/M3-15 完成。

下一步扩展原 InputRequest/InputRevision 和命令回执契约，再接入同一个 Temporal Task 的等待/新决策；审批及接管继续待完成。真实主备生成、完整计量/账户费用、真实数据库/部署、三轮评测、发布和完整浏览器闭环继续待验证。没有读取密钥、调用真实模型/供应商目录、启动 Docker/数据库/前端或操作客户系统。
