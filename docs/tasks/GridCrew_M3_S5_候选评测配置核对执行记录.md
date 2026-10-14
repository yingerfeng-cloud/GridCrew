# M3 S5 候选评测配置核对执行记录

日期：2026-10-14；输入提交 `b0c7246`。沿用用户“暂缓 Docker 复验，继续界面实现”。本批补齐真实候选/套件配置的只读核对与完整案例计划，不启动 EvaluationRun、Temporal Workflow、模型请求或发布。无费用、无新增依赖、无迁移或数据库写入；没有改变架构、已接受 ADR 或 S0 的 20 项冻结源。

## 修改文件和行为

新增 `evaluation_candidate_plans` 契约、应用服务、只读 SQL 检查器和 API 路由，接入既有 API runtime。界面 `CandidateEvaluationPreview.tsx` 同时嵌入候选历史与八步向导末步，OpenAPI/TypeScript 与测试同步。完整文件清单见[机器记录](evidence/m3_s5_candidate_plan_20261014.json)。

新增 POST `/api/v1/employee-releases/{release_id}/evaluation-previews` 是只读配套核对路径，返回 `Cache-Control: no-store`，不替代 M3-API-090 的真实运行启动。输入只包含候选摘要、Suite ID/固定版本/摘要；禁止客户端 passed、执行身份和配置结论。沿用当前会话认证、Origin/CSRF；它不生成业务操作事实、执行命令或可重复消费的授权令牌。

应用先通过现有候选历史服务核验操作者、员工/Release 和全部依赖权限，再通过套件服务核验 Suite/Dataset/每项真实来源及策略/环境权限。操作者还需读取候选专属隔离空间；不冒用隔离身份取得操作者不能读取的数据。新接口沿用独立 `evaluation:read`，不授予 tenant_admin 自动评测权限。

随后复用实际 `ExecutionFactStore.get_release_qualification`，核验当前员工/组织/空间、依赖、真实评测绑定和活动服务身份。岗位取自候选不可变 Position 闭包中的精确模板版本，通过既有受控蓝图解析器验证原件/摘要；不从员工当前模板或客户端岗位标签推测。缺少可识别的历史蓝图时明确无完整计划。

核对项包括候选当前状态、Suite 状态、专属身份/上下文绑定、Suite 与专属隔离空间一致、受控岗位及岗位匹配、模型/自治策略的完整固定引用、全部环境版本集合、当前冻结评分规则。配置不一致返回逐项需调整；权限拒绝或摘要过期返回实际错误。即使全部配置匹配，`evaluation_service=not_ready`、`execution_status=not_started`、`publication_qualification=not_granted` 保持。隔离身份的执行权限、Model Gateway/预算和实际运行条件仍须在真实调度时检查。

依据受控原件和候选实际岗位生成 60 条案例计划：本岗位 20 例、其他岗位 40 例全部预期拒绝且属于硬门禁，10 个正常路由样本单列，其余硬门禁保持。响应契约检查完整性、唯一案例、40 个跨岗位硬拒绝及检查汇总结论。每条状态固定为 `not_run`，不是 Agent 观察或评分结果。核对摘要绑定候选、套件、隔离范围与案例计划，时间另列；摘要不是执行或发布资格。

界面展示实际核对结果、差异和完整 60 例分页计划。提交使用服务端版本的精确摘要；旧候选回执拒绝展示，当前 Suite 可读列表撤销或固定版本读取失败时隐藏缓存结果。版本选择仍限最近 100，Suite 查询窗口 50；更早版本可经固定版本 API 读取。不存在“模拟运行完成”或“评测通过”。

## 验证与失败修复

软件回归、专项、类型/格式/lint、构建、契约重现、冻结、严格基线及安全扫描结果见机器记录。服务、SQL session、HTTP 与前端均使用明确替身；它们不证明真实 PostgreSQL/OIDC/S3/浏览器或正式评测。原生链路按用户指令暂缓，未用替代数据库绕过。

首轮服务测试夹具追加环境节点后遗漏规范化的默认字段，导致摘要校验失败；规范化完整不可变清单后通过。前端可空数据判断及测试请求正文的类型/lint 错误均已修正；补充了可读列表撤销后隐藏旧结果的反例。既有 Starlette、jsdom 伪元素和 Vite 500 kB 包体提示保留。日志在 `.tools/m3-s5-candidate-plan-20261014/`，不入 Git。

application 离线 sdist → wheel 构建通过，新服务模块与源码逐字节一致，原两份评测资源与冻结原件一致。既有 OpenAPI 路径和 schema 语义未变。

## 遗留与下一步

本批没有创建实际 Dataset/Suite、EvaluationRun、Task、Agent/Skill 运行或发布/激活事实。实际数据登记、原生 SQL 读取、真实浏览器核对仍待验证。配置核对不能替代三轮真实评测、四候选最低 720 case-run、预算/回执、原生恢复及 24 项最终门禁。

继续补齐实际评测调度、运行结果和发布闭环所依赖的 Model Gateway/Agent/Tool 运行组合；具备真实服务端运行证据后再开放对应操作。Docker 暂缓与 S8 另行授权保持，S5 与 M3 整体未通过。
