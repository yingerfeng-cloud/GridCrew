# M3 S4 Agent 决策契约与候选校验执行记录

日期：2026-10-15；输入提交 `c02087e`。按用户最新决定继续 M3，前端预览和 Docker 复验继续暂缓。本轮实现可审查的软件增量，不签署 S3、S4 或 M3 整体通过。

## 实现文件与行为

- `packages/py/contracts/src/gridcrew_contracts/agent_decisions.py`：AgentDecision v1，包含目标、岗位/Skill、处置建议、最多 8 步计划、8 项缺参、4 项动作、16 项来源引用/事实以及有界依据/未知。上下文摘要绑定租户/Task/身份/用途/逻辑步等完整描述，另保留 Release、输入修订/摘要和运行代际。模型不能携带批准、授权或任务状态字段。
- `packages/py/application/src/gridcrew_application/agent_decisions.py`：先复用有界 JSON/严格结构校验，再核对固定版本和当前读取。必须提供既有原生执行证明；读取前后均核验当前认知步骤和取消。RegistryService、RuntimePolicyService 和 ArtifactService 负责实际授权读取，不接受模型给出的 allowed/verified 布尔值。
- `packages/py/tool_gateway/src/gridcrew_tool_gateway/agent_contracts.py`：为已有文件核验/资料引用 Skill 和文件检查/资料读取 Tool 提供四个真实打包处理器的类型目录；核对部署摘要和输入/输出 Schema。不是新注册版本、Worker 可用性或执行回执证明。
- `packages/py/application/src/gridcrew_application/model_messages.py`：决策消息提供精确上下文摘要、岗位引用、根 Skill 选项及闭包内实际类型 Schema/效果，保留资料为用户数据分区，并补文件字节数。决策 Schema 或能力目录缺失/漂移时拒绝构建，不让模型猜参数类型；整个消息仍受既有大小与后续计数门禁约束。
- `packages/py/application/tests/test_agent_decisions.py`、`tests/fixtures/m3_agent_decisions.py`：新增 68 项专项及显式服务/原生证明替身。

校验逐一核对计划能力与固定闭包、当前可读版本/启用状态、实际部署及处理器所需依赖；所用 Skill 的 Tool/Connector 子依赖也要读取并核对。计划拒绝重复步骤、未知依赖、环、选中 Skill 与计划不一致及计划外动作。采用固定 AutonomyPolicy 的步骤和工具操作上限，服务端治理及处理器效果决定自治和审批要求，模型自报低风险不能覆盖它们。L0 只读、L1 草稿、L3 外写需审批；低于所需自治上限时即便请求审批也不能执行，未开放 L4 自动执行。

参数必须满足打包 Pydantic 输入类型，拒绝未知字段、缺参、隐式类型转换、越界和冲突参数来源。支持从当前输入 JSON 的有界字段路径读取参数，以及从 DAG 祖先步骤的已知输出字段引用参数；后者要求类型 Schema 相同，实际组合参数时再次验证完整输入及输出类型。当前不支持的数组路径或任意动态 Schema 不作兼容推断。缺参必须关联真实步骤、参数和输入 Schema 摘要；补参仍需原 InputRequest/新输入修订，不在此等待。

Artifact 参数和引用只能来自本次固定输入列表，重新读取当前同租户/组织/空间的 active 原件，要求 clean/available 固定版本，核对元数据、大小及实际字节 SHA。原文引用检查精确行范围/原文，JSON 引用检查字段位置和值的类型；`true` 不能冒充 `1`。事实只引用已核对的精确值；模型的自由文字依据始终是建议，不认证其推断或事实真伪。

## 验证结果

决策/消息专项 **93 passed**，其中本轮新增决策用例 **68**。覆盖版本/代际/身份漂移、权限拒绝、取消发生于读取前后、父 Skill 正常但子 Tool 禁用、参数和延迟引用、计划/上限、服务端高风险及伪造引用等。测试通过不表示外部动作完成。

完整后端软件回归 **1832 passed / 265 deselected**，26.48 秒，0 skip；265 项为尚未运行的 integration/e2e 范围，不能算通过。保留一个 Starlette 既有弃用提示。mypy（含 migrations）567 源文件、Ruff 和 569 文件格式检查通过；OpenAPI/TypeScript 重现、S0 20 源冻结、严格基线、安全扫描和差异检查通过。三个第一方包离线 sdist→wheel 成功，四个生产模块的 wheel 字节与源码一致。未新增依赖、修改锁、生成接口或迁移。

失败历史保留：首轮 42 通过/3 失败，原因是测试夹具重绑后身份未刷新、错误的策略摘要在构造时即被拒绝；随后补测试时缺少导入产生 2 个 NameError；类型检查也指出泛型和测试 JSON 字典推断问题。已修正夹具/导入/类型声明后通过，没有放宽生产校验。最终软件日志在 `.tools/m3-agent-decisions-20261015/software.log`，打包核对在同目录 `wheels.json`；源码摘要见[机器记录](evidence/m3_s4_agent_decisions_20261015.json)。

## 遗留问题与下一步

返回值明确是 checked candidate，不是执行许可或 Task 状态。参数组合函数没有工具 I/O，也不能证明传入的先前输出来自真实回执；正式运行必须由受治理 Skill/Tool 回执提供这些输出，并在调用前再次检查权限、预算和审批。当前步骤/工具上限只检查本次计划，Task 已用额度、实际金额、时限与幂等仍由正式执行账本及 Gateway 控制，不能据此重新获得额度。

尚未持久化 AgentRun/决策证据，未消费实际提供方响应记录来批准决策，尚未装配 LangGraph 认知 Activity、Temporal 补参/审批/工具调度和迟到结果应用。对当前输入 Artifact 的精确引用检查不能替代 Tool/Connector 服务端 journal、知识/记忆治理或交付事实核验。本轮服务和原生端口用例使用显式替身，不是 PostgreSQL/真实模型/完整运行证明；M3-09、13—17 仍未最终通过。

下一步接续决策 Evidence 与正式认知 Activity/受治理回执，同时完成精确模型计数器、实际账号及报价证明后再开启真实主备调用。真实 Fixture、三轮评测、发布/激活、恢复、浏览器及 S7 全量仍待完成；S8 另行授权。前端与 Docker 按用户决定暂缓，没有采用替代数据库绕过。未读取或修改 `.env.m3` 或 Key，本轮真实模型请求及费用均为 0，未运行评测、发布、部署或远程 CI。
