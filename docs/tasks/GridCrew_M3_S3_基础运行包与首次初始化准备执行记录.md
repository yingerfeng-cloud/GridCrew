# M3 S3 基础运行包与首次初始化准备执行记录

日期：2026-10-22。输入 `e1d22c00a73382d49d39a6daec03b7729c39d967`，分支 `codex/m3-limited-parallel-20261004`。用户已批准有界校准“仅实现，保持关闭”；本轮完成基础运行包的具体实现及离线验证，未运行 Docker、PostgreSQL、初始化、模型或前端。

## 修改与行为

- `scripts/prepare_m3_runtime.py`、`scripts/m3_runtime_support.py`：七项明确基础服务、原固定镜像、独立项目／网络／双持久卷、随机环回端口、新开发密码和完整本地身份端点；绑定当前源码、迁移及额外公共支持文件。另生成专用数据库复验包，隔开破坏性测试库和持久运行库。
- `scripts/manage_m3_runtime.py`、`scripts/m3_runtime_resources.py`：默认离线审阅；显式数据库复验、启动、首次初始化、原请求观察与保留数据的停止。检查真实资源归属、原生 ID、镜像摘要／配置 ID、只读挂载和当前健康；内核文件锁拒绝并发。全局原资源或默认 bridge 变化停止，没有自动重跑、重建或共享清理。
- `scripts/m3_runtime_identity.py`：真实 SQL 读取原初始化 Audit／Outbox、固定策略及当前身份／状态；严格比较 JSON 标量类型，不能将 true 当作版本 1。原服务主体来自本包真实 IdP 初始化任务，数据库身份映射不能替代 OIDC 登录。
- `scripts/collect_m3_database.py`：仅发现当前必需完整清单；实际数据库结果必须逐项覆盖，不能仅凭必需模块出现或包装器成功通过。
- 新增运行包夹具和两个软件测试模块；扩展现有 PostgreSQL 初始化模块的 5 项回读用例。更新运行手册、状态与索引，见[操作手册](../runbooks/M3_LOCAL_RUNTIME.md)。

初始化仍只沿原脚本建立首次固定 39 项初始权限，不新增执行或权限内核。包内不开模型／校准、API、应用 Worker 或前端，不读取／散列／复制用户 `.env`／`.env.m3`。不自动创建资金登记、余额、Release、Task、采集主体或任何验收资格；初始资料和计划 SHA 仅用于溯源，不代替运行授权。

## 实际验证

源码指纹 `c50cbc760ad843df3d90b0395f07cb088b943c1c36cabbacc940da75a9bdaad6`，前后十个修改源码摘要一致。160 项相关软件全部通过，0 failed／skip／unexpected；包括运行包 39 项、生命周期 16 项、原数据库入口 50 项及原初始化 55 项。Docker／socket／SQL 端口替身均明确标注，仅证明软件行为，不证明真实资源、数据库或登录。

mypy 1304 源文件、十个文件 Ruff／格式、S0 原 20 份冻结来源通过。13 份历史原件与两份锁按原摘要重新核对。严格资料基线、源 Word／原型／归档、链接、密钥扫描及状态格式结果见最终机器回执；没有新增依赖或迁移。

首轮软件结果为 158 通过／2 失败：测试替换全局 socket 导致 asyncio 内部 socketpair 构造失败，以及缺报告测试预期了错误的异常类型；已把替换限制在入口函数引用并修正既有读取器的真实拒绝预期。首轮 mypy 的 6 项类型／导出错误已修正。初始失败及最终 JSON／JUnit／命令日志分别保留，没有覆盖成通过。

数据库当前实际发现 21 模块／147 项，执行数为零。新增 5 项准备核验真实原 Audit／Outbox、停用范围、未知策略 schema 及 JSON 布尔冒充版本。故障注入只在已有归属证明的合成库、迁移角色事务中进行，生产不可变触发器保持。原 0051 的 129 项通过不代替当前 0052／147 项。

未重跑完整 Python 范围。此前 `0d65f9f` 的 6113 项全量通过、原报告包装器体积错误及独立审计仍归属原提交，不能证明本轮全量通过。

## 已备妥的具体运行方案

私有包位于 `/Users/joiefu/Project/GridCrew/.tools/m3-runtime-implementation-20261022/resources/`。准备和默认离线加载均退出 0，无 `start`、`initialize`、数据库 `execution` 或实际进程锁文件。计划 SHA 为 `005f0220ea19d8f4538fe990fff801483bb5631ba3844625d0ef1888d2beac86`。

| 对象 | 本次固定值／范围 |
| --- | --- |
| 持久项目 | `gridcrew-m3-runtime-ac52342af5bd` |
| 专用网络 | `gridcrew-m3-runtime-ac52342af5bd-net` |
| 持久卷 | 同项目 `-postgres-data`、`-object-data`，停止保留 |
| 独立复验项目 | `gridcrew-m3-db-bfd23df31d7d`，与持久库完全分开 |
| 长期服务 | PostgreSQL、Keycloak、Temporal、SeaweedFS |
| 一次性任务 | Keycloak 初始化、Temporal Schema、Temporal Namespace |
| 环回端口 | PG 46119、OIDC 58720、Temporal 55880、S3 31458、Seaweed master 20778 |
| 仅保留端口 | API 29481、前端 39470；未启动 |
| 初始化 | 迁移／check、首次本地固定角色、真实数据库原回执及当前状态回读 |
| 模型、校准、资金 | 关闭、关闭、无新额度或自动登记 |
| 停止 | 原启动端点／容器 ID，保留全部卷、网络、原回执和未知占款 |

未来具体执行顺序为本包 `--validate-database` → `--start` → `--initialize`，每步成功才进入下一步。原失败／未知执行目录拒绝重试；改用 `--inspect-initialization` 读取原结果。服务或资源变化时停止取证，不用新计划清除旧状态。停机使用 `--stop`，不会删除数据。该方案只覆盖基础服务，不是完整模型运行包或 S7 全量入口。

## 遗留与下一步

具体基础服务方案已可审阅，实际 0052／147 项复验、七项服务和首次初始化仍须取得相应启动授权。用户此前暂缓 Docker，最近批准也明确仅实现；[ADR-013 后续约束](../architecture/adr/ADR-013-m3-bounded-model-calibration.md#后续约束)要求“准备并验证具体运行包后，再取得相应运行范围的明确授权”。这次不再请求已批准的实现许可。

基础服务通过后继续真实 OIDC、独立采集主体、受保护原存储、既有 Release、唯一原预算账本与校准运行资产。新卷不证明已恢复原预算来源，不能重新发 500 元或清掉未知占款。固定模型完整聊天计量／账户与账单、真实主备、720 case-run、业务浏览器、S6 恢复、S7 新克隆／空卷和另行授权 S8 均未签通过。机器证据见[本轮索引](evidence/m3_s3_local_runtime_package_20261022.json)。
