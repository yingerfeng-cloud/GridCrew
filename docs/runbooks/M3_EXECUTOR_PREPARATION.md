# M3 独立执行身份与原资金准备

2026-10-22：离线准备、默认离线审阅及显式只读核验已实现；32 项新检查加原应用准备 38 项共 70 项软件通过，实际原 API／IdP／资金读取完成。拟建执行客户端不存在，原资金 GET 为 404，运行资格仍不完整。没有登记执行身份、IdP 客户端或资金，模型／校准／Worker／前端继续关闭。来源见[执行记录](../tasks/GridCrew_M3_S3_独立执行身份与原资金只读准备执行记录.md)。

## 准备和审阅

先用[原应用准备入口](M3_APPLICATION_PREPARATION.md)生成当前源码对应的新应用计划，再明确引用此前核对的实际前置资产文件：

```sh
.venv/bin/python -m scripts.m3_executor_preparation \
  --application-plan '<当前源码的应用 plan.json>' \
  --prerequisite-references '<实际 calibration-prerequisites.json>' \
  --output '<新的私有准备目录>'

.venv/bin/python -m scripts.m3_executor_observation --plan '<准备 plan.json>'
```

两步均离线，不接触 Docker、数据库或 HTTP，不读取用户 `.env`／`.env.m3`，不复制原开发配置或任何密钥。目录为 0700、引用／计划为本人所有的 0600 普通文件；原私有 JSON、链接、重复字段及来源校验继续沿用。未知字段、布尔／整数混淆、原基础来源不符、角色／Release 资格擅自升级或凭据文件已存在均拒绝。

计划区分当前准备源码和原 API 启动来源：前置资产中的旧应用计划只作历史来源，原字节／SHA 必须相同；当前新应用计划必须通过当前源码校验。新计划不会自动启动或替换原 API。实际读取前还要核对服务返回的 OpenAPI 与当前锁定客户端契约一致，不将历史 plan 当作新源码启动许可。

## 固定的后续执行身份意图

拟用 IdP clientId 为 `gridcrew-m3-calibration-executor`，私有 client-credentials 模式、关闭浏览器／密码直授流程和完整角色范围，仅声明 `gridcrew-api` audience。IdP client、外部 `sub`、ServiceIdentity 和 Principal 均未创建，计划中的实际身份字段保持空；后续登记只能使用 IdP／API 真实返回值。

将来的执行权限固定为原组织内四项：`employee_release:read`、`execution:operate`、`model_policy:read`、`task:read`，条件为当前 tenant 的 service。它对应原校准 Authority 的执行及关联 Release 读取要求；原人类请求者、原采集服务和未来执行服务必须是三个不同 Principal。准备意图不授予任何权限，也不提供模型外发、发布或 IAM 管理资格。

本只读入口不包含写入／应用模式。后续[独立登记与恢复入口](M3_EXECUTOR_PROVISIONING.md)已单独实现，必须使用不同的私有登记目录并核对其具体授权；不得借准备文件、旧七项登记许可或原负向服务客户端直接启用执行身份。

## 显式只读核验

```sh
.venv/bin/python -m scripts.m3_executor_observation \
  --plan '<准备 plan.json>' --inspect
```

先重新核对原七项基础资源、真实只读迁移头和原初始权限，再访问固定本机 API／IdP。真实人类 OIDC／PKCE 登录后读取当前 tenant／身份、采集服务、关联 Release 和原资金；退出后实际要求 `/api/v1/me` 为 401。原开发 IdP 管理身份仅查询上述确切 clientId 是否存在，随后退出管理会话；不读取客户端 secret、不创建／修改客户端，也不采用不明既有客户端。

所有请求固定原来源，拒绝异来源表单／回调和不符的 state／PKCE／契约。关闭代理环境继承和自动重定向，响应大小有上限；浏览器最后的 Web 跳转不跟随。密码、Cookie、Code、CSRF 和 Token 只在内存中，回执不保存或渲染它们。该协议核验不代替业务浏览器或完整 Worker 验收。

资金只调用原 `GET /api/v1/model-budget-pools/m3-acceptance-v1/enrollment`：403／404／422／503 原样标成不可用，不走 POST；200 也只核对原回执，不证明唯一原预算数据库、余额或模型发送资格。准备回执始终保留 `model_run_ready=false`，真实观察完成以 `observed_prerequisites_incomplete` 表达，不把进程退出 0 当成可运行。

每次观察保存独立 `observation-*` 私有回执。失败只记错误类型，不渲染带凭据／URL 的异常详情，不自动重试或新建资源。原 500／100／30／1 元、校准 2 Task／8 请求／2 元、完整计量／账单与 S8 边界均保持。
