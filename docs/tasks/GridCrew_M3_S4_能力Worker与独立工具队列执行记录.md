# M3 S4 能力 Worker 与独立工具队列执行记录

日期：2026-10-16；输入提交 `1118f70`。承接[资料引用 Skill](GridCrew_M3_S4_资料引用Skill执行与成果发布执行记录.md)，接入受控能力 Activity 的进程组合、独立工具槽位和任务分支的版本化路由。前端/预览后台、Docker/PostgreSQL 继续暂缓，真实模型调用/费用为 0。

## 修改文件与行为

- `temporal_workflows/constants.py`、`task_agent.py`、`task.py` 和内部 `TaskAgentStepAdmission` 增加设计约定的 `gridcrew.execution.tool.v1`。新任务分支通过 `workflow.patched("m3-capability-isolated-tool-queue-v1")` 调度到独立队列；历史 Replay 保持原控制队列命令。步骤 Query 同时返回实际队列，SDK verifier 要求 Query 队列与真实 Activity Info 一致，不能仅因步骤名称相同就在任意队列执行。原操作/请求键、实际原生尝试、期限、次数和 Task 生命周期权威保持。
- 新增 `workers/tool/capability_factory.py`：进程所有的可信服务采集主体、实际 `SqlAgentDecisionEvidence`、受保护目标目录及可选凭据解析器必须显式提供，租户和存储环境须匹配。模型/工具采集主体可以是同租户的不同服务，每次仍分别通过当前 IAM；不自动授予角色、借用原 actor 权限或把构造对象当作准入。
- 工厂装配实际 Artifact/Registry/策略/环境服务、原生计划/步骤 verifier、持久来源读取、SkillRun/ToolCall 登记与实际尝试、完整输出消费者、文件/资料 Gateway 和两类 Skill 生产者。四条执行路径共用相同原 Task 来源、当前权限、实际准入与受保护发布规则，不接受预先填写的完成结果或裸参数。
- 新增 `capability_execution.py`，重新核对原请求/当前能力契约和实际 Registry 版本后，按确切的 kind/binding 选择文件 Tool、资料 Tool、文件 Skill 或资料引用 Skill。未知实现拒绝，不按名称/关键词选择能力，不把诊断许可作为正式许可；返回引用均由对应真实生产者和完整消费者产生。
- 新增 `capability_activities.py`，只接受独立工具队列内有 token 的远程 SDK Activity：1—3 次、heartbeat≤10 秒、start-to-close≤60 秒、schedule-to-close≤180 秒及有限原生 retry policy。进程拥有的两秒心跳在取消/完成时清理；权限、上下文/期限、未决发送与资料协议错误使用有限且不包含私有正文的拒绝类型。没有适配器暗重试、Task 状态写入或模型请求。
- `workers/tool/main.py` 在显式绑定存在时把计划回读加入控制 Worker，能力执行加入独立 Worker，最多 4 个并发，沿既有生命周期/健康探针/优雅关闭管理。新能力执行不注册到控制槽。旧 M3 尚未完成的控制队列能力步骤有专门拒绝处理器，要求受控 Task 恢复，避免无 handler 无限等待或在控制槽重新外发；不会自动迁移、重发或伪造旧结果。已完成的旧历史可直接 Replay。
- Activity observation 增加有限的计划/能力操作标签及 typed UUID 引用提取，关联原 Task 和结果 execution/evidence ID，不读取模型正文或任意字典值。CLI 无绑定时保持既有控制/探针路径；构造工厂、注册方法和运行测试不等于启用真实部署。

文件与 SHA 见[机器记录](evidence/m3_s4_capability_worker_20261016.json)。没有新依赖、锁改动、公开路由或迁移，head 保持 0043。受管 Workflow 源码摘要随版本化实现变化更新，既有 Release/决策/History 不回写；架构基线和已接受 ADR 保持。

## 验证结果与边界

新增 26 项软件检查与 2 项实际 HTTP 路由检查：SDK 队列/期限/尝试拒绝、有限错误、真实工厂共享服务接线、独立槽位/可选注册/资源清理、旧队列拒绝、取消后心跳清理、跨租户/主体/环境缺失、允许不同模型/工具采集主体但不授予权限、Query/真实队列匹配，以及四类实际 Gateway/Skill 路由与成果回读。专项 **107 passed**，1.94 秒。

原生 SDK 任务分支和旧 M3 两份历史回放专项 **23 passed**，14.81 秒，实际 capability Activity 位于新工具队列；原 M2 历史回放纳入完整软件回归。此专项的模型/SQL/IAM/对象存储/交付仍是明确替身，**不证明正式能力发布器已在真实数据库/Worker/完整 Task 中运行成功**。四条实际路由另用生产 Gateway/Skill/结果发布和消费者验证，资料流经测试自有端口的真实 HTTP，无 mock response。

初次专项 97 passed / 1 failed，原因是测试夹具漏传 `monkeypatch`；补正后通过。类型检查还指出队列 Literal、混合控制方法列表和测试辅助类型问题，均在最终回归前修正。自查后将采集主体的匹配条件明确为同租户，允许独立模型/工具采集身份，并补充跨租户和不授予权限的验证；没有放宽实际 IAM、原生来源、次数或发布规则。完整统计、构建/冻结与最终资料/安全检查见机器记录。

最终完整后端软件 **2636 passed / 358 deselected**，111.86 秒，0 skip，1 个既有 Starlette 弃用提示；定向实际 HTTP **109 passed**，42.98 秒。358 项未纳入软件门禁，上述 HTTP 项另行运行；原生数据库/e2e 未运行。mypy **717 源文件**、Ruff、**719 文件**格式、OpenAPI/TypeScript 可复现、S0 **20 源冻结**通过。三包离线构建、**11 个生产模块 wheel 字节**匹配，91 个第三方锁保持；最终资料/安全门禁见机器记录。

## 遗留与下一步

本轮没有实现/注册原 Task 的 `DELIVER`、M3 结果投影与补偿控制别名，也没有建立 CLI 的真实部署资产加载入口；不能宣称默认 M3 Task 可完整成功。下一步基于完整已授权父子成果和原始来源，完成真实 Task 交付和原结果/补偿控制接入。旧 M3 活跃控制队列步骤须盘点并走受控恢复，不自动重新外发。

真实计量/账户价格/费用资产、主备/预算结算、补参/审批/接管/Continue-As-New、三轮评测/发布/浏览器及原生数据库约束/并发验证仍待完成。没有读取、复制、输出、摘要或修改真实 `.env.m3`/Key，没有启动前端、预览后台、Docker、PostgreSQL 或远程 CI。M3 未完成，24 项最终标准、500/100/30/1 元预算与 S8 单独授权保持。
