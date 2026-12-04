# M3 本地基础运行包

状态：2026-10-22 已按单独授权完成 147 项真实数据库复验、原七项基础服务及首次初始化。原 Compose／观察失败保留，最终检查器已直接读取原资源与 SQL 回执；全新两步启动修正仍待另行新环境实证。校准保持关闭；本手册不构成其他启动授权，具体资源及来源见[真实执行记录](../tasks/GridCrew_M3_S3_数据库复验与基础服务初始化执行记录.md)。

后续应用代码使用[单 API 应用准备入口](M3_APPLICATION_PREPARATION.md)固定当前来源并重新观察原七项服务／SQL 事实；不改原初始化计划或重建非空数据库。该单 API 后来已单独获准启动，真实登录／私有桶和原采集引用核验通过，详见[实际记录](../tasks/GridCrew_M3_S3_单API真实登录与受保护资产核对执行记录.md)。没有启动应用 Worker、模型／校准或前端。

## 范围

复用仓库已固定镜像与原初始化脚本，提供七项基础服务：PostgreSQL、Keycloak 及其初始化、Temporal Schema／Server／Namespace、SeaweedFS。四项长期服务必须实际 healthy，三项一次性任务必须退出 0。全部设置 `restart: no`，只在本机环回地址开放明确端口。

包内另有一个独立 PostgreSQL 复验计划。它的项目、网络、卷、端口和数据库均与持久运行环境分开；先完成当前源码的数据库复验，才允许启动基础服务和首次初始化。集成夹具会重建测试库 `public` schema，不能连接持久运行库或原预算库。

本包不启动 API、应用 Worker、前端或模型，不创建评测／发布资格。它为后续实际身份、私有存储、Release、原预算来源和受控模型接入提供基础服务，不能代替这些资产的真实验证。现有 Python 应用镜像不包含本入口所需的完整宿主脚本／源码，因此初始化明确使用仓库 `.venv`，不能直接把现有应用容器作为完整 M3 运行包。

## 离线准备

从仓库根目录运行，输出目录必须不存在：

```sh
.venv/bin/python -m scripts.prepare_m3_runtime --output .tools/m3-runtime-review-new
.venv/bin/python -m scripts.manage_m3_runtime --plan .tools/m3-runtime-review-new/plan.json
```

两条命令均不访问 Docker、数据库或模型，不读取用户实际 `.env`／`.env.m3`。包绑定当前源码、迁移头、固定 Compose 以及 Keycloak／Temporal／SeaweedFS 公共支持文件摘要；源码或支持文件变化后，启动／初始化拒绝旧包。不能手改旧包迁就新源码。

目录为 `0700`，计划、Compose、本包新生成的开发密码及宿主环境文件为 `0600`。唯一 `0644` 的 `realm.json` 只含公共身份和环境变量引用，供容器非 root 用户读取；不含密码值，宿主父目录仍为 `0700`。不要提交、复制到聊天或公开环境文件。

项目为 `gridcrew-m3-runtime-<run>`，专用网络和两个持久卷均由该项目命名。五个实际基础服务端口与未来 API／前端的两个保留端口互不重复；后两者不是已经启动的界面。IdP issuer、token／JWKS／退出端点和浏览器回调均绑定本包，不沿用旧端点。

## 取得这次具体启动授权后

以下各模式必须逐步成功，不自动串行重试：

```sh
.venv/bin/python -m scripts.manage_m3_runtime --plan '<本次 plan.json>' --validate-database
.venv/bin/python -m scripts.manage_m3_runtime --plan '<本次 plan.json>' --start
.venv/bin/python -m scripts.manage_m3_runtime --plan '<本次 plan.json>' --initialize
```

`--validate-database` 调用原独立 PostgreSQL 入口，实际报告必须覆盖当前全部必需用例并完成其专用资源清理。随后独立发现完整清单，逐项核对空库／M2 升级和其余报告；仅“模块出现过”不足以通过。当前是迁移 `0052_m3_model_calibration`、21 模块／147 项，本次真实通过归属执行记录中的 `b0b8...` 来源。既有失败或未完成执行目录只检查、不重跑。

`--start` 先核对真实数据库报告，再检查环回端口、全局资源和名称空缺，显式固定本机 Unix Docker socket，只启动七项服务。先等待四项长期服务及原 Schema 依赖，再按原生 ID 等待两个末端任务的确切双零退出，避免 Compose 将正常终止当作服务故障。检查原生容器／网络 ID、卷创建时间和标签、镜像 RepoDigest 与配置 ID、只读挂载、专用网络及实际健康；可选 Health 用 Go `index` 读取，Desktop 只接受精确 `/host_mnt` 前缀与完整已审阅路径对应。既有容器、默认 bridge、卷或未知资源变化均停止并保留日志，没有通用休眠例外或清理共享资源的命令。

`--initialize` 要求原七项服务仍健康且原生 ID 未变，使用原迁移角色升级并检查当前 schema，再调用唯一的首次本地初始化入口。实际服务主体来自本包 `keycloak-init` 原生任务的输出；固定本地管理员才取得原 39 项初始动作，普通成员和服务主体不取得该角色。详见[本地初始权限](M3_LOCAL_INITIALIZATION.md)。初始化后从真实数据库回读原 Audit、Outbox、策略、当前状态和实际身份，输出的 ServiceIdentity ID 与 Principal ID 分开保存。

同一包通过内核文件锁拒绝实际并行操作。文件存在不等于进程仍在运行。启动或初始化已有执行目录即拒绝新尝试；失败保留原件，不自动重发、清库、换卷或重建停用权限。

## 原请求观察与停止

初始化成功或结果未知后，先读取原请求，不能重跑初始化：

```sh
.venv/bin/python -m scripts.manage_m3_runtime --plan '<本次 plan.json>' --inspect-initialization
.venv/bin/python -m scripts.manage_m3_runtime --plan '<本次 plan.json>' --stop
```

观察只检查原基础服务及读取数据库，不执行迁移或赋权。原回执不一致则失败；当前权限停用或策略 schema 不受支持时，不标记当前范围可用。即使初始事实完整，`oidc_login_verified` 和 `model_run_ready` 仍为 false，不能把数据库映射冒充真实登录／发送准入。

停止固定原启动时的 Docker 端点，逐个按原生容器 ID 执行 `container stop`，每步核对既有资源与本包归属。所有容器、网络和卷保留，尤其不删除原账目／未知占款；没有 `down -v`、`rm` 或 `prune`。源码更新后仍可按原计划停止原资源；原生归属改变则拒绝猜测替代目标。启动失败只保存已能证明的部分资源，后续新增或变化的未知资源须先人工核对，不能通过新包绕开。该入口没有自动恢复启动功能。

`start/`、`initialize/` 及独立观察／停止目录保存原始命令日志、真实结果、资源盘点和失败堆栈。本次原包装器保持 failed，实际初始化记录在独立 `native-initialization/`；其停机需以本轮原生快照和确切 ID 核对，不能假定旧包装器存在完整 ownership 回执或重跑初始化。资金登记、实际余额、唯一原预算数据库及独立采集身份均不由本包生成或假定；固定 500／100／30／1 元上限保留，不能因新项目重新发放额度。

本轮具体包、软件结果及尚未执行项见[准备执行记录](../tasks/GridCrew_M3_S3_基础运行包与首次初始化准备执行记录.md)。后续受控模型校准和正式运行仍需完整资产及相应授权，S8 另行授权。
