# M3 S3 任务模型准入校验执行记录

日期：2026-10-13；输入提交：`3801edf`。继续预算基础的服务端准入组合；保持用户暂缓 Docker 复验。当前实现不发送模型、不授予角色、不设置 Task 生命周期。源码与验证见[证据](evidence/m3_s3_task_model_admission_20261013.json)。

## 实现

`gridcrew_persistence/model_budget_admission.py` 增加 `SqlTaskModelBudgetAdmission`。从真实 Activity operation 查询 Task/Release；操作目标必须是其真实员工版本，M2 `acceptance_import` 在预算分配之前拒绝。任务发起人的身份类型来自 Principal 表，按当前权限重新检查目标 Task 组织/空间的 `task:create`，不把服务身份假装成人类。

运行身份从具体员工或该候选在任务空间中的真实隔离上下文解析。隔离分支使用精确 principal/context/workspace 的 evaluation 资格；正式分支使用 formal 发布/空间激活资格。复用既有 `ExecutionFactService` 的不可变正文、依赖、部署和用途验证；不会因 status 为 executable 就获得正式资格。

从经验证的装配快照解析固定 ModelPolicy，按实际版本查询其状态、schema、摘要和范围，再检查当前运行身份的 `model_policy:read`。解析错误不回显 Pydantic 输入正文。四个账户必须由服务端绑定分配器提供，并逐一核对额度不超过固定策略；金额换算使用独立 Decimal 精度，避免微额门槛被舍入放宽。源调用与运行身份的权限版本进入预算审计。

账户分配器和真实收费验证器仍为必需的独立端口，**没有默认放行实现，也未接入运行环境**。收费路径交给账单/回执验证器，不重用已取消 Task 的执行许可来丢弃迟到费用。调用请求/attempt/receipt、租约 fencing、输入源外发授权、真实计价、主备、Token/总尝试和完整预算运行仍待实现。本次准入组合不代表全部发送前门禁已齐备。

修改代码：上述新适配器、`packages/py/persistence/tests/test_task_model_budget_admission.py`、`tests/integration/test_m3_model_budget_admission.py`。没有新增 API、迁移、外部依赖或 SDK，没有修改 S0 冻结源与 M2 历史。

## 验证

- 专项 **9 passed**，0.29s；SQL、权限、用途资格均采用软件 doubles。覆盖服务端隔离身份、formal 分支、M2 拒绝、撤权、禁用/变更策略、精度、解析错误与收费校验分离；不是数据库或 OIDC 权限证明。
- 完整后端软件回归的最终数量、耗时和排除范围见证据；原生集成/e2e 未运行。本轮新增原生测试在该次软件收集之后补写，没有运行或计入通过。
- 类型、Ruff、格式、严格基线、S0 原 20 源、秘密扫描、契约可重现与 diff 检查以本轮证据为准。前端没有改动，不重复前端回归。

早期专项 **3 failed / 3 passed**：测试替身更换模型策略摘要后未重新计算依赖摘要；修正软件原件的一致性后通过。新增 formal 测试的 iterator 先被类型推断为不允许 None，补明确类型后通过。失败保留，未放宽快照或源码校验。

新增一项原生 SQL 反例：真实 M2 导入版本不能到达账户分配。**尚未运行**。真实装配 formal/evaluation 准入、当前权限撤回和事务竞态仍需原生覆盖，不能用本次 doubles 签 M3-20。

Docker、原生数据库/浏览器、模型、外部工具和远程 CI 均未运行；模型调用/费用仍为 0。S3、S4—S7 未完成，S8 仍另行授权。

## 下一步

实现持久模型请求/尝试/回执与稳定调用身份，完成账户分配和真实回执验证端口；恢复安全数据库验证后运行积累的迁移、并发和准入用例。全部发送前门禁具备并验证后再执行获授权的主备模型请求，继续保持原预算和最终验收标准。
