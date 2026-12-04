# M3 校准运行包

**2026-11-17。** 本页保留历史校准运行包的读取和维护方法。当前 M3 的主备专项已结束，业务请求由 Model Gateway 发往 OpenAI。百炼和火山均已停用。[当前业务执行方案](../tasks/GridCrew_M3_真实验收最小执行方案.md)

2026-10-22 更新：[原预算已登记，首次运行失败](../tasks/GridCrew_M3_S3_原预算登记与首次校准运行执行记录.md)，原库／Temporal 核对确认 0 Task／0 占款／0 发送。0053 修复与替代校准具体包已准备，原库迁移／新运行待批准。以下“未执行／缺预算”仅保留原准备时点，不作为当前结论。


默认关闭的装配／运行入口已实现，真实运行尚未执行。[准备记录](../tasks/GridCrew_M3_S3_校准运行包与真实前置核对准备执行记录.md)保留来源、失败和验证；[原五项已获准并真实登记](../tasks/GridCrew_M3_S3_独立执行身份真实登记与权限核验执行记录.md)。当前真实预检仅缺原资金登记与单一来源标记；资金、校准及应用 Worker 未启用。

## 离线准备与默认审阅

```sh
.venv/bin/python -m scripts.run_m3_calibration \
  --funding-plan '<当前源码的资金准备 plan.json>' \
  --executor-plan '<原五项登记 plan.json>' \
  --model-env-file '<明确指定的模型配置文件>' \
  --output '<新的私有校准目录>'

.venv/bin/python -m scripts.run_m3_calibration --plan '<校准准备 plan.json>'
```

准备只读取受控来源和冻结的公开参考价，不读取模型配置／密钥或启动服务。它生成运行请求 UUID，固定原租户／组织／空间、两家目标、目录摘要和最多 2 Task／8 请求／2 元；实际 Principal 不造假，登记 Task 列表为空，凭据 binding ID 为 null。这是准备清单，尚不是 `CalibrationPlan`。

原五项计划是历史登记来源，checksum／范围须相同，实际身份还要由真实回执和运行时读取证明。当前运行代码与原登记源码分别保存，不把旧源码指纹当作当前代码。凭据只保存原受控引用，不进入计划或摘要。

## 显式只读预检

```sh
.venv/bin/python -m scripts.run_m3_calibration \
  --plan '<校准准备 plan.json>' --inspect
```

读取原七项资源、数据库、真实 OIDC／API、采集身份、关联 Release 及原资金，核对单一资金来源标记。原私有桶只做认证 HEAD 与匿名列表拒绝检查，不创建桶。实际执行回执若存在，再核对 IdP 原客户端／service-account、原 secret 引用以及实际服务的四项动作／范围／策略版本；缺失不补 ID。

预检不读取 `.env.m3`／提供方密钥，不构造凭据快照、不注册 Task、不启动校准 Worker。缺项结果为 `observed_prerequisites_incomplete`，退出 0 仅代表读取完成。无原预算登记或来源、无实际执行身份时，运行模式也会在密钥／Worker／Task 前拒绝。

已有原 `run-plan.json` 时，inspect 还会在原库只读核对清单和发送计数；该 SQL 读取明确不声称当前 Temporal 状态，不重建凭据或重发。原生 History 仍需核验其实际执行来源，不能从本地文件或观察超时推断任务已停止。

## 确定运行范围获准之后

```sh
.venv/bin/python -m scripts.run_m3_calibration \
  --plan '<同一校准准备 plan.json>' --run
```

该模式需要相应运行授权；本轮没有调用。五项登记、资金登记或软件通过均不自动授权它。Runner 不登记资金，必须先有原资金回执与单一来源。

前置项齐备后，按 SQL 实际 active 服务／版本、ExternalIdentity 和当前 IAM 组合执行／采集主体；人类、执行和采集三个 Principal 必须不同。仅在这时读取明确模型文件，拒绝普通 `calls_enabled=true` 或不完整配置；所有字段显式提供，环境变量不能替换该文件的模型密钥、预算或服务来源。

从这次真实内存快照自动生成 binding ID，再构造 15 分钟的严格 `CalibrationPlan`，绑定实际身份、既有 Release、固定两目标、合成探针和原预算。保存私有清单／摘要及元数据后，单独 `CalibrationSwitch` 只匹配这一 run ID、checksum 和期限，普通模型开关保持关闭。没有密钥值、密钥文件摘要或密钥内容摘要进入清单。

只启动现有校准队列的一个诊断 Worker。先看到本进程的 Workflow／Activity 原生 poller，再由现有 `calibration_runtime.launch` 原子登记 Task／占款并启动原 Temporal Workflow；不接入普通 Agent／Dispatcher 或另建执行内核。完整驱动有 680 秒上限，原 Task 300 秒、一次物理发送和无自动切备／探针重试仍由原组件控制。

成功取得原生结果也只保存未核验观察、停止原因和父 History。账单前实际费用仍未知，不释放占款，不签发员工执行、评测或发布资格。现有生产解码器遇到 `framing_unverified` 会停止整份清单，不能为了收齐两家或八次回执自动继续、扩大样本或新开清单。

## 中断与原件

本机内核锁拒绝并行驱动。严格 Plan 或原启动标记已存在时，`--run` 在加载密钥前拒绝重新运行；不能重建 inventory binding 冒充原快照。查看原事实使用 inspect，不能重置原 Task、清单或占款。

原生／数据库回执丢失时保留原意图、未知结果及占款，不自动重发。已知原生执行发生错误时尽力请求其取消；取消 RPC 的结果不等于确认终态，失败另存安全类型。每次执行写独立私有回执，保留首次失败；模型原字节和 Evidence 仍由原 Gateway／SQL／私有对象存储留存。

本入口仅执行默认审阅和真实只读预检，五项实际登记由单独获准的登记入口完成。当前 253 项相关软件通过；准备来源的 6 项临时本机 Temporal 软件／Replay 使用合成 Activity，不是实际提供方或完整 Runner 运行验收。[下一次具体运行范围](../tasks/GridCrew_M3_S3_原预算登记与首次校准运行方案.md)已准备但尚未执行。完整计量、两家真实主备、账单、720 case-run、业务浏览器及 S6—S7 仍待完成，S8 另行授权。
