# M3 S4 最终成果与交付事实发布执行记录

日期：2026-10-17；输入 `c328c85`。前一目标轮次已实际补齐 M2 基线资料并交付聚合器，属于有代码/证据变化的进展。本轮继续原 M3 目标，不改变 Docker/PostgreSQL 与前端预览暂缓、S8 另行授权、24 项最终标准或 500/100/30/1 元上限。模型请求和费用保持 0。

## 修改文件与行为

- `application/task_delivery.py` 增加原 Task 稳定交付操作 ID/业务摘要，支持尚无认知结果时建立同一补偿围栏。`contracts/task_delivery.py` 增加只含实际引用、Run/代际、主输入、输出、独立主体和时间的专用交付 Evidence 契约；不存原始模型正文。
- `persistence/task_agent_delivery.py` 返回由实际 SQL/原生核验过程派生的绑定，拒绝一次核验过程中的来源变化；原有完整计划读取接口继续保留。`capability_publication.py` 只将既有输出字节/发布主体核验扩展到真实交付请求，不构造伪造的能力步骤。
- 新增 `persistence/task_agent_delivery_publication.py`：原计划与完整结果重新读取，经 M1 创建/上传/字节回读，再在交付互斥锁下复核原来源、主输入、输出、完整图和最新发布主体 IAM。`agent_delivery` 操作、专用 Evidence、成果关联、`agent_result` TaskDeliverable、Audit 与 Outbox 同事务提交，返回原 Task 已兼容的结果形状；不写 Task 状态。重复调用校验原事实后返回同一结果。
- `application/artifacts.py` 禁止通过普通 Evidence 创建入口伪造专用 kind。`persistence/models.py` 和新迁移 `0044_m3_task_agent_delivery.py` 准备两个按 Task 的部分唯一索引、延迟图校验及不可变身份/证据保护；原迁移不改。迁移集成测试 head 更新至 0044，三个真实 PostgreSQL 反例只准备、未执行。
- 新增真实完整成果软件夹具、26 项发布器测试和 4 项索引/公开 Evidence 反例；实际 HTTP 专项从 5 增至 8 项，覆盖正式发布实际资料/引用成果和原始证明的晚撤销拒绝。

内部动作、范围、事件、原 `primary` 返回字段及取消围栏语义见[权限/事实增量](../architecture/M3_交付发布权限增量_20261017.md)。没有新增外部依赖或改锁；Temporal、Model/Tool Gateway、Artifact/Evidence 独立边界保持。

## 验证与真实边界

定向软件 **58 passed**，50.86 秒；定向真实本机 HTTP **8 passed**，8.06 秒。最终完整软件 **2703 passed / 369 deselected**，158.82 秒，0 skip，1 个既有 Starlette 提示；原 M2 History 回放已纳入完整回归。369 项明确不计为软件通过，上述 HTTP 另行实际执行，原生数据库/浏览器仍未运行。

mypy **730 源文件**、Ruff、**922 文件**格式、OpenAPI/TS 可复现和 S0 **20 源冻结**检查通过。contracts/application/persistence 三包离线构建，**7 个生产模块**的 wheel 字节与源码一致；91 个第三方锁记录和两锁保持。0043→0044 升级及对应降级 SQL 已离线生成，未连接或操作数据库；不能用 DDL 生成或软件 SQL 替身证明 PostgreSQL 约束生效。

SQL、原生来源、IAM/Registry 和对象存储为明确的软件组合边界；HTTP 服务真实，完整软件中的 SDK 本机服务与旧 History 回放真实运行。M1 Artifact 服务、能力执行/结果读取、聚合器和发布器是实际生产实现，但本轮没有默认 `DELIVER` Worker/CLI 部署、真实 PostgreSQL/MinIO 或完整 Task 交付运行。

## 失败与修正

首轮 25 项发布测试得到 **11 failed / 14 passed**：测试错误地使用操作列表第一项，该项是此前真实执行产生的 Skill 操作；部分故障因此修改了错误对象。改为按实际交付操作 ID 定位，取消竞态夹具只追加交付围栏、不覆盖原能力操作，原 25 项全部通过，生产逻辑没有为此放宽。

公开 Evidence 空白反例首次期待统一受控生产者错误，但既有 trimmed 校验已更早拒绝；改为分别断言两个实际拒绝原因，保持无副作用。mypy 曾发现测试 lambda 无类型及 HTTP 场景重用不同类型局部变量；修正测试类型。长行/import/格式检查的失败及修正日志保留。原生 Evidence 转类反例明确接受既有共享不可变保护先行拒绝，未删除 M1 约束。

补审发现主输入一致性检查过宽：只验证 `primary` 属于原模型输入集合，仍可能接受另一份已授权辅助资料。新增反例先得到 **1 failed**，随后收紧为 M3 任务准备固定的首项目标输入，并在 0044 图约束关联原 ModelCall 的相同引用。修正后 58 定向、8 HTTP 及 2703 全量重新通过；保留补审前 2702 全量通过日志，不将该旧结果作为修正后的证明。

源码、日志、DDL、构建 SHA 与最终资料/安全检查见[机器记录](evidence/m3_s4_task_delivery_publication_20261017.json)。没有读取、输出或摘要真实 `.env.m3`/Key，没有启动 Docker、数据库、前端或付费模型请求。

## 遗留与下一步

继续将此发布器接到成果 Worker 的原生 `DELIVER` Activity，沿原 Task 内核实现 M3 结果投影、取消补偿/待补偿控制及稳定围栏，再补 CLI 实际部署资产与受治理运行验证。不能将本轮发布器测试写成默认任务闭环或 S4 整阶段通过。

真实模型计量/价格与预算结算、并发主备、补参/审批/接管/Continue-As-New、三轮评测、员工发布/回滚、完整浏览器、原生数据库和故障恢复仍待完成。目标保持活动，完整 M3 未完成。
