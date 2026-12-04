# M3 本地应用准备入口

状态：2026-10-22 已实现，203 项相关软件检查通过；随后用户明确批准单 API，已在 `127.0.0.1:36556` 启动。真实 OIDC／会话撤销、固定私有桶及现有采集引用核验通过，详见[实际执行记录](../tasks/GridCrew_M3_S3_单API真实登录与受保护资产核对执行记录.md)。七项采集／校准关联资产也已单独获准[登记并核对](../tasks/GridCrew_M3_S3_采集权限与校准关联资产登记执行记录.md)；继续独立执行身份和原预算准备，应用 Worker、模型／校准和前端保持关闭。

后续[独立执行准备](M3_EXECUTOR_PREPARATION.md)新增客户端和测试，已改变全仓源码指纹；原 API 仍沿原启动来源运行，旧 plan 字节保持，不能作为新源码的重启依据。当前源码的新应用 plan 已离线生成并作原环境预检，本轮没有重启 API；实际 OpenAPI 与当前客户端契约一致。后续需要重启时仍先正常结束原自有会话，再使用相应当前来源计划，不并行占用原端口。

## 用途与来源

在已初始化的七项基础服务上启动一个本机 API，用于真实 OIDC 登录及后续受保护的 M3 资产准备。原基础运行计划保留首次初始化时的来源，新的应用计划绑定当前应用源码；后续应用代码变化无需重新初始化数据库或更换持久卷。

应用计划必须明确引用原 `plan.json` 和完整原生资源快照。所有引用为本人所有的 `0600` 普通文件，应用目录为 `0700`；拒绝符号链接、多硬链接、重复 JSON 字段、未知范围、命令或端点变化。原公共 Compose／Keycloak／Temporal／SeaweedFS 来源必须未变，原 Docker Unix 端点和容器／网络／卷身份须匹配；不能按名称接管别的环境。

原启动包装器曾失败，不能把该状态当作已通过；本入口依赖后来独立核对的原生快照，并在实际启动前重新核对真实健康与 SQL 初始化来源。来源见[本轮记录](../tasks/GridCrew_M3_S3_应用入口与原持久环境接续准备执行记录.md)。

## 准备与默认审阅

```sh
.venv/bin/python -m scripts.prepare_m3_application \
  --infrastructure-plan '<原基础运行 plan.json>' \
  --owned-resources '<经核对的完整原生资源快照>' \
  --output '<新的应用计划目录>'

.venv/bin/python -m scripts.serve_m3_application --plan '<应用 plan.json>'
```

两步均离线，不创建进程、不访问 Docker／数据库、不加载用户 `.env`／`.env.m3` 或模型 Key。新目录只保存无凭据的计划，不复制原本地开发环境文件。计划中的 API 地址、OIDC issuer、回调、数据库、Temporal namespace 和私有桶均承接同一原包，不继承旧默认端点。

应用环境使用封闭白名单，剔除外来的模型 Key、数据库／Docker 覆盖、Python 启动配置及 Uvicorn 配置。迁移 URL 不传给 API，API 的 `GRIDCREW_ENV_FILE` 指向计划中必须保持不存在的路径，所需应用配置直接来自受控环境，避免隐式读取其他本地文件。明确关闭模型发送、付费发送和外发；普通服务配置保持 `core`，不因此宣称完整 M3 Worker 已装配。

## 只读核对原环境

```sh
.venv/bin/python -m scripts.serve_m3_application \
  --plan '<应用 plan.json>' --inspect-infrastructure
```

只从原 Unix Docker 端点读取资源和原 IdP 初始化任务输出。版本表按原 M1 规则不向应用角色开放：运维预检以原迁移角色建立强制只读连接，实际确认 `transaction_read_only=on` 及唯一迁移头等于当前计划；退出该连接后，再通过原应用角色查询初始化 Audit／Outbox、实际身份和当前初始权限。前后原生 ID／全局盘点不一致、实际 schema 过旧／缺失／多头、原初始范围失效或应用来源变化均拒绝；不修改权限、执行迁移、引导、预算登记或模型请求。每次独立 `observation-*` 目录保留实际命令与结果，失败保留私有堆栈。

## 已获准的单 API 启动入口

```sh
.venv/bin/python -m scripts.serve_m3_application \
  --plan '<应用 plan.json>' --serve
```

在前台终端／可保留的执行会话中运行。入口先取得真实内核锁，重新核对原资源与初始权限、环回端口和当前来源，再用固定 argv `exec` 为唯一 API 进程；不使用 Shell、后台守护、自动重试、猜测 PID 或重建原服务。内核锁由该实际进程持有；锁文件存在本身不表示进程存活。停止时对原执行会话发送正常中断，确认原会话终止；不对端口查得的未知进程发信号，不停止基础服务或删除卷。

API 使用原应用数据库角色，首次启动可能按现有运行逻辑创建／确认本包固定私有 S3 桶。它不自动创建资金池、服务角色、Release、Task 或评测资格。后续业务登记仍通过真实登录、当前 IAM、CSRF、幂等和服务端契约。

准备阶段设置 SDK 原生 `OTEL_SDK_DISABLED=true`，保留结构化日志与数据库审计，暂不向未绑定的采集地址导出 Trace／指标。该行为已用锁定 SDK 的实际内存读取接口核验，不修改通用可观测性默认配置。现有 API 的 OTEL dependency 表示 exporter 已配置，不证明采集器可用；本阶段不据此签可观测性门禁。正式运行仍须明确采集器与完整 Trace／指标实证。

API 存活、OIDC 登录、完整系统就绪分别核验：本阶段没有应用 Worker，`/health/ready` 实际为 HTTP 200、body `degraded`，三类 Worker 均 `unavailable`；只有 PostgreSQL／Temporal／S3 不可用才合并为 unavailable／503。不能只以 HTTP 200 签完整就绪。真实登录与原资金回执读取也不能代替唯一原账本、实际余额、完整计量、模型或发布准入。

模型／校准、应用 Worker、前端预览和完整 S6—S7 验收继续按各自实际资产与授权推进；S8 另行授权。
