# ADR-011：领域身份、权限与执行边界

状态：Accepted

## 决策

PositionTemplate/Position 负责岗位语义，AccessRole 负责 RBAC 权限，PermissionPolicy 负责 ABAC 和风险条件；不得使用单一 `Role` 混合表达。DigitalEmployee 是稳定身份，EmployeeRelease 是不可变可执行快照。Task 保存 PostgreSQL 业务事实和投影，Temporal 保存执行事实，并由 WorkflowExecutionReference 连接。

Artifact 与 Evidence 分离，前者可关联多个后者；Evidence 必须保留可验证来源和时间元数据。内部事件统一采用 Event Envelope；Workflow 经确定用途的 Activity 写投影或 Outbox，由技术 Event Publisher 发布。

## 后果

后续数据模型、API 契约、事件、审计和测试必须采用这些名称及边界。此 ADR 不引入实现代码，也不替代正式 M0 的工程决策。
