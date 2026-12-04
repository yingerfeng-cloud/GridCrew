# M3 本地初始权限

状态：2026-10-22 已按本次单独授权，在原七项专用基础服务上完成首次固定权限初始化和真实 Audit／Outbox／身份回读；相关 PostgreSQL 用例包含在 147 项真实通过范围中。原启动包装器失败保持，独立原生核对及初始化来源见[执行记录](../tasks/GridCrew_M3_S3_数据库复验与基础服务初始化执行记录.md)。校准保持关闭，本文不授权其他服务或模型启动。

## 用途与边界

默认 `tenant_admin` 的自动基线排除 M3 创作动作，普通权限接口禁止自授权及管理权限再委派。沿 [IAM 运维手册](IAM_OPERATIONS.md)已有开发 fixture 例外，在唯一的 `scripts/bootstrap_local_identity.py` 中提供显式、默认不启用的首次安装选项。

固定本地管理员取得独立角色 `m3-acceptance-operator-initial-v1` 的 39 项明确动作；普通成员和服务主体不取得该角色。原四类自动基线和日常服务端规则保持，后续新增动作不会自动进入固定清单。该角色不会创建 Task、Release、共享预算、校准 Plan、模型资格或评测／发布结论。

## 首次安装条件

未来执行必须使用已审阅、明确获准启动的独立运行包。本次[基础运行包](M3_LOCAL_RUNTIME.md)已获单独授权并完成首次赋权；不能对当前非空持久库再次初始化。早期资源蓝图和已失效来源不能作为新启动方案。

- `dev`／`test` 环境、显式启用测试 IdP、`test-start-dev` 模式。
- `postgresql+asyncpg`、精确 `127.0.0.1` 和非特权端口、`gridcrew` 或 `gridcrew_migrator`、非空本地开发密码；数据库仅允许受限的 `gridcrew`／`gridcrew_test*`／`gridcrew_m3_*` 名称。拒绝查询参数和外部主机。
- issuer 为 `http://127.0.0.1:<非特权端口>/realms/gridcrew-local`，没有用户信息、查询或 fragment。初始化只建立映射，真实 OIDC 须另验。
- 实际恰有一个已应用迁移，等于仓库唯一 head；租户、主体、Audit、Outbox 均为空。无法确认空库即拒绝。
- 原本地管理员明确出现一次；提供当前源码 SHA、初始化计划 SHA、非 nil 请求 UUID 和最多 512 字符的原因。SHA 仅是溯源字段，不是用户批准、运行时授权或模型凭据。

在未来获准的初始化中，明确提供以下选项；占位符由实际运行包产生，不能用常量冒充来源：

```sh
GRIDCREW_ENV_FILE='<本次包的本地配置路径>' \
.venv/bin/python -m scripts.bootstrap_local_identity \
  --human '22000000-0000-4000-8000-000000000001=Local Test Operator=operator@example.invalid' \
  --human '22000000-0000-4000-8000-000000000002=Local Test Member=member@example.invalid' \
  --service-subject '<实际本地服务主体 sub>' \
  --initialize-m3-acceptance-operator \
  --initialization-source-sha256 '<当前源码指纹>' \
  --initialization-plan-sha256 '<本次计划校验值>' \
  --initialization-request-id '<本次请求 UUID>' \
  --initialization-reason '<明确原因>'
```

未选择该选项时只沿用原流程；缺参或未选择却提供附加字段均拒绝。不要为此修改用户实际 `.env.m3`。

## 原子性与未知结果

所有初始化共用同一事务级 advisory lock。首次 M3 安装先查空库，再在同一事务建立身份／角色／Assignment／Audit／Outbox，提交前再查源码。使用真实 bootstrap System 主体，首次安装的 `policy_versions=[]`，不伪造人工上下文。

任何失败均回滚整个事务。并发首次安装最多一份提交，后一个因非空拒绝；真实 PostgreSQL 并发用例已准备而未执行。丢回执时停止，按原请求 UUID 读取 Audit／Outbox 和实际 Assignment；不能换请求、清库或换卷重建权限。既有数据库不能补权，停用的自定义权限不能由普通重跑恢复；日常变更仍走受保护 API。

## 验证与下一步

本轮基础运行包加入原请求 SQL 回读及当前范围检查，160 项相关软件通过；新增 5 项 PostgreSQL 检查，当前 21 模块／147 项仅发现。准备并验证的具体启动／停止方案见[本轮记录](../tasks/GridCrew_M3_S3_基础运行包与首次初始化准备执行记录.md)。以下是原初始化入口的当轮验证范围。

55 项初始化软件检查及兼容检查合计 168 项通过，mypy 1293 个源文件通过。新增 6 项真实 PostgreSQL 用例进入必需入口；当前 20 模块／137 项只发现、未执行。此前 129 项通过仍只对应 0051。

继续实际执行／独立采集身份、既有 Release、原持久资金和存储运行包。具体修改、原件和限制见[执行记录](../tasks/GridCrew_M3_S3_本地初始权限与数据库验证准备执行记录.md)，不据此签署阶段通过。
