# M3 S4 持久计划回读与原生调度核验执行记录

日期：2026-10-15；输入提交 `36a8efd`。承接[Task 分支记录](GridCrew_M3_S4_Task认知与能力调度分支执行记录.md)，本轮实现正式代码中的计划回读服务与控制 Activity，并以实际 Task 原生探针代替上一轮的内存计划读取。前端、预览后台及 Docker 继续暂缓。

## 修改行为

`SqlTaskAgentPlanReader` 从同租户持久 ModelCall 回读原请求，核对实际调用、原回执、收到响应的状态、完整语义输入及当前 Task 执行链。它随后重新读取实际原输入/响应/决策字节，通过原有权限、固定 Release/Registry/策略、参数、来源及类型校验重建计划。Tool 操作数来自服务端受控处理器契约，不使用模型声称的次数；返回 Workflow 的仍然只有固定能力、依赖和决策引用。

原决策存储新增严格的 `expected` 回读：必须与原决策 Evidence 引用完全一致、原 Evidence 仍存在且正文/元数据一致，才能返回。当前代码、处理器数量声明、权限、策略、输入或原件变化都不能悄悄产生一个替代决策供旧计划继续运行；这一入口不会创建新的决策 Evidence、覆盖原件或重发模型。除原响应读取权外，还独立核验原执行主体对决策 Evidence 的当前读取权。原认知阶段的决策生产入口保持原行为。

Task Workflow 在实际加载计划时公开引用摘要式 Query：确切请求 SHA、Activity ID、运行代际、实际 build ID、自动执行截止时间和取消标记。`TemporalTaskAgentPlanVerifier` 独立验证真实 SDK Activity/队列/超时/尝试及固定运行的 Query/Describe，只接受当前 Task 中唯一、已开始且未暂停/取消的同一待执行尝试；不跟随 latest run，不缓存成功，不接受单独的 SQL 状态或通过标记。

计划读取重新验证原模型决策时使用绑定该实际计划 Activity 的只读核验器。每次创建隔离的 checker/存储组合，不修改共享认知服务的原生核验器；这只允许原件回读与重新校验，没有发送端口或新模型调用授权。读取结束后再核对当前 SQL 运行与原生步骤，取消或换代时拒绝返回计划。

`TaskAgentPlanActivities` 是现有 Task 控制队列的正式处理器，包含心跳、有界失败和不可重试的撤权/旧事实拒绝，异常细节不直接进入 Activity 返回文本。新原生核验源码及原模型 Query 常量源码纳入工作流部署指纹；后续 M3 绑定/candidate 要创建匹配新 SHA 的版本，不覆盖历史版本。

此处理器与 SQL 服务已经有实际源码并在探针组合中执行，**生产 CLI 工厂仍未装配或注册它**；其余能力执行、交付、记录、补偿服务仍待持久化。没有启用正式 Task 的 M3 创建入口，也没有声称生产控制端口或 S4 整阶段已闭环。

## 验证

新增 **54 项软件测试**：18 项持久计划回读、33 项原生核验边界、3 项实际 Task 的计划阶段撤权/换代/关闭反例。最终后端软件 **2077 passed / 269 deselected**，44.27 秒，0 skip；一个 Starlette 弃用提示保留。269 项完整环境/集成测试未在本轮运行。

最终软件集中的 12 个实际 SDK Task 探针覆盖原认知/依赖执行、预算/能力/回执拒绝与取消，计划阶段改为执行实际 `TaskAgentPlanActivities`、`SqlTaskAgentPlanReader` 和原决策存储回读，使用实际原生 Query/Describe。正常回读/重复回读不增加 HTTP、模型尝试、原件、决策 Evidence 或测试审计事实；严格 Replay 不新增这些调用。三项新增反例在计划阶段阻断，不进入 Tool 或交付。

真实的是 Task/Activity 的 SDK 执行、原生证明、图、响应/决策组合和已有文件 Skill/Tool 代码；SQL、IAM/资格、资金、对象存储和提供方 HTTP 仍是明确替身。Step/Delivery/Record/Compensation 仍是测试控制端口，不能作为真实 SkillRun/ToolCall、PostgreSQL、提供方、费用或完整环境验收。未重跑上一轮完整 Temporal Server Worker 替换专项，也没有用简化测试服务代替那项证明。

原回执/决策、计划读取和原生核验专项 **84 项通过**，1.66 秒；M2 当前/legacy History 归档 **21 项通过**，4.36 秒，保留三个 pydantic_core 导入时序警告，未关闭沙箱或抑制警告。mypy **602 源文件**、Ruff 与 **604 文件**格式检查通过。严格基线、S0 20 源冻结、OpenAPI/TypeScript 可复现及安全/差异检查通过。

contracts、application、persistence、temporal_workflows、API、Tool Worker 六包离线构建成功，10 个变更生产模块与 wheel 字节一致。没有改变外部依赖、`uv.lock`、公开接口或迁移，head 仍为 0034。未读取、摘要、复制、输出或修改 `.env.m3` 或真实 Key；真实模型调用及费用均为 0。

验证中先出现测试预期未列入缺失原决策的 `ResourceNotFound`，随后策略篡改夹具被自身 checksum 构造器提前拒绝；分别修正预期异常集合及使用可构造的新策略快照，未放宽生产拒绝条件。一次归档命令使用了不存在的架构测试路径，结果为未运行测试，已更正路径并完成上述专项/全量检查。上述失败已如实保留于本轮工具输出，不能计为通过。

最终日志/构建位于 Git 忽略的 `.tools/m3-task-agent-20261015/` 中 `plan-*`/`build-*-plan.log`。修改文件及 SHA 见[机器记录](evidence/m3_s4_task_plan_read_20261015.json)。

## 遗留与下一步

继续 Task 输入/上下文生产者、正式服务工厂和 SkillRun/ToolCall/输出回执持久化；能力执行前要有独立的当前步骤核验和实际 Gateway 权限、幂等、回执链，不能把本轮的计划读取资格复用为执行授权。其后补齐交付/补偿、补参/审批/接管与原生续办。

真实目标/账号/价格证明、精确计数资产、主备/修复/费用、真实数据库/对象服务、三轮评测及发布/灰度/回滚、S7/S8 继续待完成。24 项最终标准、500/100/30/1 元预算、Docker/前端暂缓和 S8 另行授权保持，M3 目标继续执行。
