# 需求追踪矩阵

本矩阵仅建立 R1 核心需求的初始条目，不表示实现完成。CSV 版本见 [requirements_traceability.csv](requirements_traceability.csv)。页面引用已与[原型 V3.1 覆盖矩阵](../product/prototype/GridCrew_高保真原型_V3.1_交付包/GridCrew_PRD与需求确认_原型覆盖矩阵_V3.1.csv)复核；V2.2 原型仍作为历史权威源保留。M0 的工程骨架需求以用户提供的 [正式 M0 任务书](../tasks/GridCrew_M0_终局架构冻结与工程骨架正式任务书.md) 为唯一依据。

| requirement_id | requirement_name | release | milestone | implementation_status | acceptance_criteria |
|---|---|---|---|---|---|
| GC-R1-EMP-001 | 数字员工创建、测试、发布和入职 | R1 | M1/M3/M5 | Not Started | 员工身份、岗位、Skill、权限、评测和发布记录可追踪 |
| GC-R1-SPACE-001 | 协作空间与频道 | R1 | M4 | Not Started | 用户可在空间和频道中发起协作并保留上下文 |
| GC-R1-MSG-001 | 群聊中 @ 数字员工 | R1 | M4 | Not Started | @ 消息可触发 Agent 路由并形成可审计上下文 |
| GC-R1-TASK-001 | 正式任务创建 | R1 | M4 | Not Started | 持续工作从消息转为正式 Task |
| GC-R1-WF-001 | Temporal 任务执行 | R1 | M2 | Not Started | Task 绑定 Temporal Workflow Execution Reference |
| GC-R1-INPUT-001 | 参数补充 | R1 | M2/M4 | Not Started | 长等待补参可恢复并记录操作人 |
| GC-R1-APPROVAL-001 | 审批 | R1 | M2/M4/M6 | Not Started | 高风险动作和正式成果发布经过审批 |
| GC-R1-TAKEOVER-001 | 人工接管 | R1 | M2/M6 | Not Started | 失败任务可从失败步骤恢复或接管 |
| GC-R1-SKILL-001 | Skill 调用 | R1 | M3/M5 | Not Started | Skill 版本、输入、输出和运行记录可追踪 |
| GC-R1-TOOL-001 | Tool Gateway | R1 | M3/M5 | Not Started | 外部调用经 Tool Gateway 并具备幂等和审计 |
| GC-R1-MODEL-001 | Model Gateway | R1 | M3 | Not Started | 模型调用不直接绑定领域代码 |
| GC-R1-ART-001 | Artifact | R1 | M4/M6 | Not Started | 任务完成形成正式、版本化成果 |
| GC-R1-EVD-001 | Evidence | R1 | M4/M6 | Not Started | 输入、输出、回执和审批证据可追溯 |
| GC-R1-AUDIT-001 | 审计 | R1 | M6 | Not Started | 关键操作形成审计事件 |
| GC-R1-TENANT-001 | 多租户 | R1 | M1/M6 | Not Started | 核心对象和访问控制包含 tenant_id |
| GC-R1-SEC-001 | RBAC+ABAC | R1 | M1/M6 | Not Started | 权限按角色、属性、空间、风险和数据范围执行 |
| GC-R1-OBS-001 | 可观测性 | R1 | M2/M6 | Not Started | API、Worker、Temporal、Gateway 具备追踪和指标 |
| GC-R1-E2E-001 | 真实 E2E | R1 | M7 | Not Started | Mock E2E 与真实 E2E 分离，真实链路通过 |
| GC-R1-RECOVERY-001 | 故障恢复 | R1 | M2/M7 | Not Started | 重启、失败、重试、接管和补偿可验证 |
