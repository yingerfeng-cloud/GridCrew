# M3 最小运行包

状态：2026-10-24 用户已明确批准[最小执行方案](../tasks/GridCrew_M3_真实验收最小执行方案.md)及 Accepted ADR-014，正在按下列步骤执行。入口默认离线；实际启动与验证见[执行记录](../tasks/GridCrew_M3_最小方案真实验收执行记录_20261024.md)，批准本身不代表 M3 通过。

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

本机当前包为 `.tools/m3-minimum-acceptance-20261024/prepared-runtime/runtime/plan.json`，SHA `c2dbcb03b72639706a7f9a706223ce989129c6cc1c24fea3025c23cb97641a72`；源与验证见[真实执行记录](../tasks/GridCrew_M3_最小方案真实验收执行记录_20261024.md)。上一轮包及早期尝试保留，源码变化后旧包不能用于启动。原资源现已重新观察，0054／存储和首轮两家回执已核验；39311／39312 及 API／三类 Worker 已真实启动。完整产品验收仍继续。

## 专用监控接收

明确启动角色时，在原环境核对后创建该角色自己的临时本机 OTLP gRPC 接收进程，绑定系统分配的回环端口。API 使用 `gridcrew-api`，三类 Worker 使用原 `gridcrew-worker-*` 服务名，沿原 SDK 和脱敏导出器采集；不连接默认 4317 或使用环境代理／OTLP 凭据。默认审阅仍不创建进程或连接网络。

接收子进程不继承业务／模型凭据，私有 nonce 仅经管道传入。角色目录内保存 0600 的原始 protobuf、SHA 和接收索引；单批 4 MiB、总计 512 MiB／4096 批，达到限制明确失败并保留原件。角色先完成自己的导出器退出，随后关闭实际持有的子进程，记录退出与排空结果。SDK 已关闭时在创建接收端前拒绝。

原环境没有登记 Prometheus 查询源，因此准备配置将该项设为空；诊断查询返回 `503 GC-OBSERVABILITY-UNAVAILABLE`，不读取默认 8889。原始 OTLP 指标仍保留。临时接收测试、成功刷新或进程退出不代表完整进程／日志／遥测覆盖，最终指标查询和 S6 隐私／可观测性仍须真实取证。

## 本次已批准的执行顺序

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

其他角色值为 `tool`、`artifact`、`agent`。这些参数只选择软件运行方式；当前产品 IAM、原资金和任务内人类审批仍须逐次实际核验。

## 未知、停止和恢复

Agent 取证合计最多 2 Task／2 次请求／2 元预留，各 Task 1 元，全部计入原 500／100／30／1 元预算。每份清单、实际原生身份、原结果、History 摘要和账号 Evidence 引用均保存在私有目录。校准仍是 `framing_unverified`，实际费用未知及占款保留。

任一家未知／失败、缺原件或核验矛盾就停止，不启动后续普通 Worker。未确认原生终态时尽力取消已知的原执行；已确认关闭后，取证失败不会再次取消原任务。取消结果未知单独保存，不能据此声明服务已经停止或资金可释放。

实际角色并发由内核文件锁约束。锁文件存在不表示进程仍活跃；应核对真实进程／会话／Temporal 状态。Agent 一旦写入首次尝试记录，同一包再次启动会在重新加载凭据或发送前拒绝。读取私有原件及原 Temporal 执行确认原状态；需要新快照时，先明确旧未知边界，再在已批准范围内准备新的有界包，不能自动重发原请求。

当前原最小方案已获批准；实际完成项以执行记录和原生回执为准。S8 另行授权。
