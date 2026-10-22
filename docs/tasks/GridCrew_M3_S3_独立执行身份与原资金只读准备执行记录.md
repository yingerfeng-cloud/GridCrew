# M3 S3 独立执行身份与原资金只读准备执行记录

日期：2026-10-22。输入 `1f390744949d8207ea53bacdf5c15a7caf46ca92`，分支 `codex/m3-limited-parallel-20261004`。接续已真实登记的七项采集／校准关联资产，本轮补齐独立执行身份的离线准备与只读观察入口；没有实施新的身份／IdP／资金登记，也未启动模型、校准、Worker 或前端。

## 修改与用途

- `scripts/m3_executor_preparation.py`：严格引用原基础环境、当前应用预检计划和真实已观察资产；区分原 API 启动来源与当前客户端来源。生成私有无凭据计划，固定未来 client-credentials 配置、原组织四项执行权限和原资金只读路径；未创建的身份字段保持空，不造 Principal／sub／服务 ID 或 CalibrationPlan。
- `scripts/m3_executor_observation.py`：默认纯离线审阅，显式 `--inspect` 才作原资源／真实 SQL 预检及 API／IdP 读取。完成真实 OIDC／PKCE、实际身份和关联版本核对、资金读取、退出后 401，以及确切拟用 IdP clientId 的存在性查询；不包含登记写入模式。
- `tests/test_m3_executor_preparation.py`：32 项新软件检查覆盖来源、私有文件和字段／类型、禁止资格升级、契约／身份／表单／回调拒绝、原资金缺失／损坏／不可用不登记、原回执不当余额、未知客户端不接管、凭据不进结果、退出未撤销拒绝、响应大小和安全失败回执。HTTP／Docker／SQL 等端口明确是软件替身，不冒充真实核验。
- [运行手册](../runbooks/M3_EXECUTOR_PREPARATION.md)、项目状态、实施计划与索引：说明读操作、两个来源和后续登记边界，保留真实未就绪状态。

四项拟用执行权限为 `employee_release:read`、`execution:operate`、`model_policy:read`、`task:read`，仅原组织／service。增加 Release 读取意图来自实际 `CalibrationAuthority` 对请求者和执行者的关联读取检查；没有向原采集服务补执行权限，也没有改变已批准七项内容、Gateway、Temporal 或预算账本。

## 软件验证与修正

最终源码指纹 `fc17db7c2348e50295444644eb9154ca33929fd52d828c2c8dacc889518a2aac`。**32 项新软件加原应用准备 38 项，共 70 项通过，零 failed／skip／unexpected**；JSON、JUnit、原命令及前后源摘要保留。mypy **1311** 源文件、三文件 Ruff／格式通过。

首轮 69 项软件已通过；mypy 发现测试从非显式导出模块读取 `checksum`。改为从定义模块直接导入，未加类型忽略。另补齐注销实际返回值和后续 401 校验，新增“HTTP 200 但未撤销”拒绝案例，再完成最终 70 项。初稿的一项测试字面量行宽已修正，首轮软件／类型原件不覆盖为最终通过。

没有新增依赖、迁移或模型配置，没有修改 API、领域／持久化／Worker 或 TypeScript 契约。原 147 项数据库及旧 6113 项完整软件未重跑；它们保留各自原来源。本轮没有重新迁移、初始化非空库或重建资金。

## 具体计划与真实只读结果

当前预检应用计划：`.tools/m3-executor-preparation-20261022/application/plan.json`，SHA `b88f567e2b99af0b28926a9025edadf532961178607fdaf8c43cad7d7a6c3247`。独立执行准备计划：`.tools/m3-executor-preparation-20261022/resources/plan.json`，SHA `2681efda2e11b0c038ed02b57af12ee3d7d56778c7e45e65aa5cb4968eed29f9`。两者已离线生成并审阅，均未启动进程或写服务。

随后执行正式只读入口，进程退出 0，回执为 **`observed_prerequisites_incomplete`**：

| 实际核验 | 观察结果 |
| --- | --- |
| 原基础资源／SQL | 原四长期服务健康、三一次性任务退出 0；原资源 ID／卷／网络和初始化事实保持，迁移头／当前初始权限只读预检通过 |
| API 兼容性 | 实际 OpenAPI 的规范化摘要与当前锁定客户端契约一致 |
| 人类身份 | 原管理员真实 OIDC／PKCE 登录，实际 Principal／tenant 与原引用一致 |
| 原采集身份／Release | 原服务仍 active、版本相同；已登记的 M2 关联 Release 仍可读且 ID／版本／checksum／来源／状态相同 |
| 会话清理 | 原 API 注销成功且后续 me 为 401；IdP 管理查询会话已退出，密码／Token 等未归档 |
| 未来执行客户端 | IdP 对确切 `gridcrew-m3-calibration-executor` 查询为空；没有新建或接管客户端，没有读取 client secret |
| 原资金 | 管理员原 GET 返回 404；没有调用资金 POST，不将缺失解释成可新增额度 |
| 写入／运行 | 新身份／IAM／资金登记为零，模型调用和 Worker／前端启动为零；`model_run_ready=false`、唯一原预算来源未证明 |

原 API 实际前台会话 `28356` 沿原 `95ad452e…` 启动来源保留，本轮未重启；API／共享业务模块和契约未改。新增客户端／测试已改变全仓源码指纹，因此旧应用 plan 仅保留历史启动来源，不能作为新源码重启依据。当前新 plan 只用于预检和后续受控启动，没有将它虚称为已运行 API。实际 HTTP 契约相同提供本轮客户端读取的兼容依据，没有放松原 `load_application` 的启动校验。

## 遗留与下一步

继续实现受控独立执行身份的登记／原回执恢复，并核对唯一原预算来源，再形成具体校准运行包；当前入口尚无应用写入模式，不提出未实现入口的执行授权。独立执行、原采集和人类请求者仍必须是三个不同 Principal。已登记的 M2 关联 Release 不签发 M3 发布或评测资格。

本轮实际核验和原件见[机器证据](evidence/m3_s3_executor_and_funding_preparation_20261022.json)。严格资料／Word／原型／归档／链接、秘密扫描、S0 冻结、13 份历史原件及两份锁的核对以实际回执为准。真实模型／计量／账户账单、主备、720 case-run、业务浏览器及 S6—S7 仍未完成；S8 另行授权。模型、校准、应用 Worker、前端和资金登记继续关闭。
