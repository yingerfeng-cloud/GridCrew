# GridCrew M3 S4 原生开单生产者执行记录

日期：2026-10-17。输入 `e53151877c580a3c08e59eef28d83973529e66dd`；分支 `codex/m3-limited-parallel-20261004`。上一轮已提交受控参数修订，属于进展；本轮实现补参请求的生产端及独立原生准入。M3 目标保持活动。

## 修改及边界

增加引用型开单帧、原生准入端口/Query/Verifier、隔离计划回读和事务生产者、Worker 边界及受控工厂/队列注册。开单核对原 manifest、源决定、Task/人类/执行身份、当前权限、完整轮次基线及实际物理 Run，使用原 InputRequest 身份，原子写入审计和 Outbox；重复/响应丢失不替换或重开已有事实。

具体契约、权限及证据界限见[架构增量](../architecture/M3_原生开单生产者增量_20261017.md)。正式 Task **没有调度开单和等待**，新 Query 默认拒绝；不会把阶段建设变成孤立的正式输入请求。旧 M2/M3 Workflow 命令保持，S4/M3-15 仍未通过。

## 实际验证

开单/契约/native 端口/Worker 及旧计划读取共 **194 项定向通过 / 2.47s**；另新增早到人工修订场景后，开单生产端 **19 项通过 / 0.80s**。两个本地真实 Temporal SDK Query/Describe/待尝试与 Replay 软件探针 **2 项通过 / 2.02s**，精确帧获准、改帧拒绝，Replay 不重复探针活动。探针不是正式 Task 内核的人工等待测试；SQL/IAM/blob/原决定存储端口均按测试说明为替身。

完整软件回归 **3,349 passed / 369 deselected / 0 skipped / 283.80s**，比输入提交增加 58 例；包含既有原 Task SDK 场景与固定 History Replay。369 项 integration/e2e 未运行，不计入通过。已有 Starlette/AnyIO 弃用警告 1 条。

Mypy **789** 个源文件、Ruff、格式 **1,000** 个文件通过；OpenAPI/TypeScript 可复现且无需更新，离线依赖锁检查通过。五个 Python wheel 构建成功，十个修改生产模块与 wheel 内字节一致。S0 冻结 20 份源、严格文档/Word/原型/归档基线和提交前密钥扫描通过。逐文件 SHA、原始日志、失败修复及证据边界见[机器记录](evidence/m3_s4_input_opening_20261017.json)。

首次准入定向 **131 passed / 1 failed**：新探针沿用了结构夹具 2026-10-13 的过去 deadline。改用本轮实际未来 deadline，并在实现中核对原认知 deadline 与准入 deadline 一致且未过期，不放宽生产检查；之后通过。首次 SDK 两例都在 Workflow 校验失败：沙箱重导入含 SQL/IAM 的测试夹具，引发 `TypeError: __annotations__ must be set to a dict object`；将该非 Workflow 夹具导入显式 pass-through，仍使用默认 Workflow 沙箱和严格 Replay。初次类型标注、导入及异步路径检查错误已修复，原日志保留。

## 遗留和下一步

代码核对确认，旧认知准备和外发权限绑定原 deadline/input_digest，不能在补参后忽略新值、复用旧决定或静默扩大外发。下一步接入真实输入修订的认知准备/出口证明，再将本生产者接入同一 Task 的开单/等待、超时/取消收尾、新决策和跨代际续办。审批、接管、真实主备/费用、真实数据库/部署、三轮评测、发布与完整浏览器继续待验证。

没有读取凭据或发送真实供应商请求，没有改锁/迁移/冻结源/M2 验收历史或独立工作树。Docker/PostgreSQL 复验、前端及预览后台仍暂缓；S8 另行授权。
