# M3 S4 资料引用 Skill 执行与成果发布执行记录

日期：2026-10-16；输入提交 `be53983`。承接[资料原始响应与原子证据](GridCrew_M3_S4_资料原始响应与原子证据执行记录.md)，实现资料引用 Skill 的实际子结果消费、指定行引用、独立成果发布与进程内恢复组合。前端/预览后台、Docker/PostgreSQL 保持暂缓，真实模型调用/费用为 0。

## 修改文件与行为

- 新增 `persistence/platform_skill_results.py`，从既有文件 Skill 提取相同的原登记/实际 SkillAttempt/当前原生身份/最新次数、当前参数与权限、M1 上传、结果发布和完整回读规则。只提供文件核验、资料引用两个固定处理分支，分别要求确切的部署 binding、输入/输出 Schema、直接 Tool 依赖和环境条件；不是接受调用者任意 JSON 完成结果的接口。
- `file_skill_results.py` 保留既有 `SqlFileSkillResults` 入口，使用固定文件分支，原幂等键、输出文件名和回执语义保持；新增 `citation_skill_results.py` 提供独立的 `SqlCitationSkillResults`。资料请求必须是 `DocumentCitationInput`，具有实际环境和唯一固定资料 Tool，已知无效行范围在准入/HTTP 前拒绝。
- 资料 Skill 先以原 actor 的当前来源与 IAM/Release/DataScopePolicy 读取实际子 ToolCallResult、发送记录、HTTP 证明、活动关联和两份原始/规范化字节。只将已验证的 `DocumentReadOutput` 交给实际纯 `cite_document` handler，精确消费一次对应资料键/版本/摘要的子结果；handler 从实际 UTF-8 原文截取指定行，保留真实回执 UUID、服务版本与数据时间。不接受模型或调用者编造引用正文、第二份子参数或伪造顶层 Tool 步骤。
- Skill 输出经独立 M1 Artifact 上传和实际字节回读后，沿既有共用事务发布 SkillRunResult、专用 Evidence、活动关联、Audit 和 Outbox，并引用实际子 ToolCallResult ID。Skill 计算后和最终事务再次核验当前原生尝试、最新准入、参数/权限与完整子证明；取消、撤权、替换环境和新的实际尝试不能沿用旧发布权。
- 完成 Skill 的重试仍完整回读原父子图及实际成果；工具已完成而 Skill 未完成时，可由真正的新 Skill 原生尝试消费旧子结果，保留各自真实尝试身份，不再次发送 HTTP。重复采集保留原时间/成果/证据，必须是同一实际子回执；证明缺失、关联撤销、字节破坏或伪造回执拒绝，不以重发资料读取掩盖损坏。
- 新增 `workers/tool/citation_skill_execution.py`：在受校验 Registry 治理期限内完成结果复用、Skill 准备/准入、正式资料 Gateway/发布器、Skill 计算/发布和当前授权回读。超时、取消或发布失败保留已发生资料事实，不伪造 Skill 成功或直接改变 Task。没有新增重试调度器或第二套生命周期。
- `contracts/platform_skills.py` 集中声明资料引用 binding，Tool Gateway 显式重导出原名称；binding ID 与 wire Schema 保持，受管源码摘要随实现变更更新。测试夹具可从未登记的父 Skill 开始，并固定实际引用范围/治理期限，正向链不手工补 Skill/Tool 结果或专用 Evidence。

源码和 SHA 见[机器记录](evidence/m3_s4_citation_skill_20261016.json)。没有新依赖、锁改动、公开路由或迁移，head 保持 0043；CLI 默认执行和 SDK Activity/Worker 注册仍待接入，既有 Release/决策/History 不回写。

## 验证结果与边界

新增 **25 项实际本机 HTTP 组合测试**：原文指定行、服务回执与独立成果；完成结果重试；子工具完成后跨实际 Skill 尝试恢复；三个 Skill 提交失败点；五种伪造子回执；幂等采集/不同子结果拒绝；取消；真实两秒治理期限；新准入对旧发布的约束；六类当前权限/环境/父子关联或字节损坏；两类已知非法范围在发送前拒绝；原文缺少请求行时只保留工具事实；Tool 冒充 Skill 拒绝。原文件 Skill 和结果消费者 **74 项软件专项**通过。

测试流经自有临时端口的真实 loopback HTTP 和实际 Gateway、handler、M1 服务、发布器/消费者，不使用 HTTP mock response；SQL、Temporal 原生来源、Registry/IAM/环境和对象存储仍是明确测试替身。**没有证明真实 PostgreSQL/MinIO/Worker、完整 Task、持久独立 Fixture 或三轮评测已完成**，不签阶段门禁。

提取时出现一个工具 binding 的类型收窄错误，以及格式/测试参数命名检查，均在最终回归前修正。首批 24 项 HTTP 测试全通过，随后补充 Tool 冒充 Skill 反例；没有放宽来源、权限、次数、期限或原文一致性规则。最终回归/构建/冻结/资料与安全结果见机器记录。

最终完整后端软件 **2610 passed / 356 deselected**，110.46 秒，0 skip，1 个既有 Starlette 弃用提示；实际 HTTP **107 passed**，41.21 秒，其中新增资料 Skill 25 项、既有资料 Gateway/发布器 82 项。356 项未纳入软件回归，上述 HTTP 项另行运行；原生数据库/e2e 未运行。mypy **711 源文件**、Ruff、**713 文件**格式、OpenAPI/TypeScript 可复现及 S0 **20 源冻结**通过。四包离线构建、**6 个生产模块 wheel 字节**匹配，91 个第三方锁保持；最终资料/安全核验见机器记录。

## 遗留与下一步

下一步接入正式能力 Activity 的默认 Worker 组合和原 Task 成果交付，保留当前来源、原生重试和真实结果复用语义。真实计量/账户价格/费用资产、主备/预算结算、补参/审批/接管/Continue-As-New、三轮评测/发布/浏览器和原生数据库并发约束仍待完成。

没有读取、复制、输出、摘要或修改真实 `.env.m3`/Key，没有启动前端、预览后台、Docker、PostgreSQL 或远程 CI。M3 未完成，24 项最终标准、500/100/30/1 元预算与 S8 单独授权保持。
