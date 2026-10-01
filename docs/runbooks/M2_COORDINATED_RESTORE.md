# M2 协调切点与空目标恢复

本手册对应S6 / M2-17，不是M1备份的改名。S6 已单独提交 `614c130`；2026-10-01 S7全新克隆、三类恢复和恢复后浏览器合取已通过，见[最终S7引用](../tasks/evidence/m2_s7_final_gate_references.json)及[执行报告](../tasks/GridCrew_M2_执行与验收报告.md)，候选冻结后停止、S8尚未执行。工具限定新建自有 `gridcrew-m2-s6-dr-*` / `gridcrew-m2-verify-*` 本地Compose项目；不控制既有用户项目，不提供生产切换或自动启用计划，不声称生产容灾认证。

## 一致性与权限

`scripts/m2_backup_restore.py` 分别导出 GridCrew、Keycloak、Temporal 主库、Temporal Visibility 的锁定 PostgreSQL custom archive，另保存 S3 实际对象字节、Content-Type 和受控 SHA-256 元数据。四库逐表有序正文 SHA-256、对象/函数所有者与 ACL、默认权限、序列值摘要在停写窗口开始和结束核对；恢复后再次与源/manifest 核对。ArtifactVersion 引用另与实际对象比较，不把 Artifact 与 Evidence 合并。

M1 工具默认 `--no-owner --no-privileges` 不变。M2 使用各库原领域所有者恢复，保留 archive ACL/default privileges，不在恢复后全表重新授权；目标的角色和初始数据库权限必须由原锁定初始化建立。原生 ACL 回放是增量授权：空目标的初始化默认 arw 会在建表时继承，可能使不可变事实额外保留 UPDATE。因此仅在已核验全空、停写、默认权限与源批准 bootstrap 相同的目标，导入前收窄这一个默认表授权；archive 随后恢复逐表原 ACL 和原默认授权。权限摘要按实际 grantee/grantor/privilege/grant option、owner 比较，规范化 ACL 数组排列和 NULL 的隐式 owner 权限，不忽略真实多授予。任一内容或权限差异即失败，部分目标保留调查，禁止在非空目标反复导入。

源/目标必须是不同 Compose 项目、不同专属网络、实际回环发布端口；URL 中数据库名和角色必须与本项目匹配。PG/S3 必须健康，所有已存在的写入口、publisher、dispatcher、三类 Worker、Keycloak、初始化/迁移进程及管理入口均不得运行。不存在的服务表示本隔离项目未开放该入口，并非生产全量写入者证明。主库不得有四库客户端连接或 prepared transaction；工具不终止未知连接来绕过门禁。

## 停写与持久层切点

1. 拒绝新业务写入；通过正式服务端管理将本环境全部 Schedule 暂停，记录未完成 Task、命令与未知回执。已有运行与之后发生分开处理。
2. 停止本自有项目的 API/Keycloak、publisher/dispatcher，再让三类 Worker 正常排空并停止。不得暂停保留回归环境代替新隔离源。
3. 工具首先通过真实 SDK 验证本 namespace 的 Schedule 均暂停并保存 namespace UUID、Schedule ID、Run 引用和实际 History。此清单发生在 Temporal 停止之前，不冒称最终切点 History；恢复权威是随后完整主库/Visibility dump。
4. 显式 `--stop-owned-temporal` 仅停止刚核验的本项目精确 Temporal 容器。正常退出、全部写入者关闭及无数据库客户端核验之后开始切点计时。冻结 Server 避免后台 timer/visibility 写入使两库不同切点。
5. 导出四库与 S3，重验原数据、权限、对象 hash 和稳定容器身份/状态，最后写完整 manifest。失败的私有 incomplete 目录保留，无完整成功 manifest 不算可用备份。

所有 URL/访问凭据只通过受控环境提供，前缀为 `GRIDCREW_M2_BACKUP_`：`PROJECT`、`GRIDCREW_DATABASE_URL`、`KEYCLOAK_DATABASE_URL`、`TEMPORAL_DATABASE_URL`、`TEMPORAL_VISIBILITY_DATABASE_URL`、`ADMIN_DATABASE_URL`、`S3_ENDPOINT`、`S3_ACCESS_KEY`、`S3_SECRET_KEY`、`S3_BUCKET`、`NAMESPACE`。管理员连接只用于核验本项目客户端；四库 dump/restore 不以超级用户导入。不得打印环境、完整连接串或 Docker Config.Env。

```bash
uv run python scripts/m2_backup_restore.py backup \
  --output '<new private backup directory outside Git>' \
  --stop-owned-temporal
```

备份目录 0700，完整 dump、History、对象及 manifest 为受控敏感介质，文件 0600。Keycloak 内部凭据材料与业务输入会在 dump/History 中；不是普通报告或仓库附件。生产加密、密钥、保留和网络策略不是此本地验证工具的替代品。

## 空隔离目标与防双跑

建立锁定相同 image ID 的空 PG/S3 支持服务，仅创建、不要启动目标 Keycloak/Temporal 容器。不得先运行目标 Temporal schema/namespace bootstrap、Alembic 或 realm 初始化再声称空恢复。源保持停止；target 与 source 不共享网络，所有 Schedule 继续暂停。不要同时启动两份相同业务 Schedule 或同一原 Task 的双份 Worker。

目标凭据前缀 `GRIDCREW_M2_RESTORE_`，字段同源；原 namespace 名保持不变。四个目标库只要存在 public relation/function 或额外用户 schema 均拒绝，目标桶已有任意对象也拒绝。manifest 不完整、含开启的 Schedule、archive 路径越界/摘要不符、源改动、相同源目标、版本不一致或任一写入者存活均拒绝。

```bash
uv run python scripts/m2_backup_restore.py restore \
  --backup '<private complete backup directory>' \
  --confirm RESTORE_M2_TO_EMPTY_ISOLATED_TARGET \
  --receipt '<new private persistent restore receipt>'
```

回执中的 `persistent_restore_seconds` 包含四库/S3导入、校验及下述原生成员退役部署屏障，不是业务 RTO；`task_resumption_verified`、`business_rto_verified` 必须保持 false，直至外部业务门禁真实证明。工具不会重建 Task、启用 Schedule、发送恢复命令或直接改执行状态。持久层通过后才可仅在目标启动原版本 Server，再启动 Worker/受控 dispatcher/API，完成下面业务验收；源仍不能与目标双跑。回切源需明确停掉目标，按 Temporal → Worker → dispatcher/API 顺序恢复并核验，Schedule 最后经明确管理动作才可启用。

Compose TCP 健康不等于恢复后 Matching 可服务。首次 Query 返回 `UNAVAILABLE/Not enough hosts`，其目标稍后未重启已可查询；下一次真实目标却出现 ringpop bootstrap Fatal/transport error，Supervisor 自动重启一次，不属于纯就绪延迟或通过结果。锁定 [v1.31.2 monitor](https://github.com/temporalio/temporal/blob/v1.31.2/common/membership/ringpop/monitor.go) 保存48小时成员记录，但 bootstrap 只选择最近20秒心跳；迁移到隔离网段后仍新鲜的源地址不可达。当前工具保留全部原成员行，导入/校验后、Server仍关闭时最多45秒只读等待原生心跳筛选自然排除旧地址，单独记录实际耗时，不直接删表、改时钟/配置或漏备份成员。

部署屏障之后，验证夹具仍在原队列最多90秒观察本次唯一 Worker identity 的真实 poller，只对只读诊断的 UNAVAILABLE/DEADLINE_EXCEEDED 等待；UNKNOWN/transport、鉴权等错误仍直接失败，不用扩大重试掩盖 Server Fatal。它不改产品 RPC deadline、业务计时或 SDK 重试。需核验目标 Server 始终同一实例/无重启、原 History 和关闭，不能用端口通畅或固定 sleep 冒充原队列就绪；其自身加入机制另见 [锁定 factory](https://github.com/temporalio/temporal/blob/v1.31.2/common/membership/ringpop/factory.go)。

## 实际验收分层

服务端停写配置 `GRIDCREW_API_MAINTENANCE_MODE=true` 默认关闭且无公开开关；开启时认证事务与所有变更请求返回503/`GC-MAINTENANCE-MODE`。只读仍受原权限约束，但会话刷新可能写库，因此真正切点必须继续关闭 API/全部客户端。业务恢复夹具使用实际ASGI路由和三个host SDK Worker，不声称浏览器、外部API监听或三个Worker容器。配置/构建/原执行引用存入私有伴随清单；第九原前置环境已真实通过四状态恢复子门禁，S6合取和S7最终验收仍须另外完成。

默认Docker地址池耗尽时，仅在明确批准的目标私有配置加入 `GRIDCREW_M2_DR_EXPLICIT_SUBNET`。单独IPAM override不默认加载；入口逐次检查小RFC1918范围、专属目标名称、已有同名网络所有权/实际子网、其它Docker网段以及当前macOS主机IPv4路由。冲突或其它操作系统未经验证的路由盘点直接拒绝，不改全局Docker配置/用户网络。当前批准网段仅本次目标 `10.250.0.0/24`。业务入口 `--prepared-workspace` 只复用成功初始化、健康/零重启、真实回环端口、源业务schema全空且无旧业务journal/cut、目标容器0的私有前置环境；已有业务或部分恢复不得重跑该入口。

共享本地Docker VM上保留多个证据环境时，新身份容器可能因系统杀死Java进程而启动失败；已有失败环境保持原状态，不以Supervisor后续健康替代通过或在原有业务源重跑初始化。专属灾备 override 仅对新建容器施加1GiB内存上限和128/384MiB JVM堆，源启动发生重启即拒绝；基础服务和锁定镜像版本不变。实际Killed日志不等于已证实OOM根因；首次故障和不确定性须记入证据。

`scripts/verify_m2_persistence_restore.py` 是独立的持久层子门禁，不是最终 `verify-m2`：新建随机源/目标、生成 0600 独立环境，真实迁移与 Keycloak 初始化、两个原生技术 Workflow 和暂停的技术 Schedule、S3 技术对象。仅停止新源；恢复后新发服务 OIDC Token 核验原主体、原 namespace UUID、原完成和等待 Run/History、原等待 Run Signal 续跑、严格 Replay、原权限反例、S3 字节/元数据、计划暂停/零发生、非空拒绝和源未变。此探针不是正式 GridCrew Task，也不冒称人类 OIDC/browser、四状态恢复或业务成果。

一次性初始化使用真实退出码核验，不把 `compose up --wait` 对退出0的误判当作初始化失败或重新执行。`--empty-workspace` 只接受两个项目均无容器的原私有配置；`--prepared-workspace` 只接受七个精确正常前置源服务、源业务库仍全空且目标没有容器的情况。已有 schema/业务事实或部分恢复不走这两个入口。首次权限失败的原切点只能由静态限定 `test_m2_retained_persistence_cut.py` 到新空目标核验；原 manifest/dump/失败目标保留，不重造原 Run。它仍不是全新子门禁证明。

```bash
uv run python scripts/verify_m2_persistence_restore.py
```

失败或通过的本轮源/目标服务、卷、History、私有文件均保留供核验，不删除其它项目。超时应读取原进程，不重启创建第二组数据来掩盖原状态。临时目录和确切项目/Run 引用保存到 S6 证据。

最终 S6 合取仍要求真实业务完成 / waiting_input / waiting_approval / compensation_pending 四类原 Task 及原 Run/链恢复：重新人类 OIDC 登录，校验补参/审批/恢复权限，通过正式命令继续原任务，成果/证据/审计和原生关闭一致；暂停的正式 Schedule 不双跑，测量切点、丢失/重复和业务恢复时长。不得用上述技术探针、M1 备份或 Worker 重启代替。S6 通过并单独提交后才能进入 S7，S7 冻结后停止，S8/M3 不执行。
