# M3 S1 装配快照与用途门禁执行记录

日期：2026-10-12。承接 `586e79b`，当前用户授权及 S0 冻结、V1.3 阶段安排保持。本文记录 S1 增量实现，不签 S1 整体通过，不代表候选已通过真实评测或获得正式发布资格。

## 已实施行为

沿同一 `employee_releases` 增量扩展 `assembly` 来源和 schema v2；旧 `acceptance_import` 正文、ASCII 序列化/摘要、导入时间和生产拒绝规则保持。候选正文与发布/撤销/激活事实分离，未增加第二套 Release 身份或数据库执行引擎。

新增 `0018_m3_assembly_release` 及对应 ORM：Position 当前版本真实回填和后续追加；员工草稿与不可变修订；候选装配来源与同员工草稿 FK；依赖引用/父边；独立评测上下文与候选绑定；发布、撤销和空间激活事实骨架。草稿可缺尚未选择的策略，不能用空缺草稿生成完整候选。员工、Position、tenant/organization、修订、来源和正文摘要通过数据库守卫关联。ORM 显式空导入时间会写 NULL；未指定时间的旧 M2 导入仍使用原默认值。

schema v2 使用有序 UTF-8 JSON；拒绝浮点、过深/过大的数据。闭包最多 128 节点、每节点最多 64 个依赖、最长路径 24；校验版本冲突、实际目标/正文 SHA、范围、绑定描述、真实注册版本声明的边、Position 的模板依赖、全部装配根与权限引用、完整边集合及不可达节点。环和深度查询使用去重的有限集合；每个新 Release 在事务提交前做一次完整闭包校验，后续引用/边只能属于不可变清单，不能借追加改变闭包。旧模板/PermissionPolicy 的正文算法不改写。

既有 `ExecutionFactService`/SQL 存储新增必传用途的解析端口。`acceptance` 只允许原来源及开发/测试环境；`evaluation` 必须匹配真实同员工上下文、独立当前有效身份和准确空间；`formal` 必须有匹配候选/依赖摘要的发布、真实通过门禁及准确空间激活。用途事实不得和 Release 身份、来源、范围或状态不同。当前依赖禁用/正文损坏、身份停用、并发状态变化会拒绝解析。装配 Workflow 的类型/构建/契约和能力摘要必须再与实际部署目录匹配。解析只核验已授权读取的资格，不代替 Task/Model/Tool 调用动作授权。

旧任务创建、SQL 创建源、Activity 和 Task 插入守卫拒绝 `assembly` 走原 M2 验收路径。S4/S5 以后须通过明确版本化、经过全部实际门禁的用途入口扩展，不能删除这些检查来开通候选。评测空间不能用作正式业务激活，正式激活空间不能注册为评测上下文。

S1 的评测门禁事实只允许 `pending`，运行身份不能写通过门禁、publication 或 activation；默认指针必须关联同员工已发布 Release。新装配撤销必须与追加事实同事务匹配且不能复活；旧 M2 撤销兼容保持。没有 API 返回假评测或发布成功。

## 修改文件

- 迁移与模型：`migrations/versions/0018_m3_assembly_release.py`；`packages/py/persistence/src/gridcrew_persistence/assembly_models.py`、`models.py`、`__init__.py`。
- 契约/领域：`packages/py/contracts/src/gridcrew_contracts/employee_assembly.py`；`packages/py/domain/src/gridcrew_domain/release_use.py`。
- 现有端口增量：`packages/py/application/src/gridcrew_application/execution.py`；`packages/py/persistence/src/gridcrew_persistence/execution.py`；`apps/api/src/gridcrew_api/runtime.py`。
- 旧任务来源保护：application 的 `tasks.py`，persistence 的 `tasks.py`/`task_activities.py`。
- 测试：`test_m3_employee_assembly.py`、`test_m3_release_use.py`、`test_m3_release_resolution.py`、既有 `test_m2_task_approval_creation.py`；`tests/integration/test_m3_assembly_migrations.py` 与 `test_m3_registry_migrations.py`。
- 本记录、机器证据、任务索引和实施计划。

原 Registry 迁移测试继续执行 0017 的约束；空库/升级扩展到 0018。升级比较保留每个原表、每行和每个原列，而非把新增空列误计作旧事实变化。没有改写 0001—0017、两锁、S0 冻结源、M2 标签或 Workflow/Worker 注册。

## 验证及真实边界

最终完整软件 967 通过/164 integration-e2e 排除/0 skip/1 原有弃用警告；最终原生 SQL/ASGI/M2 回归 48 通过、0 skip，外层清理库存完全一致。全仓库类型检查 364 文件通过。最终统计和原件 SHA 见[机器证据](evidence/m3_s1_assembly_release_20261012.json)。完整软件门禁、Ruff/格式、全仓库 mypy、严格产品/原型/Word/归档基线、安全扫描和生成接口复现均复验；OpenAPI/TypeScript 无新增路径或正文差异。本轮没有前端改动，未运行真实浏览器。

原生 PostgreSQL 使用既有批准 PG18.4 固定镜像、独立随机数据库/容器/网络，SQL 管理者与真实 `gridcrew` 登录身份分离。验证空库、带 M2 数据升级/降级保护、ORM/数据库元数据一致、SQL 与 ORM 候选保存、闭包反例、门禁/默认指针/任务拒绝、真实隔离身份及停用、能力禁用、撤销事务一致；复验原 Registry SQL-ASGI、M1 约束，以及 M2 导入、应用数据库权限、任务事务和授权/生产拒绝。

SQL Fixture 的每个引用确有本轮数据库对象和版本，但 `sql.fixture.v1`/结构用 Workflow 名是数据库测试绑定；它们不进入服务部署目录、不证明真实 Skill/Workflow 执行。Registry ASGI 正向主体仍来自受控测试 dependency override，不能写成原生 OIDC 验证。当前正式目录仍只有真实 M2 文件核验 Workflow，新 Skill/Tool/Connector 实现未冒填。本轮没有模型/工具出口请求、真实 Dataset/评测回合、Temporal 智能链或正式发布，模型请求与本轮费用均为 0。

完整三类恢复、真实 M2 History 重放及 M0—M3 新克隆/空卷/浏览器合取须在 S6/S7 验证；本轮没有用局部测试替代它们。PostgreSQL 使用已有 [PG18 内置二进制函数](https://www.postgresql.org/docs/18/functions-binarystring.html)计算 SHA，未增加扩展或依赖。

## 失败与资源证据

原始失败保留：第二次原生执行 39 通过/1 失败，数据库正确拒绝降级丢失历史，测试捕获类型不匹配（实际 asyncpg 异常）；修正为捕获实际数据库异常后复验。契约测试初次两个测试构造错误、全仓库类型/格式中间失败已修正；最长路径反例覆盖叶节点先访问时不能靠 visited 集合漏检长链。

第三、四、第六次原生执行虽功能检查通过，外层严格库存断言失败。第六次前后受控只读网络名索引确认变化对象仅默认 `bridge` ID；没有该对象对应网络事件，原因尚未证实。其他容器、卷和既有具名网络身份保持，本轮资源按完整 ID/标签清理。没有放宽库存断言、删除或重建默认网络来取得通过。后续通过回执和全部失败原件分别保留，不回写旧失败，不把此次局部库存一致当作 S7 资源合取完成。

## 遗留与下一步

S1 仍需策略/环境/知识等版本管理与逐路径权限、实际新能力绑定、草稿/候选管理 API 及完整阶段门禁；新存储尚无八步生产界面或发布资格。下一步补齐这些作者侧服务，连接真实草稿保存/续编/CAS、候选构建和至少三个岗位模板，再进入 S2 浏览器验证。S3—S5 按获批安排完成统一 Gateway、预算与回执、真实 Skill/Fixture 和三轮评测；24 项标准、500/100/30/1 元额度及 S8 另行授权保持。
