# M3 S4 能力输出记录与前序回读执行记录

日期：2026-10-16；输入提交 `2c059cd`。承接[调用前校验](GridCrew_M3_S4_调用参数与逐次权限校验执行记录.md)，本轮新增结果事实结构、受控回读及真实前序字节的参数物化消费者。前端/预览后台、Docker/PostgreSQL 继续暂缓；没有真实模型请求或费用。

## 修改文件与行为

- 新增 `contracts/capability_results.py`：只保存有界 provenance 的 CapabilityResultDocument，固定原 Skill/Tool、登记/尝试/Task、请求与参数摘要、实际实现/输出 Schema、Artifact 输出引用、原生尝试、主体/采集者、时间及真实子结果引用。拒绝空 UUID、重复/缺失子结果、Tool 冒充 Skill、布尔版本/次数和许可字段；原文不放入 History/结果正文。
- 新增 `persistence/capability_result_models.py`：SkillRunResult/ToolCallResult 两个独立追加结果表，每原生尝试一份结果，分别关联真实 SkillRun/ToolCall 和 SkillAttempt/ToolCallAttempt。七条同租户 FK 覆盖登记、尝试、Task、ArtifactVersion、Evidence、活动关联和采集主体；结果是观测事实，不是 Task 状态或调度器，也不自动挑选某个迟到结果应用到 Task。
- 新增 `0040_m3_capability_results.py`：原准入、具体版本/实现、固定参数摘要、实际可用/clean JSON 输出、Evidence 与链接的插入图；Skill 必须引用本次原 Skill 的真实嵌套 Tool 结果。结果及专用 Evidence 追加不可改，禁止旧 Evidence 改标签冒充结果；deferred constraint trigger 要求结果与专用 Evidence 同事务提交。已有结果历史拒绝降级。没有更新 Task 或 activity_operations 状态，没有回填旧数据。
- 新增 `persistence/capability_outputs.py`：当前 Task execution:operate 和真实待执行步骤核验后，读取原依赖回执指向的具体结果，检查原决策/输入/Release/actor、稳定登记/operation、原生尝试/代际、目录/Schema、请求及重新物化的参数摘要。嵌套 Tool 只作为真实父 Skill 的子结果，不能冒充顶层步骤；父尝试、固定 slot 及原 native 请求必须匹配。
- 结果回读同时检查专用 verified Evidence、原文档 SHA、真实活动 Artifact-Evidence 链、同 Task 范围的活动 Artifact/固定版本、clean/available 状态、大小/媒体类型、实际下载字节 SHA、严格 JSON/类型和规范编码。Skill 输出重新使用两个纯确定性 handler 与已经核验的 Tool 结果计算比较，防止摘要及 Schema 合法的虚假数量或引用混过。存在环、过深/过大的结果图、无记录或不支持的 handler 都拒绝。
- 每个依赖结果读当前 Registry、Evidence、Artifact read/download 权限，并分别受 Release 与 DataScopePolicy 选定权限组约束；异步读取后重查原生来源、数据策略、关联/成果状态及一份最新 IAM snapshot。不能用旧回执或历史可见性替代当前权限。只读校验不追加业务结果、次数、成果或 Outbox，权限拒绝仍保留既有安全审计。
- `persistence/capability_call_checks.py`：可注入上述真实结果读取器，按实际输出完成前序字段的 typed 物化，再次回读比较防止变化；未注入或缺实际事实仍拒绝。没有开放调用者直接传入输出模型的路径。
- `application/artifacts.py`：普通下载行为保持；新增内部 download_bounded，通过现有 S3 有界接口读取运行输出，先检查元数据与当前下载权，再限制对象读取大小。存储不支持有界读取时拒绝，不能回退整块读取。专用结果 Evidence source kind 禁止由通用人工 Evidence 接口创建。没有新增依赖或公开路由。
- 相关软件/原生 catalog 测试准备、显式夹具、ORM 注册及离线预览 head 同步到 0040；没有在本工作区执行预览准备或启动服务。文件与 SHA 见[机器记录](evidence/m3_s4_capability_outputs_20261016.json)。

**本轮实现结果结构与消费者，没有实现结果生产者。** 没有从正式 Gateway 写入任何运行结果、没有实际执行服务回执/发送 fencing、没有接通默认 Worker 执行/交付或真实输出上传。真实父子结果/Artifact/Evidence 行不存在时，这个消费者拒绝；软件夹具不能代替生产者。发送目标/环境和服务端观察证明仍须在受控生产者中落实，不把 Schema/元数据图核验当作真实 Tool/Connector 已执行。

当前前序消费沿用已实现的同一原决策/输入/执行代际约束；M3 正向 Continue-As-New 的跨代际衔接仍待完成。结果表允许保存原尝试的历史事实，不由数据库决定迟到结果可否推进 Task；实际应用仍由 Temporal 控制。

## 验证结果

新增 **68 项软件测试**：54 项结果/回执/字节/范围/原生来源、父子关联、Schema/摘要、Skill 数量与引用重算、权限交集、读取中撤权及规范契约；10 项真实 S3 有界适配器与 ArtifactService 的组合（client 为显式替身），包含超限元数据/对象、损坏、权限拒绝、缺适配器、非法限额、关闭流和禁止无界回退；3 项 ORM/迁移形状与守卫；1 项通用 Evidence 不能冒充运行结果。

专项 **115 passed**，5.03 秒；完整后端软件 **2513 passed / 276 deselected**，81.75 秒，0 skip，1 个既有 Starlette 弃用提示，包含既有实际 SDK/History 回归。新增的 1 项 integration 是两表七条范围 FK、六个启用 trigger 及 deferred Evidence 的 catalog 检查准备；276 项数据库/e2e 均未运行，不视为正式必需门禁通过。

结果专项中的 SQL/历史结果、Registry/权限数据、存储、原生身份和资料服务回执均为显式替身。文件底层输出由软件诊断 File Gateway 校验合成字节，Skill 结果由实际纯 handler 推导；资料回执为明确的合成记录。它们用于验证消费者，**没有真实数据库写入、正式 Gateway 执行或 Connector 服务端回执的结论**，也不是 M3 真实 Fixture/完整 Task 验收。

mypy **674 源文件**、Ruff、**676 文件**格式、OpenAPI/TypeScript 可复现、差异检查及 S0 原 **20 源冻结**通过。contracts/application/persistence 三包离线构建；修改生产模块的 wheel 字节核验见机器记录。完整 `upgrade head --sql` 离线生成成功，head 0040；不证明 PostgreSQL 已解析/执行。依赖锁和 91 个第三方版本不变。

专项构造中修正了测试资料行数、测试 Settings 的必需虚拟参数、S3 stream 的类型、导入及 ORM union 推断；大型补丁曾因上下文不匹配被拒绝且没有写入，重读后精确应用。最初发现原下载路径会整块读取，改为专用有界路径并补充适配器组合测试。Skill 子回执不一致时的 ValueError 已统一为受控拒绝，未放宽生产校验。最终日志保存在忽略目录 `.tools/m3-capability-outputs-20261016/`，完整校验/资料/安全检查结果及摘要见机器记录。

## 遗留与下一步

接入受控 Skill/Tool 执行生产者：真实准入/逐次权限、目标/环境、持久发送/unknown 对账、实际服务回执、M1 输出上传和结果/Evidence/链接/Audit/Outbox 原子发布；再接入默认 Worker 和原 Task 成果交付。当前消费者是前置实现，不能用手动补行或静态模型结果完成验收。

真实账户/价格/完整聊天计量/费用资产、主备/修复/预算结算、正向补参/审批/接管/Continue-As-New、真实三轮/发布/浏览器及原生数据库仍待完成。未读取、复制、输出、摘要或修改真实 `.env.m3`/Key；没有启动前端、预览后台、Docker 或 PostgreSQL；真实模型调用/费用和远程 CI 均为 0/未运行。M3 未完成，24 项验收、500/100/30/1 元预算和 S8 另行授权保持。
