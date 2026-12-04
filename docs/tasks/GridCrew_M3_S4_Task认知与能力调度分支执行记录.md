# M3 S4 Task 认知与能力调度分支执行记录

日期：2026-10-15；输入提交 `d4b4cac`。本轮把已准备的认知 Activity 接入原 `DigitalEmployeeTaskWorkflow` 的 M3 分支，并验证决策引用、依赖调度、取消与严格 Replay。仍是同一个 Temporal Task 内核；前端、预览后台和 Docker 继续暂缓。

## 已实现行为

新增内部、不可变的 Task Agent 引用契约：准备事实固定模型语义输入、Skill/Tool 版本及最多 8 步、4 次 Tool 操作、300 秒自动执行预算。决策请求绑定原 Task、上下文 SHA、Release SHA、输入摘要/修订和执行代际。计划校验依赖齐全、无环与步骤唯一；执行回执固定能力版本、步骤、输出引用、Evidence 和实际 Tool 次数；交付必须收齐整个原计划的回执。

原 Task 准备 Activity 的结果新增可选 `agent` 事实，未设置时不序列化此字段，不改变既有 M2 返回数据。Workflow 仅在收到这一准备事实后记录 `m3-task-agent-branch-v1` patch，并核对实际 Task、租户、Release、输入及代际。旧 M2 审批/文件核验分支继续保留，没有增加并行 Task Workflow 或数据库执行引擎。

M3 分支在现有模型认知队列执行有界 Activity，提供当前运行的模型准入 Query，绑定实际 Workflow build ID、Activity ID 和取消标记。只有 `checked_candidate` 决策可继续；失败、未知发送和无有效决策都不能进入能力执行。Workflow 只传原件/决策引用，不传模型参数、自由解释或完整响应。

计划由控制 Activity 回读，先检查全部能力固定版本、总步骤及 Tool 次数，随后按确定性的依赖顺序调度 Skill/Tool 步骤。每步接收其确切前置回执；回执能力、步骤和操作数有任一不一致即禁止交付。自动截止时间限制认知、读取、能力和交付 Activity；最终交付还核对原输入来源 SHA 和 Task。取消进入原 Task 的补偿/受控恢复机制，使用 M3 独立的补偿 Activity 名称，避免误用 M2 文件检查回执。

本轮**没有完成生产控制 Activity 的六个实现和注册**，也没有 Task 输入生产者、SQL SkillRun/ToolCall 写入或实际 Task 创建入口。现有 CLI/SQL M2 准备服务不会产生 `agent`，所以普通任务目前不会进入这条分支。需要补参、审批、接管或拒绝的计划目前明确终止执行；尚未实现这些 M3 人工等待、后续输入认知循环及 Continue-As-New 的正向路径，不能将其称为 M3-15 通过。

## 验证与边界

新增 **30 项软件测试**：21 项契约校验、9 项原生 SDK Task 组合。最终后端软件 **2023 passed / 269 deselected**，42.79 秒，0 skip；一个 Starlette 弃用提示保留。269 项完整环境/集成用例未在本轮运行。

9 项原生 SDK 探针运行真实 Task Workflow、认知 Activity/StateGraph、Journal/响应观察/决策生产组合，以及实际文件核验 Skill 和 Tool Gateway 代码：

- 正向单步与反序两步依赖计划，实际根据前步的类型化输出生成后步输入，再走交付/记录分支。
- Task 准备范围错误、不允许能力、超出 Tool 预算、需要审批、回执不符及模型结果未知均禁止继续交付；未知模型结果只发生一次 HTTP 替身 POST。
- 能力执行中原生取消进入 M3 补偿，未调用文件 Tool 或交付。
- 所有探针严格 Replay，不新增模型 HTTP、Tool 调用、决策证据或控制事件；History 不保存 rationale 和 arguments_json。

原生模型执行证明使用实际 SDK Query/Describe 和当前 build；Task 业务库、IAM/资格、资金、Artifact 存储和提供方 HTTP 仍为明确替身。执行回执/交付/记录也是测试控制端口，不是 PostgreSQL SkillRun、真实权限、真实提供方或完整环境验收。Java SDK 简化服务只用于这些软件探针，不替代上一轮完整 Server 1.31.2 Worker 替换实证。

M2 History 归档专项 **21 passed**，4.28 秒；覆盖当前与 legacy 归档的严格 Replay，不是 21 份 History。独立运行出现 3 个 pydantic_core 导入时序警告，未关闭沙箱或抑制警告；全量软件运行只出现上述 Starlette 提示。架构/烟雾子集 7 项通过，S0 冻结校验 20 源通过。

mypy **596 源文件**、Ruff、**598 文件**格式检查、严格基线及 OpenAPI/TypeScript 可复现检查通过。contracts、temporal_workflows、API 三包离线构建成功，5 个变更生产模块与 wheel 字节一致。`uv.lock`、根依赖声明和迁移不变，head 仍为 0034；未新增外部依赖。

工作流部署源指纹纳入新 `task_agent.py`。本轮改变实际 Workflow 实现 SHA，后续 M3 Registry/candidate 必须创建匹配的新固定版本；不得覆盖既有版本或改绑历史 Task。公开 HTTP/TypeScript 契约保持不变。

最终日志/构建位于 Git 忽略的 `.tools/m3-task-agent-20261015/`。未读取、复制、摘要、输出或修改 `.env.m3` 或真实 Key；真实提供方调用及费用均为 0。修改文件及校验摘要见[机器记录](evidence/m3_s4_task_agent_20261015.json)。

## 遗留与下一步

继续接实际 Task 的受控输入/准备生产者和后台服务工厂，回读原决策证据并重新校验权限，再持久化 SkillRun/ToolCall/输出回执、注册控制 Activity 与交付/补偿。其后完成补参、审批、接管和跨重启续办，不能靠测试控制端口启用正式任务。

真实账户/价格证明、精确计数资产、主备/修复/费用、真实 PostgreSQL/对象服务、完整评测/发布/灰度/回滚及 S7/S8 仍待完成。24 项最终标准、500/100/30/1 元预算和 S8 另行授权保持，M3 目标继续执行。
