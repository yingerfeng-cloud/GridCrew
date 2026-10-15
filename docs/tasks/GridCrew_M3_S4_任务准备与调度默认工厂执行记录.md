# M3 S4 任务准备与调度默认工厂执行记录

日期：2026-10-16；输入提交 `7b24ab8`。承接[资金池与输入准备入口](GridCrew_M3_S3S5_资金池与评测输入准备入口执行记录.md)，本轮将既有 M3 Task 输入准备与评测启动资格检查装配到实际 Tool Worker/Dispatcher 默认入口。前端、预览后台和 Docker 复验继续暂缓。

## 修改文件与行为

新增 `gridcrew_worker_tool/factory.py`，从实际 Settings/engine 组合 AuthorizationService、ExecutionFactService、RuntimePolicyService、ArtifactService 和 SqlTaskAgentPreparer，再注入既有 SqlTaskActivityStore 和 TaskControlActivities。Tool Worker 默认启动使用该工厂；数据库中的 assembly 来源进入 M3 准备，原 M2 来源仍走原分支，不由客户端选择。准备服务没有模型适配器、发送开关或预算预留能力。

新增 `gridcrew_dispatcher/factory.py`，为原 TemporalDispatchService 装配 SqlEvaluationTaskStartQualification、实际资格解析器及隔离执行身份读取器。默认入口保留原 Task 创建权限检查，再按原评测分配、候选/套件/数据集、隔离主体、组织/空间和原轮次核验，重新检查当前 evaluation:run；未合格不得原生启动。没有新建调度进程或 SQL 状态机，也没有放开正式/沙箱 Task 的其他未实现创建入口。

从 API 的 `registry_catalog.py` 提取 `gridcrew_tool_gateway/deployment_catalog.py`。API、Tool Worker 和 Dispatcher 使用同一实际 Workflow/Skill/Tool/Connector 目录。调用方传入自身已安装的 Workflow 资源；共享代码不导入 Workflow 运行时，不读取客户端可执行标记或任意远程目录。原八个 Workflow 源文件、实际绑定、输入输出契约和依赖摘要算法保持；缺源码不能生成部署目录，源码变化会改变 Workflow 实现 pin。这是已安装实现的校验，不等于服务健康或运行验收。

Agent Worker 的默认认知/持久 Gateway 工厂、计划回读控制端口、Skill/Tool/交付回执尚未装配，实际评测启动 API 仍关闭。**本轮只接通准备和调度资格默认工厂，不签完整 Worker/Gateway 链路可运行。**

## 依赖与安装

Tool Worker 增加对现有 application、object-store、temporal-workflows 包的直接引用，用于授权/Artifact 准备及实际 Workflow 目录；Dispatcher 增加现有 tool-gateway 包，复用实际能力绑定。没有新增内部包或第三方包；四条内部边已在两个 pyproject 和正式 `uv.lock` 中同步。

改动前的公共锁保存在[原锁存档](evidence/m3_s4_before_worker_composition_20261016.lock)，精确增量见[锁回执](evidence/m3_s4_worker_composition_lock_extension_20261016.json)。冻结校验器先核验原锁仍通过此前全部冻结/增量规则，再只允许上述四条边和对应 requires-dist；**91 条第三方记录及其他字段完整保持**。增加四项反例，篡改外部约束、增删其他边、扩充回执字段，即使重算新锁摘要仍拒绝。没有改写原 20 源冻结清单或既有回执。

`uv sync --frozen --offline` 成功，只重建/替换 Tool Worker 和 Dispatcher 两个内部包，没有解析新外部版本或下载新依赖。API、Tool Gateway、Tool Worker、Dispatcher 四包离线构建成功，6 个变更生产模块与 wheel 字节一致。无新迁移，数据库 head 保持 0036。

## 验证结果

新增 **18 项软件测试**：4 项锁增量反例、12 项目录/默认资格工厂/资源释放用例，以及 2 项实际 Temporal 准备路径扩展。相关软件专项 **53 passed**，10.27 秒；原生准备专项 **4 passed**，2.86 秒；完整后端软件 **2230 passed / 273 deselected**，55.26 秒，0 skip，保留 1 个 Starlette 弃用提示。

原生专项使用真实 SDK Workflow、注册的 TaskControlActivities、原 Task Workflow，以及原生模型 Query/Describe 准入和严格 Replay；其中新增两项使用默认 Tool 工厂创建的 SqlTaskActivityStore/SqlTaskAgentPreparer，原两项保留直接组合路径。正常路径产生固定认知输入，撤权路径在模型前拒绝，Replay 不新增准备或模型端口调用。模型端口明确返回 unresolved，任务不宣称成功；SQL、IAM、用途/发布资格、策略和对象读取仍为明确替身。因此不证明生产数据库、提供方、实际资金预留/费用或整个 S4 完成。

默认调度工厂专项运行真实资格检查代码，覆盖权限、隔离主体、原轮次和案例变更；SQL/IAM及资格事实边界为替身，没有发出原生启动。另两项默认入口反例证明：已经建立客户端后若工厂失败，仍释放本进程 engine/telemetry。目录专项核对 API 绑定一致、缺源码拒绝及三个源文件变化后实现摘要变化。

mypy **637 源文件**、Ruff、**639 文件**格式、严格基线、S0 20 源冻结、OpenAPI/TypeScript 可复现及差异检查通过。既有 M2 归档回放和启动失败清理包括在全量回归中，未重录历史或放宽断言；本轮没有新增接口或前端改动。

初次目录专项使用了不存在的 Connector 标识，实际目录按预期拒绝；测试已改为引用既有正式常量并复验通过。初次资源清理用例的模块类型注解及新增导入格式问题已修正，最终全范围检查通过。这些初始失败不计为通过。

没有启动 Docker、PostgreSQL、前端或预览后台；没有读取、复制、摘要、输出或修改真实 `.env.m3`/Key。真实模型请求与费用均为 **0**。修改文件及 SHA 见[机器记录](evidence/m3_s4_worker_composition_20261016.json)，离线包位于忽略目录 `.tools/m3-worker-composition-20261016/dist/`。

## 遗留与下一步

继续装配 Agent 持久 Model Gateway/认知工厂、当前账号/价格与真实计数资产、计划回读和能力执行/交付控制端口。资金池/输入实际登记、数据库与对象服务、逐次权限、SkillRun/ToolCall/输出回执、补参/审批/接管/Continue-As-New、主备/修复/费用、三轮评测与版本比较、发布/入职/灰度/回滚、浏览器和 S7/S8 仍待完成。本轮未运行远程 CI。

M3 未完成；原 24 项最终标准、500/100/30/1 元上限、前端/Docker 暂缓和 S8 另行授权保持。
