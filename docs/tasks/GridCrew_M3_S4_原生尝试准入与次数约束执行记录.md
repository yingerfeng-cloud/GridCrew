# M3 S4 原生尝试准入与次数约束执行记录

日期：2026-10-16；输入提交 `5c89478`。承接[独立登记](GridCrew_M3_S4_能力独立登记与稳定操作执行记录.md)，本轮实施原生尝试身份、追加准入记录和次数约束。前端/预览后台、Docker、PostgreSQL 继续暂缓，真实模型请求和费用为 0。

## 修改文件与行为

- `contracts/task_agent.py`、`application/model_execution.py`、`temporal_workflows/task_agent_execution.py`：新增不含 task token 的原生尝试 DTO/端口。实际 verifier 复用当前固定 Run Query→Describe、步骤摘要、pending started attempt、队列/build/期限/取消检查，最后从 SDK Activity Info 提取真实 Activity ID 和 attempt；调用者不提交尝试编号。原 plan/step verify 接口保持。
- 新增 `persistence/capability_attempt_models.py`、`capability_attempts.py`：SkillAttempt/ToolCallAttempt 独立追加表及内部准入服务。必须有匹配的原 SkillRun/ToolCall 和 ActivityOperation；当前 execution:operate 检查先于来源对象读取，原决策/步骤/原件重新核验，两次独立原生探针必须一致，写入前再核对当前权限。返回的 existing 只表达原准入已存在，不是发送或执行许可。
- 原操作下的连续序号最多 3，同一 namespace/Run/Activity/native attempt 返回原记录；原事实摘要、身份、主体或计数不同拒绝。结果未知/已应用等非 claimed 操作不能用此入口盲目再准入。原生新的只读尝试仍在同一 operation 累计，不能通过换 Activity 身份绕过三次上限。
- 对原计划中的 ToolCall，按 tenant/Task 共享事务锁计数全部 ToolCallAttempt，最多 4 条；其他登记已占用的次数同样计入。满额时同一旧准入可以只读复用，不再占次数。记录在实际调用前保守占用，不能把“已准入”统计为“已发送”或“成功调用”。
- `0038_m3_capability_attempts.py`：两表、同租户登记/实际 Run/主体外键、native 唯一身份、Task 计数索引、追加/当前执行图/连续序号/次数限制。追加和原 operation counter 需同事务提交，两个 deferred constraint trigger 防止只写一半；counter 更新不得回退或偏离事实。已有历史阻止降级。
- 相关软件/原生测试及共享显式替身；更新原生 catalog 检查准备和离线预览准备 head 为 0038，未在本工作区启用预览。修改文件及 SHA 见[机器记录](evidence/m3_s4_capability_attempts_20261016.json)。
- 本记录、权限说明和任务索引：记录边界及后续工作。

**这里仍没有执行发送、输出或成果生产者。** 准入只记录当前原生尝试已经获准进入后续核验阶段；Gateway 的实际参数/依赖输出、Registry required_actions、目标/出口/审批与结果观察仍须完成。没有新 SQL 扫描、任务状态机、计时器或额外 Workflow，Task 生命周期继续唯一来自 Temporal。

当前 Task 四次约束覆盖已登记的计划级 ToolCall；Skill 内嵌工具的父子绑定与同一计数路径尚未接入，不能声称全链路工具次数验收通过。已完成回执的读回、实际发送 fencing、unknown 对账和迟到回执同样待实现。M3 正向 Continue-As-New 尚未接通；换身份上限测试使用明确 native 边界替身，不充当跨 Run 续办证明。

## 验证结果

新增 **28 项软件测试**：20 项持久准入/复用、三次累计、原记录/计数变更、缺登记、未知状态、事务失败、跨登记 Task 次数、探针变化/撤权和满额复用；3 项实际 SDK verifier 身份提取的单元边界测试；3 项 ORM/迁移形状；2 项原生 Task 扩展。

相关专项 **121 passed**，2.66 秒；新原生专项 **2 passed / 19 deselected**，2.41 秒。原生扩展运行原 DigitalEmployeeTaskWorkflow、实际来源读取、登记/准入代码和真实 SDK verifier。正常 Activity 重复准入返回原事实；另一用例在首个准入事务后、handler 前故意失败，真实 SDK attempt 2 追加第二条记录，原 operation 未换键，软件 handler 仅执行一次；两条路径严格 Replay 不新增记录或调用。

SQL/IAM 数据/发布资格、预算、对象存储和 HTTP 模型响应仍为明确替身，Skill/Tool handler、输出与交付仍是原软件宿主边界。**不证明生产数据库、真实 Tool Gateway 发送或实际成果。**

完整后端软件 **2370 passed / 275 deselected**，74.75 秒，0 skip，1 个既有 Starlette 弃用提示；既有 M2/M3 历史回放包含在回归中。275 项 integration/e2e 未运行，新增其中 1 项是两表三个范围 FK 和七个 enabled trigger（含两个 deferred counter）的 catalog 核验准备。真实 SQL 并发/约束仍待复验。

完整 `upgrade head --sql` 离线生成成功，head 为 0038；没有启动或连接 PostgreSQL。生成成功不等于 PostgreSQL 已解析/执行或约束已生效。原生时间跳跃服务仅用于 SDK 测试，不是 Docker 或替代数据库。

mypy **655 源文件**、Ruff、**657 文件**格式、OpenAPI/TypeScript 可复现、差异检查及 S0 原 20 源冻结通过。四个内部包离线构建，6 个生产模块与 wheel 字节一致；`uv.lock` 和第三方依赖保持。最终资料/安全检查和日志摘要见机器记录，完整软件/专项/离线 SQL 日志位于忽略目录 `.tools/m3-capability-attempts-20261016/`。

初次静态检查将共用 ORM 查询的结果推断为 Base，显式限定 SkillAttempt/ToolCallAttempt 后通过；新增导入/SQL字符串排版问题已修正。部分补丁因上下文不匹配被工具拒绝且未写入，重新读取定位后应用。没有软件/原生运行失败被改记为通过，没有更改旧 History 或放宽其断言。

## 遗留与下一步

继续实现原生准入后的实际参数/依赖字节核对、Skill 内嵌 ToolCall、发送事实、实际服务端回执、输出 Artifact/Evidence 及交付；当前入口不能被当作完整执行授权。默认 Worker 执行/交付工厂、真实账号/价格/完整聊天计量和费用资产、主备/修复/结算、正向补参/审批/接管/Continue-As-New、真实三轮/发布与浏览器仍待完成。

未读取、复制、输出、摘要或修改真实 `.env.m3`/Key，没有前端/预览后台、Docker 或 PostgreSQL 启动，没有真实模型调用/费用和远程 CI。M3 未完成；24 项标准、500/100/30/1 元上限及 S8 另行授权保持。
