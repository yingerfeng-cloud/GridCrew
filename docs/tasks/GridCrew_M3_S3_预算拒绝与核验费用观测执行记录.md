# M3 S3 预算拒绝与核验费用观测执行记录

日期：2026-10-22。输入提交 `5a0c850c5d44357a3fb7a1004f2af04cfc64e8f8`，分支 `codex/m3-limited-parallel-20261004`。本轮补齐任务书第 11 节的预算拒绝与核验费用观测；M3／S3／S6 尚未整体完成。

## 修改文件与行为

七份生产源码：

- `packages/py/application/src/gridcrew_application/model_budget_observation.py`：独立、可选的服务端诊断端口，不参与资金或执行准入。
- `packages/py/persistence/src/gridcrew_persistence/model_budget.py`：实际授权／四账户检查后的首个额度耗尽记录，以及新核验费用成功提交后的通知；原幂等、行锁、精确金额、来源和 Audit／Outbox 保持。
- `packages/py/observability/src/gridcrew_observability/model_budget.py`：有限预算拒绝、成功结算、CNY 核验金额及当前 Trace 上下文；指标故障保持业务原结果。
- `packages/py/observability/src/gridcrew_observability/privacy.py`、`prometheus.py`：有限 Span／标签／日志及私有指标读取；默认租户诊断继续排除模型汇总。
- `workers/agent/src/gridcrew_worker_agent/factory.py`、`main.py`：主入口到实际认知工厂、原账本的观察器注入。

五份测试源码：新增 `tests/fixtures/m3_budget_observation.py`、`tests/test_m3_budget_observation.py`、`workers/agent/tests/test_budget_observation_native.py`；更新 `tests/test_m3_cognitive_factory.py` 和 `tests/test_m3_worker_factories.py`，保留原 Worker 注册／清理、实际来源与拒绝要求。

具体边界见[架构增量](../architecture/M3_预算与核验费用观测增量_20261022.md)。没有修改外部依赖、锁、迁移、工作流本体或实际 `.env.m3`；原 500／100／30／1 元预算不变。

## 实际验证

最终 366 项相关回归通过，零 failure／error／skip。范围包含真实账本／核验器算法的软件端口、OTel 内存导出、主入口／工厂、四维额度、确认零费用／追加超额、回滚／提交结果未知、观测故障、当前实现 pin、原有本机环回健康检查以及四份 M2、两份 M3 原 History 的严格 Replay。不是 M0—M3 全量或 PostgreSQL／真实账单验收；早期 28／118 项等重叠选择不累计。

独立本机 Temporal 两项通过，零 failure／error／skip：正常结算及“费用已提交、Activity 响应丢失后重试”。两种实际尝试分别为 `[1]` 与 `[1, 2]`，均只有一份结算、一次结算计数和一笔金额；夹具中的原 Task 取消事实保持。新增测试 Workflow 是明确的观测探针，不是生产账单或任务内核。实际父 History 分别保留，严格 Replay 不新增账本事实、指标、Span 或对象存储读写；SQL／IAM／账单／存储为声明的替身，没有真实模型调用。

完整 mypy 1270 个源、Python lint／1628 文件格式、OpenAPI／TypeScript 再生成一致性与 S0 原 20 份来源冻结检查通过。资料基线、安全及证据一致性在机器记录落地后核对。原命令、退出码、日志／JUnit、原生 History 和 12 份源码 SHA 见[机器证据](evidence/m3_s3_budget_observation_20261022.json)，私有介质在 `.tools/m3-budget-observation-20261022/`。

## 保留的失败与修正

- 首轮新增软件用例 27 通过／1 失败：测试误把“仅核验已发生费用”的 admission 用于 `mark_unknown`，它正确拒绝重启执行准入。改为独立预留 admission 的明确测试端口，再实际执行预留／发送／未知路径，未修改生产权限判断。
- 类型检查先发现旧回执的 `object` 未收窄、测试通过非公开模块导出访问 SDK Client；后发现原生测试返回 SDK／夹具的 `Any`。补类型收窄、公共 Client 和实际结果类型断言后通过，没有屏蔽规则。
- 首次 lint 拒绝无日志的异常吞没与长行；记录固定的无原始异常内容故障标记，日志自身故障也不能改变业务，再正常格式化，没有禁用检查。
- 扩大范围首次 344 通过／8 失败：三个旧工厂测试未承接新诊断参数；一个旧 Dispatcher 正向夹具未提供当前规则读取端口；四个健康检查受沙箱本机监听限制。修正参数断言，保留原五个位置参数及新增观察器确切类型；旧软件规则改为明确端口并新增规则变化拒绝，同时加入实际安装源码／依赖 pin 的 13 项既有检查。生产规则校验没有改动。
- 本机健康检查按确切环回范围复验后，与上述受影响范围共 366 项全部通过。此前失败和首次／最终两个原生运行均保留，不把重跑数量相加。

## 使用含义与遗留

金额观测只在账单来源核验及原事务成功后产生。预留、估算、未发送释放和待对账不生成确认费用；确认零费用有独立计数。诊断是尽力采集的浮点观测，可能缺失，不是精确／完整账本；提交响应未知时，即使 SQL 已有费用事实也不补写计数，不把缺口解释为免费。账本与原模型响应保持各自来源，不能由指标反向改为确认、释放资金或授予发布资格。

本轮启动接入核对确认：三类完整 CLI 仍依赖固定模型的完整消息计量及实际账户／价格来源，不能用测试计数器装配。[首轮校准提案](GridCrew_M3_S3_首轮模型校准与计量来源澄清提案.md)仍未获明确批准，本轮没有实现或开启该例外。

下一步继续完整运行资产／计量来源和评测界面的刷新恢复，再推进真实主备、费用与 720 case-run／浏览器闭环。模型、Docker、真实 PostgreSQL／S3／OIDC、前端预览及远程 CI 本轮均未运行；原预览限制和 S8 另行授权保持。
