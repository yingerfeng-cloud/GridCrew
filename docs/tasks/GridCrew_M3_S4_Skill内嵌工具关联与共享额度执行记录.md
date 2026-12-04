# M3 S4 Skill 内嵌工具关联与共享额度执行记录

日期：2026-10-16；输入提交 `d7f2731`。承接[原生尝试准入](GridCrew_M3_S4_原生尝试准入与次数约束执行记录.md)，补齐原 Skill 内部 Tool 的登记、父尝试关联及共享计数。前端、预览后台和 Docker/数据库复验继续暂缓；真实模型请求及费用为 0。

## 修改文件与行为

- `contracts/task_agent.py`、`application/capability_identity.py`：新增内部嵌套请求，只有原 Skill 步骤和具体 Tool 版本；不接收客户端 slot、尝试号、许可标志或任意目标。子 operation 派生自原 Skill operation 与 Tool 对象，换版本不能换键逃避摘要冲突。原生证明仍核验原计划 Skill，没有伪造顶层 Agent Tool 步骤。
- 新增 `application/nested_tools.py`：从实际固定 Release 的直接依赖解析工具。父 Skill 必须是已校验的只读步骤；依赖数量与实际 handler 声明的 tool_operations 一致，各绑定唯一；Tool 版本、实现、输入/输出 Schema 与实际部署目录一致且只读。不能让模型追加工具或选择任意外部目标。
- 新增 `persistence/nested_tool_calls.py`：当前 Task execution:operate 检查先于来源对象读取，重查原决策、原件、Release、SkillRun/operation、实际 Run/Activity/native attempt 及已准入 SkillAttempt。相同 actor/scope/原文和当前原生尝试必须匹配；登记事务内二次核验，末次重新鉴权。写入子 ToolCall/稳定 operation/Audit/Outbox，保留真实父 SkillRun ID、受信绑定和原步骤摘要，重放不重复写入。
- `persistence/capability_attempts.py`：内嵌入口复用原准入服务、ToolCallAttempt 表、同一 tenant/Task 锁与每任务四次限额；计划级和内嵌工具不能分池计数。每次原生重试关联其实际已准入 SkillAttempt，原子追加事实并更新原 operation counter。已有准入重读只返回事实，不发放重发许可。父记录丢失、变更、未知状态、撤权、额度不足或探针变化均拒绝。
- 两个既有 ORM 增加 nullable 父引用及约束，原计划级记录保持 NULL；`0039_m3_nested_tools.py` 只扩展原 ToolCall/ToolCallAttempt，没有新增表或执行内核。注册图保留原顶层来源校验，增加实际 Skill/Release 依赖图；尝试图增加父原生尝试及摘要核对，原三次、Task 四次、追加不可改和 counter 同事务约束继续使用。没有回填/改写旧事实；已有能力历史时拒绝降级。
- 共享软件替身、软件测试、原生 Task 测试、原生 catalog 核验准备以及离线预览准备 head 同步为 0039。只在临时目录运行离线预览准备测试，没有在本工作区启动预览。完整修改文件和 SHA 见[机器记录](evidence/m3_s4_nested_tools_20261016.json)。

**本轮完成登记与准入关联，仍未形成正式发送/输出闭环。** Tool Gateway 的实际参数/前序输出字节、Registry required_actions、环境/目标、逐次调用权限与结果观察仍待接入；这些登记不能当作执行授权。真实回执的复用、发送 fencing、unknown 对账、迟到回执、输出 Artifact/Evidence 和交付仍须实现。没有新的 Workflow、数据库扫描调度或 Task 状态推进，Temporal 继续唯一拥有生命周期。

## 验证结果

新增 29 项软件测试：26 项覆盖真实来源/IAM/登记/准入代码的父子关系、原生重试累计、缺父记录/尝试、未知状态、原文/版本/范围/原生身份冲突、撤权、事务回滚、跨登记共享四次和满额重读、部署目录/Schema 拒绝及稳定键；3 项离线增量迁移/ORM 一致性与原守卫保留。SQL/IAM 数据、对象存储和原生身份在这些专项中为明确替身，不是数据库并发证明。

两项既有 Temporal 原生 Task 用例扩展为实际 Skill/内嵌 Tool 登记及准入，并通过真实 Query/Describe verifier 取 SDK 尝试身份。一次正常执行，另一次在首个父子准入后、handler 前故意失败；原生 attempt 2 分别追加事实，子尝试关联对应父尝试，软件 handler 只执行一次。严格 Replay 不增加 HTTP/handler 调用、登记、准入或审计记录。SQL/存储/模型响应和交付结果仍是软件宿主替身，不证明正式 Gateway 发送或真实成果。

全量后端软件 **2399 passed / 275 deselected**，77.71 秒，0 skip，1 个既有 Starlette 弃用提示；既有 M2/M3 历史 Replay 包含在回归中。275 项 integration/e2e 未运行，原生 catalog 准备已更新为 ToolCall 八个 / ToolCallAttempt 四个范围外键，尚无真实数据库并发/约束结论。专项和机器记录见下方索引。

mypy **660 源文件**、Ruff、**662 文件**格式、OpenAPI/TypeScript 可复现、差异检查及 S0 原 **20 源冻结**通过。四个内部包离线构建，8 个生产模块与 wheel 字节一致；`uv.lock` 和第三方依赖不变。完整 `upgrade head --sql` 离线生成成功，head 为 0039；没有启动/连接 PostgreSQL，不能把 SQL 生成记作 PostgreSQL 已解析/执行。

本轮专项、完整软件/初轮失败及离线 SQL 日志保留在忽略目录 `.tools/m3-nested-tools-20261016/`，各项退出码/计数与日志 SHA 见机器记录。最终资料/安全检查另记录于机器文件，不以软件替身替代阶段验收。

初轮测试有 2 个失败：错误 Schema 在构造 AgentCapabilityContract 时已经被既有校验拒绝，新增测试却预期到登记阶段才拒绝；修正为断言真实更早拒绝位置，生产规则未放宽。初轮日志保留为 `.tools/m3-nested-tools-20261016/backend-software-initial.log`。测试动态字段替换的类型问题、SQL/源码排版和导入问题已修正。首次离线构建使用默认用户缓存受沙箱限制，改用工作区既有缓存后四包构建成功；无联网下载或依赖变更。

## 遗留与下一步

继续实现实际参数/依赖输出核验、逐次执行权限、受控 Gateway 发送与服务端回执，随后接入输出 Artifact/Evidence 和原 Task 交付。默认 Worker 执行/交付工厂、完整聊天计量/实际账户费用资产、真实主备及结算、正向补参/审批/接管/Continue-As-New、三轮评测/发布/浏览器仍待完成。

没有读取、复制、输出、摘要或修改真实 `.env.m3`/Key；没有启动前端、预览后台、Docker 或 PostgreSQL。真实模型请求/费用和远程 CI 均未发生。M3 未完成，24 项验收、500/100/30/1 元预算及 S8 另行授权边界不变。
