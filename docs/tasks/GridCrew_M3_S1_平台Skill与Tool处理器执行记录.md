# M3 S1 平台 Skill 与 Tool 处理器执行记录

日期：2026-10-13；承接 `1ea5f28`。已实现文件核验和资料引用的真实处理器、对应 Tool 及注册依赖。完整 S1/S2、候选/界面和 S3—S7 仍待后续实现；本轮不是正式 Task/评测或 M3 验收通过。

## 本轮结果

部署目录新增两个 Tool（Artifact 文件检查、受控资料读取）和两个 Skill（文件核验、资料引用），摘要来自实际已安装源文件，输入/输出 Schema 来自实际 Pydantic 契约。注册 Skill 必须声明其真实 Tool，资料 Tool 必须声明真实 Connector；创建及后续闭包解析都重验必需依赖，不能用空依赖把需要外部能力的处理器注册为完整版本。

Skill 是实际确定性处理函数，只通过服务端绑定的 Tool 端口读取资料，没有网络/文件 I/O、关键词岗位路由、模型自评或 Task 状态机。文件核验检查原 Artifact 版本、摘要、大小、媒体类型和编码/JSON，并返回有明确来源的结果。资料引用再次核对真实字节摘要，从指定行提取原文，保留版本/服务/回执/时间；越界、空引用、超长引用或坏回执失败，不截断或编造证据。

诊断 Gateway 组合当前 SQL Registry/IAM、环境与原 ArtifactService。每个 Skill/Tool/Connector 诊断动作重新授权，核对实际绑定、主体、参数摘要、完整依赖及服务端绑定的精确 Tool 版本；用户 Skill 参数不能替换执行主体或已锁 Tool。Artifact 的 read/download 权限和实际源字节校验沿用现有服务。资料 Tool 再经既有只读 Connector Gateway，而非 Skill 直接网络访问。

真实原生测试用注册 API 保存实际 Connector/Tool/Skill/环境版本，当前 SQL 授权驱动执行。文件读取来自独占真实临时文件（原 M2 合成输入字节），资料读取来自独立实际 HTTP 服务。二者结果由原字节/摘要及服务请求独立核对；拒绝诊断权限零 I/O，原文件损坏不能返回 verified。

这仍是 registry_diagnostic 组合：正式/evaluation SkillRun/ToolCall 账本、预算、风险/审批、取消/恢复、Temporal 调度和成果/Evidence 持久化属于 S4。File fixture 是真实文件支持的对象存储测试端口，不是 S3 兼容或灾备证明；正向认证主体仍为 fixture subject，不能当作原生 OIDC/浏览器证明。生产 API 的能力测试/发布继续明确未就绪。

## 修改文件

- 新 contracts/application `platform_skills.py`，新 tool_gateway `platform_tools.py`；实际读工具、绑定目录和诊断 Skill 执行组合。
- 新 API 组合 `registry_diagnostic_authority.py`；`registry_catalog.py`、Registry 创建及 DependencyResolver 的必需依赖保护。
- Skill 软件测试、闭包反例、真实注册/SQL权限/文件/HTTP处理器测试；既有 HTTP fixture 移到单一共享测试模块。
- 本记录、[机器证据](evidence/m3_s1_platform_handlers_20261013.json)、索引与实施计划。

没有新包/外部依赖/迁移/API 路径，两锁、S0原件及精确内部锁增量、M2 accepted 标签、原 Workflow/Activity 注册与生成契约保持。

## 验证和真实失败

最终完整软件 **1110 passed、238 integration/e2e deselected、0 skip、1 原有 Starlette 弃用 warning，20.88 秒**。共享实际 HTTP 协议检查 **30 passed、0 skip、2.18 秒**。最终原生数据库/ASGI/M1/M2/处理器回归 **92 passed、0 skip、0 warning，31.60 秒**，外层精确资源库存一致、退出码 **0**。

新增原生场景覆盖已注册处理器执行真实文件/HTTP、当前 Skill test 权限拒绝零 I/O、实际原件损坏拒绝、缺少必需 Tool 的注册拒绝。软件场景验证回执/源字节/行范围/引用上限和闭包要求。全仓 mypy 408 源文件、Ruff/格式、严格产品/原型/Word/归档基线、S0保护、密钥扫描及生成契约复现通过；未改前端，不重复未变 UI 的业务验收。

首轮92项通过但默认 `bridge` 网络ID变化导致外层退出1，原件保留、原因未证实。共享测试服务最初被两种模块名导入，mypy拒绝；迁到单一测试模块后漏了 UUID 导入，实际协议复验 **18 failed/12 passed**，补齐后30项通过，最终92项及资源一致。中间类型/格式和一次补丁定位错误已修复，未改业务规则来接受失败。

只清理完整ID/标签确认的专属容器/网络，既有用户资源保持；不以本轮替代 S7 的新克隆/完整资源合取。原私有 Key 文件未读取、复制、散列或提交，没有实际模型/客户工具调用、评测、发布或部署，本轮模型费用0；无 Git remote，远程CI未运行。

## 遗留与下一步

接续候选完整闭包构建、独立隔离身份/空间与三岗位/八步界面。S3实现真实主备/预算/回执，S4将当前处理器纳入正式受治理执行并补足真实来源/成果/Evidence/故障语义，S5完整三轮及发布，S6/S7原生身份、历史/恢复、新克隆/空卷/资源合取。24项标准、CNY500/100/30/1元和S8另行授权保持。
