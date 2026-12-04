# M3 S4 能力独立登记与稳定操作执行记录

日期：2026-10-16；输入提交 `d2c903d`。承接[能力步骤原生核验](GridCrew_M3_S4_能力步骤原生核验与取消竞态执行记录.md)，本轮实施 SkillRun/ToolCall 的独立登记及稳定操作。前端/预览后台、Docker 和 PostgreSQL 继续暂缓。

## 修改文件与行为

- 新增 `application/capability_identity.py`：按 tenant、真实 Task/Release、purpose、input revision、逻辑认知步、计划步骤及操作种类生成稳定 operation ID；Run generation/Activity attempt 不用于换键。输入摘要覆盖完整原步骤请求，包括决策、能力版本及前序引用。同输入/逻辑操作重用；原摘要变化不能被伪称为重试。
- 新增 `persistence/capability_models.py`：两张独立表 SkillRun 与 ToolCall，各自具有具体 skill_versions/tool_versions 外键；共享映射机械代码，没有通用多态 asset 表。保存 Task/Release、组织/空间、原决策、固定版本、原请求摘要/有界引用快照及实际登记主体；没有“已完成”、虚构输出或占位回执。
- 新增 `persistence/capability_registrations.py`：原生来源、当前 IAM、稳定键事务锁、原 ActivityOperation、两类登记及 Audit/Outbox 的组合写入。权限拒绝先于来源对象读取；事务内/最终来源读取后再次授权。重放精确检查原业务字段/快照/operation 并重核当前来源；孤立操作、异摘要和变更原字段拒绝。事务失败不留半个业务记录。登记没有执行副作用，也没有增加 SQL 调度/扫描。
- `persistence/__init__.py`、`event_delivery.py`：加载实际表并将两个登记 aggregate 纳入原 Outbox 基础投影白名单；事件只含引用/摘要。
- 新增 `0037_m3_capability_registrations.py`：两表/具体范围外键、原 Task/Release/操作/原模型输入及 verified Agent Evidence 的图校验，表内容禁止 UPDATE/DELETE，原操作身份禁止改绑/删除，已有其他操作不得重分类。降级在有历史时拒绝；原迁移不重写。
- 相关软件测试、共享显式替身、原生 catalog 测试准备；更新原生迁移目标及离线预览准备脚本的 head 为 0037，预览准备逻辑仅在临时目录做离线测试，未为本工作区启动服务。完整文件及 SHA 见[机器记录](evidence/m3_s4_capability_registration_20261016.json)。
- [权限增量](../architecture/M3_能力登记权限增量_20261016.md)、目录索引和本记录：说明内部入口及权限边界。

**本轮只产生登记事实，尚无实际尝试或成功回执。** ActivityOperation 的 attempt_count 为 0、state 为 claimed；这里没有发送、工具重试、费用、计划参数物化、成果或 Task 成功迁移。ToolCall 仅支持原计划中的独立 Tool 步骤；Skill 内嵌工具的父子绑定、尝试与实际回执仍待实现。默认 Worker 没有因此启用执行/交付入口。

稳定 ID 不因 Run generation 改变，但完整请求发生变化仍冲突。M3 正向 Continue-As-New 的原决策/当前执行绑定仍待完整集成；本轮不以 ID 单测宣称跨 Run 续办已通过。

## 验证结果

新增 **27 项软件测试**：Skill/Tool 两条真实来源重建后的登记/重放、权限/主体/scope/native 拒绝、六类原事实变更、三处事务失败、权限在两次来源读取后撤销、孤立操作拒绝、稳定键与新语义输入，以及 ORM/迁移独立外键/DDL 一致性。原生来源、实际 AuthorizationService 和实际 Audit/Outbox 写入代码参与软件用例；SQL 事务/锁、IAM 数据/发布事实、native 当前步骤、对象存储及原模型响应均为明确替身。

登记/迁移专项 **27 passed**，1.14 秒；含既有离线预览准备脚本回归 **32 passed**，1.18 秒。完整后端软件 **2342 passed / 274 deselected**，71.93 秒，0 skip，1 个既有 Starlette 弃用提示。274 项 integration/e2e 未运行，新增其中 1 项是两表具体 FK/五项 enabled trigger 的原生 catalog 核验准备。软件 rollback 模拟不能代替真实 PostgreSQL 原子性/并发约束实证。

完整 `upgrade head --sql` 离线产出成功，head 为 0037；它只证明迁移链可生成 SQL，**不证明 PostgreSQL 已执行、SQL 约束已生效或原生并发通过**。最初漏传 `migrations/alembic.ini`，报 `No 'script_location' key found`、exit 255；原失败 stdout/stderr 保存在忽略目录，随后显式配置复验成功。

mypy **650 源文件**、Ruff、**652 文件**格式及 OpenAPI/TypeScript 可复现通过。application/persistence 两包离线构建成功，5 个生产模块与 wheel 字节一致。`uv.lock` 和第三方依赖保持，S0 原 20 源冻结检查通过；最终资料/安全检查及完整日志引用见机器记录。

初次 Tool 来源测试删除了必需 selected Skill，校验器正确返回 `agent.selected_skill_not_planned`；测试已保留实际选中 Skill 的计划步骤再增加 Tool 步骤，没有放松校验器。最初静态检查有共用 ORM 查询类型推断、SQL 自动排版与测试注解问题，均修正；最终检查无忽略范围扩大。失败不计通过，没有隐藏模型或数据库失败。

未读取、复制、输出、摘要或修改真实 `.env.m3`/Key；真实模型请求和费用均为 **0**。没有运行 Docker、数据库、前端、预览后台或远程 CI。离线 SQL、原失败、软件 stdout 及 wheel 位于忽略目录 `.tools/m3-capability-registration-20261016/`。

## 遗留与下一步

继续在上述不可变登记之上实现 Skill/Tool 的实际尝试、稳定嵌套工具操作、次数限制、输出/服务端回执、Artifact/Evidence 原件与依赖核对及交付；登记不能冒充它们。真实逐次执行权限/Registry required_actions、目标、审批/取消与未知结果处理仍需贯穿正式 Gateway。

完整控制工厂、真实账号/价格/完整聊天计量和费用资产、主备/修复/结算、补参/审批/接管/Continue-As-New、真实三轮/版本比较/发布及浏览器仍待完成。M3 未完成；24 项标准、500/100/30/1 元预算和 S8 另行授权不变。前端/预览后台与 Docker 暂缓继续保持。
