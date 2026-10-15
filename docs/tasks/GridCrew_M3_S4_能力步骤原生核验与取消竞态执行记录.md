# M3 S4 能力步骤原生核验与取消竞态执行记录

日期：2026-10-16；输入提交 `0f484d2`。承接[Agent 持久认知工厂](GridCrew_M3_S4_Agent持久认知工厂执行记录.md)，本轮补齐能力执行前的原生步骤证明与原决策来源回读，并修正重试额度和实际取消竞态。前端/预览后台、Docker 及其他 PostgreSQL 继续暂缓；真实模型请求和费用为 0。

## 修改文件与行为

- `contracts/task_agent.py`、`application/model_execution.py`：新增只含引用摘要的步骤准入查询契约、完整步骤请求摘要及原生验证端口。摘要覆盖原决策、能力版本、参数所属步骤和前序回执的完整引用；不增加 HTTP 接口或模型正文进入 History 的路径。
- `temporal_workflows/task_agent.py`、`task.py`、`task_agent_execution.py`：原 Task 内核在每次能力 Activity 期间维护精确请求摘要、Activity ID、执行代际与固定截止时间，结束即清理；查询仅在对应阶段可用。原生核验复用原 plan verifier 的固定 Run Query→Describe 顺序，分别采用计划/步骤的类型、队列、时限和重试约束；检查当前 started attempt、build、取消/关闭、暂停、重复/缺失 pending 等事实，数据库投影不足以通过。
- `persistence/task_agent_plans.py`、新增 `task_agent_steps.py`：从原请求、实际输入/响应与决策 Evidence 重新构建 CheckedAgentDecision；计划读新增返回已校验源的内部方法，原引用式返回保持。步骤源读取将全部原生检查绑定到完整 TaskAgentStepRequest，要求当前步骤的 key、能力版本、依赖和 Tool 次数与原持久计划精确一致，且为完整、无需介入的只读建议。每次再核对当前权限/策略/Registry/原件与执行代际，不新建决策或回执、不修改共享 verifier。
- 对应契约/原生证明/持久读取测试、`workers/agent/tests/test_task_agent_native.py`、新增旧 M3 Replay 测试及三份归档文件：验证正常、拒绝、取消与兼容；完整文件及 SHA 见[机器记录](evidence/m3_s4_step_admission_20261016.json)。
- 本记录和任务索引：登记实际结果、失败、边界和后续工作。

**CheckedTaskAgentStep 只是已校验的建议来源，不是执行许可。** 前序依赖回执仍须通过真实 SkillRun/ToolCall、Artifact/Evidence 和字节核对后才能用于参数物化。本轮未生成这些持久执行事实，没有将结构合法的回执或原生 Query 当作其真实性证明，也没有启用默认正式执行/交付端口。

## 两项实际修正

能力步骤原先复用 M2 artifact policy 的 60 秒单次、300 秒总时限、最多 4 attempts。M3 已冻结只读能力为 60/180 秒和 3 attempts；本轮在原 Task 分支加入 `m3-task-agent-readonly-budgets-v1` 补丁，保留原 heartbeat 10 秒和固定全 Task 截止时间，新 History 使用批准的额度，旧 History 保留原命令用于 Replay。M2 artifact policy 没有改变；旧额度的在途步骤不能用新步骤核验器冒充符合当前门禁。

原生测试还实证了取消竞态：能力来源校验期间请求 native cancel，Query/Describe 可先看到取消，随后 Activity 将核验拒绝作为普通错误返回；原 Task 仅按错误链判断取消，可能没有进入补偿并落为失败。修复在 M3 分支用 SDK 的原生取消事实识别该情况，经过原补偿后返回取消；不能由数据库或客户端布尔值触发。新增 `m3-task-agent-native-cancel-race-v1` 补丁保留旧 History，未改变 M2 的取消命令语义。

原生用例覆盖来源核验期间取消与核验后取消，两者均真实落为 CANCELED、执行原补偿、工具/交付次数为 0，并严格 Replay。另三项新增原生反例覆盖步骤前撤权、代际变更和传入步骤与原生请求不一致；均在实际工具调用前拒绝。

## 验证与历史来源

新增 **58 项软件测试**：33 项步骤原生证明反例/正例（原计划 profile 保留）、14 项持久步骤源读取、5 项完整请求摘要绑定、4 项原生 Task 扩展、2 项旧 M3 History 回放。相关软件专项 **124 passed**，1.66 秒；取消专项 **2 passed / 17 deselected**，2.06 秒。完整后端软件 **2315 passed / 273 deselected**，70.96 秒，0 skip，1 个既有 Starlette 弃用提示。273 项 integration/e2e 未运行，不能签完整运行验收。

为验证新补丁兼容，在忽略目录从 `git show 0f484d2` 提取原样的 17 个 Workflow 包文件，用该提交的软件原生测试在真实本地 SDK 测试服务分别运行成功/取消各一项；测试只增加保存 fetch_history 的输出，没有改 History、Workflow 或原活动行为。旧包的两个原生生成专项分别 **1 passed**（1.33/1.37 秒）。归档成功 History 53 events/61,631 bytes，取消 History 51 events/45,809 bytes；步骤确实为 4 attempts，均不含本轮两个补丁。

[历史来源清单](../../tests/fixtures/m3_history/before_step_admission_manifest.json)固定原提交、SDK 1.30.0、源码/历史 SHA 及测试替身边界；[成功 History](../../tests/fixtures/m3_history/task_agent_before_step_admission_success.json)、[取消 History](../../tests/fixtures/m3_history/task_agent_before_step_admission_cancel.json)为新归档的原始软件历史，没有覆盖此前 M2 归档。当前代码对这两份旧历史严格 Replay **2 passed**，0.68 秒；单独运行时有 3 条 pydantic_core 沙箱加载提示，全量顺序下仅保留前述 Starlette 提示，未过滤警告。

原生测试使用原 DigitalEmployeeTaskWorkflow、真实 SDK Query/Describe/Activity 和本轮 SQL 步骤读取实现。SQL/IAM/发布资格/预算/对象存储为明确替身，模型为 MockTransport；Skill/Tool 的软件 handler、物化和当前诊断网关仍在测试宿主提供，SkillRun/ToolCall 和交付回执也是测试边界。**通过不代表真实数据库、提供方、完整 Tool Gateway、正式成果或 S4 验收已完成。** 没有新增正式 Workflow 或第二套状态机。

mypy **643 源文件**、Ruff、**645 文件**格式、OpenAPI/TypeScript 可复现和差异检查通过。四个内部包离线构建成功，七个修改/新增生产模块与 wheel 字节一致。`uv.lock`、第三方依赖和批准冻结源保持；无新迁移。源码、日志引用/摘要及最终资料检查见机器记录；本轮保留完整软件和专项 stdout 于忽略目录 `.tools/m3-step-admission-20261016/`，无真实凭据。

初次源字节反例误用了 slots 对象的 `__dict__`，随后对不可变 tuple 赋值也失败；改用 dataclass replace 和新 tuple 后通过，没有改产品校验。原生全文件首次 **17 passed / 1 failed**，暴露上述取消竞态；先将既有在途取消同步点移到校验完成后，再单独新增校验期间取消的反例并修复原内核，两个路径均纳入最终全量。初次构建命令重复使用不支持的 `--package` 参数报 exit 2，改为四个独立离线构建后通过。首次格式问题修正后全范围通过；失败未作为完成证据。

## 遗留与下一步

继续实施真实 SkillRun/ToolCall 的稳定 operation、持久尝试/回执、依赖输出核对和交付 Artifact/Evidence；步骤源读取不能替代这些执行事实。计划/执行/交付控制工厂仍需完整接通。账号/价格、完整聊天计量与费用凭证资产、主备/修复/结算、正向补参/审批/接管、Continue-As-New、真实三轮评测/版本比较及发布仍待完成；实际评测启动及 CLI 认知仍关闭。

没有读取、复制、输出、摘要或修改真实 `.env.m3`/Key，没有启动前端/预览后台、Docker 或 PostgreSQL，没有远程 CI。真实模型请求与费用均为 0。M3 未完成；24 项标准、500/100/30/1 元上限及 S8 另行授权保持。
