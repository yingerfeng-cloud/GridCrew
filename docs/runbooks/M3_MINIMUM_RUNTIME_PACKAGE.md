# M3 最小运行包

状态：2026-10-24 默认离线、未启用。对应[最小执行方案](../tasks/GridCrew_M3_真实验收最小执行方案.md)及 Proposed ADR-014。本文给出已经实现的准备／启动方式；不是当前运行许可，也不是 M3 通过记录。

## 原来源与默认审阅

准备器接收当前源码绑定的原校准前置包、明确的 Connector 目标清单和新的私有输出目录。复用原基础环境、原身份与唯一资金来源，生成 Agent／Tool／Artifact 的 v2 引用及原采集身份清单；API 使用相同原数据库、OIDC 和服务端点。只读取模型文件的路径，不读取文件或供应商 Key。

离线准备：

```sh
PYTHONPATH=. .venv/bin/python -m scripts.run_m3_reference_runtime \
  --calibration-preflight /absolute/private/calibration/plan.json \
  --connector-targets /absolute/private/connector-targets.json \
  --output /absolute/private/runtime
```

默认审阅不连接 Docker、数据库、Temporal、OIDC 或模型，也不装配 Worker：

```sh
PYTHONPATH=. .venv/bin/python -m scripts.run_m3_reference_runtime \
  --plan /absolute/private/runtime/plan.json
```

角色清单、采集者、目标、源码、预算或原来源发生变化会拒绝。角色清单不能互换；模型文件只允许 Agent 引用。服务设置逐项来自原私有基础配置，环境中的其他数据库或服务凭据不替代这些设置。

本机已生成 `.tools/m3-reference-runtime-20261024/prepared/runtime/plan.json`，源与 SHA 见[执行记录](../tasks/GridCrew_M3_S5_原专用运行包与启动接续记录.md)。它绑定原资源的历史记录，尚未重新观察当前资源；39311／39312 只是计划的本机资料／发布服务端点，服务尚未启动。

## 原方案获准后的执行顺序

1. 先核对原专用资源及默认 bridge，按原方案完成受影响数据库复验、0054 迁移和原私有对象存储检查。运行包不执行迁移、创建基础资源、赋权、登记或重置资金。原 2 元占款及全部旧任务／失败保持。
2. 准备两项独立合成资料服务及其固定 Token 引用。实际 Token 仅供对应服务与 Tool／Artifact 的受控进程环境使用，不写进计划、日志或可导出正文。运行包中的清单不证明服务已存在或已就绪。
3. 按实际归属停止原前台 API 后，启动一个 API 角色。运行包先绑定原端口，再创建应用；端口占用则停止，不自动终止或替换已有进程。API 沿原路由、原生命周期和服务端准入运行。
4. 启动 Tool 和 Artifact。它们沿原 Worker 工厂装配 v2 只读资产与当前身份，不加载模型 Key。三个 Worker 的健康端口默认 39101—39103，准备时可显式选择另一组未与原基础端口冲突的端口。
5. 在原方案覆盖的范围内，将明确的模型配置设为允许调用后启动 Agent。运行包不会改模型开关，关闭配置仍会被拒绝。Agent 加载一次 Inventory，逐家运行一个单目标校准清单，每家只接受第一条已知回执；生成账号证明后保留同一绑定启动原普通 Worker。
6. 使用原产品 API／界面准备候选、Task、Dataset 和 Suite，执行真实员工闭环、主备故障切换、完整三轮、版本对比、发布回滚、浏览器与恢复。账号探针的两个正常响应不能替代故障切换或正式评测。S7 最终完整候选及 S8 独立验收仍需各自证据。

每个角色均为明确的前台进程。例如获准后，分别在受控环境启动：

```sh
PYTHONPATH=. .venv/bin/python -m scripts.run_m3_reference_runtime \
  --plan /absolute/private/runtime/plan.json --run-role api
```

其他角色值为 `tool`、`artifact`、`agent`。这些参数只选择软件运行方式，不授予产品 IAM、费用或人类审批权限；原最小方案确认前不要运行。

## 未知、停止和恢复

Agent 取证合计最多 2 Task／2 次请求／2 元预留，各 Task 1 元，全部计入原 500／100／30／1 元预算。每份清单、实际原生身份、原结果、History 摘要和账号 Evidence 引用均保存在私有目录。校准仍是 `framing_unverified`，实际费用未知及占款保留。

任一家未知／失败、缺原件或核验矛盾就停止，不启动后续普通 Worker。未确认原生终态时尽力取消已知的原执行；已确认关闭后，取证失败不会再次取消原任务。取消结果未知单独保存，不能据此声明服务已经停止或资金可释放。

实际角色并发由内核文件锁约束。锁文件存在不表示进程仍活跃；应核对真实进程／会话／Temporal 状态。Agent 一旦写入首次尝试记录，同一包再次启动会在重新加载凭据或发送前拒绝。读取私有原件及原 Temporal 执行确认原状态；需要新快照时，先明确旧未知边界，再在已批准范围内准备新的有界包，不能自动重发原请求。

当前所有实际运行均未执行。原最小方案仍待确认，S8 另行授权。
