# M3 S1 环境绑定与私有配置执行记录

日期：2026-10-13；承接 `3af4357`。环境管理的四个冻结接口及草稿选择已接入真实连接器版本；完整 S1/S2、候选、界面及 S3—S7 仍待后续实现与真实门禁。

## 本轮结果

M3-API-071—074 的创建、列表、详情和修订使用现有认证入口，动作仍为显式 Connector read/manage。创建独立授权目标组织/空间与责任人，再逐项读取真实 Connector 版本、摘要、Schema/实现和完整可用依赖闭包。目标仅按 logical key 从服务端受控目录选择，跨租户或更窄作用域不能扩大范围；请求不接受端点、白名单、凭据、Key 或“已通过”断言。

默认目标目录为空，相关创建/新使用明确 `503 GC-CONNECTOR-ENVIRONMENT-NOT-READY`。服务器可通过 `GRIDCREW_CONNECTOR_TARGET_MANIFEST_PATH` 引用实际 JSON 目录；加载器要求当前用户所有、0600、普通文件、非软链接、最多 65536 字节，拒绝重复 JSON key、凭据值和未准入端点。FIFO 采用非阻塞打开并在读取前拒绝。不会读取 `.env.m3` 或个人凭据；没有填猜测的默认目标。目录在运行组件构建时加载，变更经受控重新加载/重启后形成新的配置事实。

稳定对象及不可变 binding 继续复用 `0017` 具体表/复合外键。创建/修订同事务保存版本、当前指针、Audit/Outbox；If-Match 和 expected_current_version 双重 CAS，稳定幂等键重放原版本，GET 读取当前版本。重复/并发修订不会覆盖旧正文，历史引用保持原配置。保存再次锁定成员、范围、责任人及完整 Connector 依赖版本，核对状态和摘要。

新增 `0021_m3_environment_snapshot`，新 typed 私有快照必须与实际 Connector 版本、依赖、作用域、具体白名单/凭据列、协议 profile、超时及全部摘要一致；规范化 JSON SHA 在数据库核对。旧描述性配置保留原字节，不冒充 typed。带 typed 环境历史时禁止降级丢失保护；迁移升级核验已有 typed 行。

普通接口仅返回实际 metadata、原版本 reference、Connector descriptor、target key/checksum、协议名和“已配置凭据引用”。该布尔值只表明引用存在，不代表凭据可用或目标健康。保护端点、credential_ref、私有正文不进入接口、OpenAPI 或审计/事件，manage 主体也不会因普通读接口获得这些字段。审计重放只保存 id/version/checksum，在当前授权后重读版本。

列表先按真实范围/owner 授权，再读取关联版本；不可读 Connector 的环境整体裁剪，总数及 cursor 不泄漏对象。cursor 绑定租户/主体；跨主体复用拒绝。草稿可以选真实环境版本；新保存/候选引用检查要求当前目标目录仍承认冻结配置。撤回目标后历史详情仍可审计，新使用和保存拒绝，不把历史可读当作运行可用。

## 修改文件

- 新 environments 契约/用例/SQL：`connector_environments.py`（contracts/application/persistence）；Registry 公开闭包校验端口、草稿引用及事件投递接续。
- API：`connector_environment_routes.py`、`connector_target_configuration.py`；Settings 的可选私有路径、runtime/app 组合；两份既有 runtime 测试类型成员。
- 迁移：`0021_m3_environment_snapshot.py`，迁移测试 head 和知识降级测试承接新 head。
- 测试：环境请求/私有文件测试及 `tests/integration/test_m3_environment_api.py`。
- OpenAPI/TS 生成、本文、[机器证据](evidence/m3_s1_connector_environments_20261013.json)、索引与实施计划。

0001—0020、两份当前锁、S0原始20源记录/原锁及精确内部锁增量、M2 accepted 标签与 Workflow/Activity 注册保持。没有新增外部依赖、微服务或生命周期内核。

## 验证与失败

最终完整软件 **1098 passed、234 integration/e2e deselected、0 skip、1 原有 Starlette 弃用 warning，21.08 秒**。最终原生数据库/ASGI/M1/M2 回归 **88 passed、0 skip、0 warning，29.27 秒**，外层资源库存一致、退出码 **0**。

本轮新增九个原生场景：私有 JSON 目录实际加载/真实版本创建与字段/审计隔离、修订/CAS/原回执/旧版本、来源/owner/作用域拒绝、真正并发一胜一冲突、草稿选择/目标撤回、全部四方法 401/两写入口跨源拒绝、cursor/坏引用、具体列篡改、实际降级保护。结合此前集合验证空库/带 M2 数据升级、metadata check 和原约束。正向主体仍是 fixture subject、权限来自真实 SQL，不能当作新接口原生 OIDC/浏览器证据。

全仓 mypy 401 源文件、Ruff/格式、严格产品/原型/Word/归档基线、S0 原件与精确实施锁校验、密钥扫描、接口复现、工作区 TypeScript typecheck 和 TS 契约 2 测试通过。原 185 operation/component Schema 与 `3af4357` 字面一致，仅新增四方法；私有 target 契约未导出。

首轮 85 passed，但严格库存检查因默认 `bridge` ID 变化退出1，原件未回写。补充私有文件实际加载、具体列/坏引用/降级反例后，最终88项及库存一致。此前所有默认网络失败仍保留，原因未证实，不以本轮签 S7 的完整资源合取。每轮仅删除完整ID/标签确认的专属容器/网络，原其他资源保持。

中间行长度/类型问题和一次格式化后的补丁定位失败已修正。没有隐藏失败、削弱私有配置或数据库约束；新增实现与测试关联到最终逐源 SHA。

本轮环境目标使用受控合成配置，未据端口/凭据引用宣称实际健康、认证或 S4 journal 通过。没有模型、客户工具外发、评测、发布或生产部署，本轮模型费用 0；无 Git remote，远程 CI 未运行。

## 遗留与下一步

继续完成两个真实平台 Skill、Tool 处理器、候选完整闭包/隔离上下文及三岗位/八步界面。真实主备/预算/回执在 S3、受治理运行/来源字节与 journal 在 S4、完整三轮/正式发布在 S5；S6/S7 仍须全路径原生身份、历史/恢复、新克隆/空卷和最终资源合取。24项、CNY500/100/30/1和S8另行授权保持。
