# M3 S4 文件 Skill 执行与成果发布执行记录

日期：2026-10-16；输入提交 `be7487c`。承接[文件结果上传与证据发布](GridCrew_M3_S4_文件结果上传与证据发布执行记录.md)，接入文件 Skill 的实际子结果消费、纯计算、独立成果发布及恢复组合。前端、预览后台、Docker/PostgreSQL 继续暂缓，真实模型调用/费用为 0。

## 修改文件与行为

- 新增 `persistence/capability_publication.py`，从原文件工具发布器提取共用 M1 上传、有界字节回读、采集者当前权限及 Result/Evidence/关联/Audit/Outbox 原子发布。仅受信内部生产者提供可复核来源；发布前和最终事务内分别重新派生并比较来源。校验原请求/登记/实际原生尝试的稳定身份；两种结果使用各自具体表，不能变成通用 JSON 结果入口。原文件工具的幂等键、输出标题/文件名、回执和迟到观测行为保持，30 项原发布器软件测试继续通过。
- 新增 `persistence/file_skill_results.py`：只接受已部署的文件 Skill、固定输入/输出 Schema、原参数和唯一直接文件 Tool 依赖。登记、真实 SkillAttempt 准入、当前原生身份/原操作/最新次数与当前权限均须匹配，再返回原 Skill 的内嵌 Tool 请求；没有伪造顶层计划步骤或额外参数。
- Skill 发布只接收真实子回执引用，由已有完整消费者读实际 ToolCallResult/发送事实/Evidence/活动关联/输出字节；按原 FileInspectionInput 调用实际纯 `verify_file` handler 计算 FileVerificationOutput，不能采信调用者或模型提供的 Skill 文本。计算前后和最终发布前复核当前原生尝试、权限与输入；新的已准入尝试会阻断旧尝试发布。
- SkillRunResult 独立引用自己的 SkillAttempt、输出 Artifact、Evidence 和原真实 ToolCallResult。一个真正的新 Skill 原生重试可消费同一原请求中已经完成的子结果：保留 Skill 尝试 2/Tool 尝试 1 的各自实际来源，不为凑齐父子尝试号重复调用文件工具。数据库已有 0040 子图和 0041 文件发送约束继续适用，没有新增迁移或 Task 状态。
- 已完成的 Skill 经当前来源/权限和完整父子图回读后复用，不新增 Skill/Tool 尝试或上传。采集方法本身也先查已发布事实，复核原子回执字段及真实子 ID，避免重复采集时用新的时间重写原结果。证据/关联/字节破坏、权限撤销及伪造子回执均拒绝，不退回重新读取工具来掩盖错误。
- 新增 `workers/tool/file_skill_execution.py` 进程内组合入口：查已有 Skill → 受控准备/准入 → 正式 Tool Gateway 执行或复用 → Skill 计算与发布 → 当前授权回读。根据当前已校验 Registry 治理期限限制后续整条执行链，仍受原生 Activity 超时约束。超时、取消或发布失败保留真实 Tool 事实，不写假的 Skill 完成，也不直接设置 Task 成功。没有创建第二套重试调度或企业任务状态机。
- `contracts/platform_skills.py` 集中声明文件 Skill binding，Tool Gateway 保持原名称显式导出。输入/输出 wire Schema 和 binding ID 不变，源码实现摘要随实现变更更新；既有 Release/决策/History 不回写，正式运行仍须固定匹配的发布候选。测试夹具增加实际治理超时配置及两种结果的限量排序支持。

文件与 SHA 见[机器记录](evidence/m3_s4_file_skill_20261016.json)。没有新增依赖、公开路由或迁移；head 仍为 0041，91 个第三方锁记录保持。

## 验证结果

新增 **20 项软件测试**，使用实际 Skill/Tool/M1 服务/发布器/消费者组合，覆盖独立父子结果、完成 Skill 的当前重试复用、工具已完成而 Skill 未完成时恢复、三种 Skill 发布故障回滚、五种伪造子回执、取消、新准入次数 fencing、父/子关联或成果破坏、当前权限撤销、采集幂等、拒绝 Tool 冒充 Skill，以及真实 Registry 两秒期限下的整体超时。正向没有手动补 SkillRunResult、ToolCallResult、专用 Evidence 或关联来冒充生产者。

专项 **161 passed**，27.06 秒；完整后端软件 **2580 passed / 277 deselected**，105.46 秒，0 skip，1 个既有 Starlette 弃用提示。mypy **688 源文件**、Ruff、**690 文件**格式、OpenAPI/TypeScript 可复现及 S0 **20 源冻结**通过。contracts/persistence/tool-gateway/worker-tool 四包离线构建，生产模块 wheel 字节及最终资料、安全核验见机器记录。

共用发布提取时修正了 ORM union 的类型收窄；精确补丁数次因格式化后上下文不符被拒绝且没有写入，重读后应用。最初 17 项新增测试通过，随后补充采集幂等和错误步骤到 19 项；完整回归通过后，最终自查发现整个 Skill 还需执行登记治理期限，补上真实期限及超时故障检查，最终 20 项和完整回归均通过。没有放宽来源、权限或次数规则来消除失败。

新增组合中的 SQL、原生身份、Registry/权限及对象存储为明确替身。上述结论**不证明真实 PostgreSQL/MinIO/Worker 或完整 Task 已执行成功**；277 项数据库/e2e 均未运行，不签署 M3 阶段门禁。进程内执行入口未接入 CLI 默认工厂或新 SDK Activity，当前仍不启动正式执行。

## 遗留与下一步

接入资料 Connector 的固定环境/目标、持久发送和真实服务回执，扩展资料引用 Skill 的真实结果发布；随后接入默认 Worker/Activity 和原 Task 成果交付。继续完成模型计量/账户价格/费用资产与真实主备/预算结算、正向补参/审批/接管/Continue-As-New、真实三轮评测/发布/浏览器以及原生数据库约束和并发验证。

未读取、复制、输出、摘要或修改真实 `.env.m3`/Key，没有启动前端、预览后台、Docker、PostgreSQL，也未运行远程 CI。M3 未完成，24 项最终验收、500/100/30/1 元预算与 S8 单独授权保持。
