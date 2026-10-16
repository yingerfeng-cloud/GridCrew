# M3 S4 资料原始响应与原子证据执行记录

日期：2026-10-16；输入提交 `f11460d`。承接[正式资料发送](GridCrew_M3_S4_资料工具正式发送与HTTP回执执行记录.md)，实现实际 HTTP 观测的成果上传、原子证据发布和当前授权复用。前端/预览后台、Docker/PostgreSQL 继续暂缓，真实模型调用/费用为 0。

## 修改文件与行为

- `contracts/document_transport.py`、`persistence/document_transport_models.py` 和迁移 `0043_m3_document_transport.py` 新增不可变 HTTP 证明：绑定实际 ToolCallResult、原登记/准入/发送、Task、Evidence、原始响应 ArtifactVersion/关联、规范化输出摘要、稳定请求键、真实服务回执 UUID、采集主体和观测时间。九个同租户外键、每尝试/结果唯一、插入图和禁止改删守卫共同约束；资料结果与证明要求延迟到事务提交时同时存在。已有历史拒绝降级，没有更新 Task 或活动状态。
- `persistence/document_tool_results.py` 新增受信内部 `capture/reuse`。仅接受原持有对象、原发送/原生准入和严格有界响应的实际观测；重新解析 JSON/DTO/Base64，核对原资料键/版本、稳定请求键、长度与实际内容 SHA。原始 HTTP 字节和规范化输出各经既有 M1 幂等上传，分别保存 Artifact；两者不会混成一段模型文本。
- `capability_publication.py` 在原结果事务中增加私有证明发布钩子：Result、Evidence、规范化输出关联、原始响应关联、HTTP 证明、Audit 和 Outbox 一起提交。失败可留下普通上传，但不留下部分执行成功图；仍持有的原观测可继续发布，无需重发 HTTP。幂等采集要求原事实完全一致，不能修复缺失证明或已撤销关联来掩盖破坏。
- 独立同租户采集服务仍须当前 Task execution:read、Artifact create/create_version/read/download/link、Evidence create/read 权限；最终同一新 IAM snapshot 覆盖两份 Artifact，写入证明后再查一次。原 actor 撤权/取消后可保留已完成读取事实，但不能借采集权限应用结果或推进 Task。
- `pending_tool_checks.py` 从文件发送器提取原登记/准入/原生快照和实际父 Skill 历史图核验；文件路径继续调用相同核验。`document_tool_dispatches.recorded` 只用于已发生观测的原持有者证明，不授予再次发送权，也不因原生步骤已经取消而丢掉完成事实。
- `capability_outputs.py` 只从真实 Result/发送/证明/活动原始关联回读资料输出，下载并校验两份实际字节、Schema、回执和原请求。使用当前原 actor 的 IAM、Release/DataScopePolicy 交集，核对活动 Connector、固定环境快照/目标及当前目标准入；异步下载后再检查环境、关联、成果和全部当前权限。缺少生产环境核验依赖时拒绝。已存在的旧消费者测试历史为明确替身，不是本轮生产者的正向证明。
- `application/task_document_tools.py` 与 `tool_gateway/task_document_gateway.py` 增加内部结果端口和 `execute_and_publish`：先查当前可用结果，再受控发送/采集，返回回执前以当前来源完整回读；跨真正的新原生尝试可复用同一原请求已完成的结果，不新增 Tool 尝试和 HTTP 请求。原发送治理与期限保持。
- 更新 ORM 注册、原生 catalog 检查准备及离线预览 head 到 0043；没有执行预览脚本，没有默认 Worker/Activity 注册、新依赖或公开路由。源码实现摘要随受管源码变更更新，既有 Release/决策/History 不回写。

具体文件/字节 SHA、日志 SHA 和验证统计见[机器记录](evidence/m3_s4_document_results_20261016.json)。

## 验证结果与边界

新增 30 项真实本机 HTTP 发布测试，与既有正式/诊断入口 52 项一起定向运行。覆盖直接和实际 Skill 内嵌调用、两份字节/独立成果、跨原生重试复用、六个发布写入失败点、六种伪造观测、取消后留存、缺失/篡改证明与回执、关联撤销/错误类型、原始字节破坏、环境/权限变化、重复采集不修复，以及证明写入后的最终采集权限复查。新增 10 项纯软件检查覆盖契约拒绝和 ORM/保存迁移一致性；1 项 PostgreSQL catalog 检查只准备。

正向测试流经测试自有端口的真实 loopback socket、处理线程和实际生产 HTTP Gateway/M1 服务/发布器/消费者，没有手工补 ToolCallResult、HTTP 证明、专用 Evidence 或关联。SQL、Temporal 原生来源、Registry/IAM/环境和对象存储仍是明确测试边界，**不证明真实 PostgreSQL/MinIO/Worker、完整 Task 或持久独立服务 Fixture 已完成**。迁移完整离线生成不等于原生数据库验证，三轮评测和阶段验收仍未运行。

首次全量回归为 2608 passed / 2 failed：旧消费者手工历史夹具未显式填写原始关联的 `relation_type`，被新增的实际关联校验正确拒绝。补齐夹具的 `supports` 后，64 项相关专项通过；另补实际生产链错误关联类型反例，未放宽生产规则。最终回归、构建与资料门禁统计见机器记录。

最终完整后端软件 **2610 passed / 331 deselected**，108.05 秒，0 skip，1 个既有 Starlette 弃用提示；定向真实 HTTP **82 passed**，20.19 秒。331 项未纳入该软件回归，其中上述 HTTP 用例另行运行；原生数据库/e2e 未运行。mypy **707 源文件**、Ruff、**709 文件**格式、OpenAPI/TypeScript 可复现、S0 **20 源冻结**与完整离线 SQL 生成通过。四包构建、**11 个生产模块 wheel 字节**相符，91 个第三方锁保持；资料/安全及最终差异检查见机器记录。

## 遗留与下一步

下一步完成资料引用 Skill 的实际子结果消费与独立成果发布，再接入默认 Worker/Activity 和原 Task 交付。真实计量/账户价格/费用资产、主备/预算结算、正向补参/审批/接管/Continue-As-New、三轮评测/发布/浏览器及原生数据库并发约束仍待完成。

没有读取、复制、输出、摘要或修改真实 `.env.m3`/Key，没有启动前端、预览后台、Docker、PostgreSQL 或远程 CI。M3 未完成，24 项最终标准、500/100/30/1 元预算与 S8 单独授权保持。
