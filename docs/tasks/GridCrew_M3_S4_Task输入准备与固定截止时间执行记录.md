# M3 S4 Task 输入准备与固定截止时间执行记录

日期：2026-10-15；输入提交 `7ff96cf`。承接[持久计划回读](GridCrew_M3_S4_持久计划回读与原生调度核验执行记录.md)，本轮实现从保存的 Task/Release/Artifact 生产原始认知输入的准备服务，复用现有准备 Activity，并修正自动时间预算在准备重试后可能延长的问题。前端、预览后台及 Docker 继续暂缓。

## 修改行为

新增内部 `TaskAgentInputManifest`（schema 2）：明确 formal/evaluation/sandbox 用途、员工、实际执行主体和隔离上下文，固定一个目标输入 Artifact 及最多 31 个来源版本，禁止重复原件、混淆正式/隔离用途和附带客户端批准字段。它是输入事实，不是发布、审批、资金或发送权限。原 M2 manifest 不转换、不回填。

`SqlTaskAgentPreparer` 读取同一 Task、实际当前执行链/未关闭 Run、原 assembly Release 和员工。它核对租户/组织/空间、输入摘要、实际 Workflow 类型/build 与固定版本，重新授权原请求人，并通过现有用途资格解析器检查执行主体、正式发布/激活或确切评测上下文。模型和自治上限从当前可读、仍启用的固定策略版本读取；已有补参修订明确拒绝复用初始准备，等待后续受控续办实现。

准备要求真实保存的预算池/原轮次绑定，但不创建轮次、账户、预留或发送许可。逐个读取 Artifact 元数据和真实字节，重新检查范围、SHA、大小、合成语料及目标文本；TaskInputArtifact 必须完整匹配一个 primary 目标输入及其 source 原件。模型消息仍由既有 Gateway 组合、出口证明、精确计数、目标/报价和原子预留再次核验，本轮准备事实不能替代这些门禁。

准备结果固定上下文、原件、决策 Schema、能力版本、8/4/300 上限和首次截止时间，作为原 ActivityOperation 的不可变事实保存。相同 Task/输入/逻辑步骤重试只能回读原事实，不能换 Run/namespace、覆盖原件或重新开始 300 秒。Task 的显式审批要求及 high/critical 风险被带入 bootstrap，模型不能通过返回“无需审批”消除它们；当前内核仍在人工介入路径明确阻断，正向审批/补参未完成。

现有 `SqlTaskActivityStore.prepare_task` 支持注入这一准备服务，按数据库中的真实 Release 来源选择 M3，失败不回退到 M2。默认生产工厂尚未注入，仍拒绝 assembly；已有 M2 准备路径保持。实际控制 Activity 对撤权/无效事实作不可重试、有界错误处理，准备异常不直接输出底层参数。

Workflow 的全部自动步骤改为沿用输入的原截止时间，能力和交付 Activity 不再以准备返回时刻重新计算 300 秒；原生 History 检查验证原 60 秒输入上限也实际限制后续能力和交付的 schedule-to-close。TaskView 的来源角色只增量增加 `source`，OpenAPI/TypeScript 重新生成，没有新建任务 HTTP 入口或把类型字段视为授权。

## 迁移与持久边界

新增线性 **0035_m3_task_agent_preparation**：M3 Task 原输入不可 UPDATE/DELETE，禁止把旧 Task 原地转换为新 manifest；修改输入应追加 InputRevision。原准备记录不可覆盖/删除，并核对 Task/Release/当前链和 Run/build/namespace、输入 Artifact、原预算轮次、审批要求及截止时间关系。状态/等待仍由 Temporal 决定，这些行不是 SQL 工作流引擎。已有 M3 Task 或准备历史时阻止破坏性降级。

Alembic 显示唯一 head 0035；全链空库及 0034→0035 的升级 SQL 已离线生成，已发布迁移未修改。新增 PostgreSQL 触发器目录检查只作待运行用例，**没有连接 PostgreSQL、执行迁移或验证约束/并发**；270 项完整环境/集成用例排除。预览准备脚本只同步预期 head，5 项离线测试通过；未启动预览、容器或界面。

## 软件验证

新增 **46 项软件测试**：43 项准备/契约/反例及 3 项原生 Task 扩展。最终后端软件 **2123 passed / 270 deselected**，44.49 秒，0 skip；一个 Starlette 弃用提示保留。

原生专项合计 15 项，已包含在最终全量软件集：其中新增两项实际 Task → 注册的准备控制 Activity → 实际 SQL 准备代码 → 当前模型 Query/Describe 准入组合；模型端口明确返回 unresolved，因此证明输入绑定和阻断，不证明 Task 成功。撤权时模型步骤 0 次；正常准备保留一份原事实，严格 Replay 不增加准备或模型端口调用。另一新增反例证明 Task 自身要求审批时，即使计划读回无需审批，也不能进入 Tool 或交付。

真实的是 SDK Workflow/Activity、现有控制 Activity 和准备代码、原生模型准入及回放；SQL、IAM、资格解析/发布事实、对象读取和模型端口仍为明确替身。已有调度探针继续覆盖实际图、Journal 和文件 Skill/Tool 代码；这不是生产 Task 创建、真实数据库、提供方、费用或整个 S4 的验收。

M2 当前/legacy 归档专项 **21 passed**，4.70 秒，保留三个 pydantic_core 导入时序警告；未关闭沙箱或抑制警告。mypy **608 源文件**、Ruff、**610 文件**格式、严格基线、S0 20 源冻结、OpenAPI/TypeScript 可复现、contracts/web 类型检查及安全/差异检查通过。类型检查不启动前端。

contracts、persistence、temporal_workflows、Tool Worker 四包离线构建成功，7 个变更生产模块与 wheel 字节一致。依赖声明、`uv.lock` 和前端锁不变，无新外部依赖。未读取、复制、摘要、输出或修改 `.env.m3` 或真实 Key；真实提供方调用和费用均为 0。

初次局部 mypy 命令因未包含工作区源码集合产生 import-untyped 提示，并发现可空策略引用及测试注解问题，已修正并通过正式全范围命令。原生测试首次启动的自动审批超时、未创建进程；按工具允许重试一次后获准并完成，无 Docker 重试或范围变更。以上初始结果不计为通过。

日志、离线 SQL 和 wheel 在 Git 忽略的 `.tools/m3-task-agent-20261015/` 中 `input-*`/`build-*-input.log`；修改文件及 SHA 见[机器记录](evidence/m3_s4_task_preparation_20261015.json)。

## 遗留与下一步

本轮实现的是从真实保存事实生产输入的代码，**没有创建 Task、评测轮次或预算绑定，也没有装配默认 CLI 工厂**。下一步补齐有出处的轮次/Task 创建写入和实际工厂，再实现 SkillRun/ToolCall/输出回执、交付/补偿；不能手工插入假 Task 或预算行使界面显示可运行。

补参/审批/接管、Continue-As-New、真实目标/账号/价格/计数资产、主备/修复/费用、真实数据库/对象服务、三轮评测与发布/灰度/回滚、浏览器及 S7/S8 仍待完成。24 项最终标准、500/100/30/1 元预算、Docker/前端暂缓和 S8 另行授权保持，M3 目标继续执行。
