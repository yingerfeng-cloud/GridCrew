# M3 S5：Schedule 修订来源绑定

日期：2026-10-21。输入提交：`21575f07a14aa292ff7199ef8efa3387d214bc3b`，执行分支：`codex/m3-limited-parallel-20261004`。承接正式 Task 建单界面，实施正式 Schedule 创建／修订的来源与配置存储。**本增量未开放正式 Schedule 创建／修订入口、原生控制或触发建单，不代表 Schedule 全链路或 S5 验收通过。** Docker／PostgreSQL 复验和预览继续暂缓，S8 仍需另行授权。

## 修改与行为

- 新增严格的正式 Schedule 创建／修订输入，嵌入同一 `CreateFormalTaskRequest`，固定员工、空间、Release、激活修订、输入版本／checksum、审批和预算组；不接收客户端通过标记、租户或运行身份。旧版文件核验模板及请求保持可解析。
- 每份 `ScheduleRevision` 配套不可变的 `formal_schedule_revision_bindings`，关联真实发布及正向激活事件，保存原操作者、服务身份、请求摘要和控制命令。修订仍使用原 Schedule／服务身份／业务键／员工／空间；可以明确选择新的当前可执行版本。
- 应用服务分别验证管理者的 `schedule:manage`／来源读权与服务身份的 `task:create`／来源读权；复用正式 Task 的当前员工、执行资格、策略、合成输入和独立审批检查。管理者无需额外拥有 `task:create`。持久化前锁定原 IAM／来源，再核对当前权限和输入，真实服务主体、租户与空间成员均须有效。
- 同一事务提交 Schedule、修订、不可变绑定、原 Temporal 控制意图、Audit 和 Outbox。新建保持 `paused`；修订保持 `pending`，不会在请求落库时修改当前版本或 Release。前一控制结果未解决、版本冲突、撤权及写入失败不留下部分事实，也不创建 Task 或预算账户。
- 幂等键沿用租户级原命名空间；不同请求、其他操作者或 Task／Schedule 之间复用键均拒绝。修订摘要包含实际 Schedule ID；原请求确认返回原绑定和真实控制状态，仍检查当前管理及来源读权。
- 历史读取重验原发布、激活、原输入模板、控制命令、Audit 和 Outbox。灰度后仍读取原修订，停止员工后仍可证明历史；这份历史不授予新执行权限。Release 资格端口新增明确的 `schedule_id`＋正整数修订，禁止与原 Task 来源混用。
- 新增迁移 `0050_m3_formal_schedule_pin`，保留前 49 份迁移。声明不可变行、追加权限、延迟来源图、当前版本变更必须有原生确认及有历史时拒绝破坏性降级；本轮仅离线生成，**未在 PostgreSQL 执行**。
- Schedule 查询可解析正式模板；当前 Worker 明确拒绝将它送入旧版 Task 创建路径。旧界面的只改目标操作也拒绝改写正式模板；正式创建／修订服务尚未装入 API 和默认控制进程。

主要文件为 [契约](../../packages/py/contracts/src/gridcrew_contracts/formal_schedules.py)、[授权服务](../../packages/py/application/src/gridcrew_application/formal_schedules.py)、[原子存储](../../packages/py/persistence/src/gridcrew_persistence/formal_schedules.py)、[来源读取](../../packages/py/persistence/src/gridcrew_persistence/formal_schedule_sources.py)及[新迁移](../../migrations/versions/0050_m3_formal_schedule_pin.py)。完整差异与实际文件 SHA 见机器记录。

## 验证及真实失败

1796 项后台软件检查、416 项前端检查（44 个文件）通过，均无失败、错误或跳过；其中新增 51 项 Python 和 1 项前端检查，另纳入 3 项既有 Schedule 规格检查。前端报告有 402 个不同显示名称，保留原有重名计数，不将显示名称和执行用例混算。mypy 检查 1204 份 Python 源，Ruff 检查通过，格式检查报告 1525 份文件；OpenAPI／TypeScript 可复现、离线依赖锁检查通过。四个受影响 Python 包已从原离线缓存构建，13 份生产源码已逐成员核对 wheel 字节。新迁移仅生成离线 SQL。严格基线核验、1984 份源文件密钥扫描通过；完整命令、日志、来源 SHA 和结果见[机器记录](evidence/m3_s5_formal_schedule_pin_20261021.json)。后台运行保留 1 条既有 AnyIO 弃用提示；前端构建保留既有包体积提示。

已保留的失败：初次类型检查有联合模板标注、修订 Literal 及 Worker 旧模板参数诊断；修正标注并显式阻断旧 Worker。新 SQL 测试首轮 14 项通过、8 项失败：7 项将同步 `pytest.raises` 放进异步上下文，另 1 项调用不存在的停用方法；修正测试调用，保留全部拒绝断言。第二轮 41 项通过、1 项失败：员工停用后既有资格读取返回 `None`，测试错误期待仍返回事实；改为要求其不能授予当前空间资格。第三轮 45 项通过后补充歧义引用和跨对象幂等反例。前端初次 416 项检查通过，但新增拒绝用例缺少生成类型要求的 `sources`／`require_approval`，类型检查失败；补齐完整请求字段后复验。证据脚本初次误按旧数量推算格式检查应为 1521，实际保存输出为 1525；已更正证据数量，产品／测试与断言不变。格式／导入诊断与上述失败均保留原输出，不把重试当作额外完成项。

SQL 使用明确的内存 SQLite／PostgreSQL 锁和时钟端口、合成 IAM／依赖／发布／字节来源；实际 ORM、授权算法、事务、回读与拒绝路径有运行证据。已确认的控制状态是测试源向量，**没有执行原生 Schedule RPC**。前端使用 JSDOM／受控输入，不是浏览器验收。不能据此签发真实发布、计费、运行或性能资格。

## 遗留与下一步

接通原生 Schedule 控制资格及明确版本切换的回执，再将实际触发来源与正式 Task／原版本／资金／启动意图一并提交；核对原 Workflow／Run／首次启动及平台 Schedule 元数据，保留丢回执、取消、停用和撤权后的恢复语义。完成这些路径前，正式 Schedule 入口保持未开放。随后继续正式界面及 S6／S7 兼容、故障和真实运行验证。真实模型／账单／三轮评测、完整浏览器和 24 项最终门禁仍未完成。

设计依据见[架构增量](../architecture/M3_Schedule修订来源绑定增量_20261021.md)；沿用批准的任务书与架构，没有第二套调度或执行内核。
