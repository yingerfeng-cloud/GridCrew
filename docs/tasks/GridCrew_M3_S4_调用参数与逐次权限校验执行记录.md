# M3 S4 调用参数与逐次权限校验执行记录

日期：2026-10-16；输入提交 `80f7ae1`。承接[内嵌工具关联](GridCrew_M3_S4_Skill内嵌工具关联与共享额度执行记录.md)，本轮实现正式 Task 调用前的实际参数、当前资源权限及固定策略交集校验。前端/预览后台和 Docker/数据库复验继续暂缓，真实模型请求与费用为 0。

## 修改文件与行为

- 新增 `persistence/capability_call_checks.py`：`SqlCapabilityCallChecks.check` 从原生步骤来源读取器重建原决策，当前 execution:operate 检查先于来源对象读取，按已部署类型重新物化原参数，不接收另一份调用参数、许可标志或模型提供的资源目标。两轮原来源及当前资源/策略核对必须一致。依赖前序输出的步骤仍要求实际持久回执/字节证明；目前没有该证明消费者，显式拒绝，不使用调用者提供的 DTO 冒充结果。
- 文件调用绑定原输入引用中的确切 Artifact ID/版本/SHA、实际同 tenant/organization/workspace 的活动成果、可用且 clean 的版本、媒体类型及大小；artifact:read/download 检查的是该真实 Artifact，不能以 Task 的 execution:operate 替代。资料读取/引用参数绑定原 Tool/Connector 闭包；只从实际 Release 中选择唯一匹配连接器的固定环境，再经现有 ConnectorEnvironmentService 核对当前版本/状态/目标。未使用的环境不会被任意挑选，模糊或失配拒绝；超时取 Registry 和固定环境期限的较小值，不读取凭据或发起 HTTP。
- 当前 Registry 的 Skill/Tool/Connector 对象、精确版本及部署描述重新核对；治理 required_actions 必须能映射到本次真实只读资源，并与当前权限/固定策略同时满足。实际文件、工作空间、Task、Release、Registry 和环境各用自己的资源 ID/范围/属性；没有可证明 owner 的资源不借用 Task owner。未绑定的操作、写入权限或未注册动作拒绝，不猜测目标或自动授予。
- `check_nested` 继续使用真实原 SkillRun/已准入 SkillAttempt 的关联。文件参数原样投影，资料引用只投影其 document 字段，具体输入类型再次严格校验；没有伪造顶层 Agent Tool 步骤。原生/来源探针等待后，重新核对全部资源权限，最后完整 IAM 快照后不再追加异步读取。
- 新增 `persistence/selected_permissions.py`：读取精确 permission_policy 版本前检查当前 policy:read，验证 tenant/版本/Schema/摘要及正文。固定策略只能收窄当前 IAM；Release 权限组和 DataScopePolicy 权限组分别必须允许每个实际操作，空组/deny/正文漂移拒绝。策略 SQL 读取后再次获取当前动作权限；最终使用一份最新 IAM snapshot 同时核对全部操作及配置读取权限，避免后续异步读取留下较早权限检查的旧结论。拒绝保留既有安全审计，不写业务运行结果。
- `persistence/model_input_exports.py` 复用同一交集校验，保留输入分类、真实来源、DataScopePolicy 和逐源授权链；异步策略读取后的当前主体/权限检查增强，既有外发软件反例保持。非法策略正文统一为受控 InvalidMutation，不向调用方暴露原 ValueError。
- 新增两个软件测试文件及两个显式夹具；既有证据/登记夹具支持注入完整测试决策及资料 Tool 的精确参数投影。没有新增依赖、锁边、HTTP API、数据库表/迁移、默认 Worker 执行入口或额外工作流。完整修改文件及 SHA 见[机器记录](evidence/m3_s4_capability_call_checks_20261016.json)。

这里返回的是内部已核对参数及范围，**不是发送凭证、完成回执或长期授权 Token**。实际 Gateway 发送仍须结合当前原生准入、持久领取/fencing、逐次授权及可复用的真实结果事实；不能把本校验成功记成工具已执行。本轮没有运行 Skill/Tool handler，没有写入输出 Artifact/Evidence、发送事实或 Task 终态，也未装配到默认执行 Worker。

## 验证结果

新增 46 项软件测试：42 项覆盖原参数/真实资源映射、当前 IAM 与固定策略独立拒绝、合法 frozen deny/缺动作/条件、版本/范围/大小/状态变化、文件和资料 Skill/Tool、固定环境/超时、嵌套投影及探针中撤权、治理动作映射、伪造前序回执和最终 IAM 快照；4 项验证 selected deny 优先、异步读取时动作/角色范围撤销及空组选定策略。专项 138 项通过，包含既有模型外发/原登记/尝试/嵌套用例。

这些专项运行真实来源重建、契约校验、IAM evaluator 和权限交集代码；SQL/Registry/策略数据、对象存储、原生状态和模型响应是明确测试替身。没有把这些用例记成 PostgreSQL、真实 Connector HTTP 或模型验收。全量后端包含既有实际 Temporal SDK/History 回归，但没有本校验服务与真实数据库/Task 的联合运行结论。

最终后端软件 **2445 passed / 275 deselected**，81.43 秒，0 skip，1 个既有 Starlette 弃用提示。mypy **666 源文件**、Ruff、**668 文件**格式、OpenAPI/TypeScript 可复现通过；持久层包离线构建，3 个修改生产模块与 wheel 字节一致。最终资料/安全检查和日志 SHA 见机器记录。275 项 integration/e2e 继续排除，未记为 skip 后通过。没有迁移变化，head 保持 0039；S0 原 **20 源冻结**、依赖锁及 **91 个第三方依赖**保持。

实现中修正了测试夹具的引用摘要标准化、租户级配置读取授权、资料 Tool 参数投影及角色范围撤销模拟；非法策略条件最初抛出 ValueError，现已转为受控拒绝。初次全量通过后，检查发现嵌套路径在最终完整权限快照后还有一次多余异步 Task 检查，已删除并重跑最终全量。没有放宽生产拒绝规则或用旧日志替代本次验证。最终日志与前一版全量日志保存在忽略目录 `.tools/m3-capability-call-checks-20261016/`，摘要见机器记录。

## 遗留与下一步

继续实现能力结果的真实输出/回执记录与回读、前序输出字节验证、实际 Gateway 发送与 fencing/unknown 对账，随后接入默认 Worker 执行/成果交付。当前拒绝依赖输出是待完成消费者的明确停点，不是把 M3 缩为单步任务。

真实账号/价格/完整聊天计量及费用资产、主备/修复/结算、正向补参/审批/接管/Continue-As-New、真实三轮/发布/浏览器和原生数据库仍待完成。未读取、复制、输出、摘要或修改真实 `.env.m3`/Key；没有启动前端、预览后台、Docker 或 PostgreSQL，没有真实模型调用/费用或远程 CI。M3 未完成，24 项标准、500/100/30/1 元预算及 S8 另行授权保持。
