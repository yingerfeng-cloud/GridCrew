# M3 S4 模型回执与决策证据执行记录

日期：2026-10-15；输入提交 `e4203ad`。接续 AgentDecision 候选校验，补齐已保存模型响应到决策证据的软件链路。前端预览、Docker 与替代数据库均未启动；本轮不是完整 S3/S4、真实模型或 M3 验收通过。

## 修改文件与行为

- `packages/py/contracts/src/gridcrew_contracts/agent_evidence.py`：追加私有决策证据元数据/引用，区分 `checked_candidate` 与 `invalid`，关联实际调用、回执、输入/响应 Evidence、请求/上下文/代际/输入摘要、候选与校验器摘要。它们不表达批准或 Task 状态。
- `packages/py/persistence/src/gridcrew_persistence/model_observations.py`：提取可回读的 verified observation；仍逐项复核原发送、范围、受控原件字节及协议回执。旧 receipt proof 复用该读取，不改变观察或费用语义。
- `packages/py/model_gateway/src/gridcrew_model_gateway/transport_receipt.py`：候选只从完整、固定实际模型、未迟到的原响应提取；阻止错误 HTTP、截断、原生工具调用、模型漂移及已报告 Token 越界。提取保留内容原始 UTF-8 字节，不修改原回执或声明实际费用；没有供应商 SDK 或新依赖。
- `packages/py/persistence/src/gridcrew_persistence/agent_decision_evidence.py`：实际生产者只接受原请求及持久调用/回执 ID；不接受调用方正文、Release 内容、原生绑定或 validity 布尔值。重新读取并验证原始发送/回执、原执行者当前资格及 execution/evidence 读取权限、当前 Task/Release/Temporal chain、输入原件/完整计数及响应原件，再调用实际 AgentDecisionChecker。
- `packages/py/application/src/gridcrew_application/agent_decisions.py`：能力目录只读，并对类型、实现、效果和工具操作数声明计算摘要，纳入校验器身份。改变操作数等治理含义不能复用旧校验证据身份。
- `migrations/versions/0033_m3_agent_decision_evidence.py`：在既有 Evidence 上追加专用图校验及不可变保护；没有新建任务或发布表。核对同 Task/租户/组织/空间、回执、原输入和响应 Evidence、请求/输入/Release/代际、结果形状及时间。阻止 UPDATE/DELETE 或将其他证据转换为此来源；存在决策历史时拒绝降级。
- `apps/api/src/gridcrew_api/private_evidence.py`、`apps/api/src/gridcrew_api/app.py`：通用证据详情只投影三类私有模型/决策证据的安全事实。隐藏内部对象路径、完整 Token/目标描述、凭据引用和模型原文；损坏的私有元数据返回 unavailable，不回退输出原 JSON。普通 Evidence 详情保持原契约。checksum 仍对应完整私有证据，公开详情是投影，不是完整原件导出。
- `packages/py/application/src/gridcrew_application/artifacts.py`：手工 Evidence 创建拒绝三个保留运行来源，避免调用方伪装来源或落到数据库异常；只能由受控生产者生成。
- `scripts/prepare_m3_preview.py`、`tests/integration/test_m3_registry_migrations.py`：准备入口 head 更新为 0033，新增两个待运行的原生目录/伪造关联反例；没有运行预览或数据库。
- 专项测试：`packages/py/persistence/tests/test_agent_decision_evidence.py`、`packages/py/model_gateway/tests/test_transport_receipt.py`、`apps/api/tests/test_private_model_evidence.py`；共享替身：`tests/fixtures/m3_agent_evidence_store.py`、`tests/fixtures/m3_model_input_store.py`。原 `test_model_input_evidence.py` 的 25 项保留，只提取共用 fixture。

生产者把完整候选原字节与已解析的候选（仅成功校验时）存入受控对象原件，按字节 SHA 寻址并回读验证；Evidence 元数据和 Audit/Outbox 不放模型文本。结构或候选校验失败保留原字节及有界原因，不创建 checked proposal。权限、原生执行或原件证明失败直接拒绝，不以失败事实伪装通过。

证据身份包含原回执/输入/响应、原始候选、校验器代码及能力声明、结果和原因摘要。相同事实复核第一次证据与时间，不覆盖旧记录、不重复模型发送；新校验器或不同校验结果追加独立事实。保存期间再次核验原执行者资格/读取权、当前原生执行及独立采集权限；撤权/取消或存储失败可能留下未引用对象，不产生新的有效数据库事实。原执行者和采集服务必须不同。审计保留实际原主体和采集授权版本，原模型用量、未知费用和 pending 预留不被此步骤改变。

## 验证结果

新增 **47 项软件用例**：33 项生产者组合/反例、9 项候选提取、5 项 API 投影及保留来源拦截。专项组合 **87 passed**。覆盖真实运行的消息构建、输入证据/发送登记、响应解析/观察、持久回执、当前授权策略计算、决策检查和证据生产者；SQL、对象存储、账号/预算资格、准备器、分词和原生证明仍有显式替身。没有对提供方发请求，不能把它当真实模型或真实 PostgreSQL 证据。

最终后端软件全量 **1879 passed / 267 deselected**，27.55 秒，0 skip；保留一个 Starlette 既有弃用提示。267 项 integration/e2e 未运行，包含新增两个原生用例，不算通过。原输入用例提取后专项 25 项仍通过。

mypy（含 migrations）575 源文件、Ruff 及 577 文件格式检查通过；OpenAPI/TypeScript 可重现且字节不变，两锁不变，S0 20 源冻结、严格基线、安全及差异检查通过。五个第一方包离线 sdist→wheel 成功，八个生产模块逐字节核对。0032→0033 离线 SQL 已生成；这没有验证 PostgreSQL 的函数语法、触发器、事务、升级或降级运行行为。

失败保留：首个组合用例因测试夹具重绑租户后沿用旧采集主体而拒绝；修正夹具持有的快照后通过，没有放松生产租户/独立身份要求。类型检查指出测试 JSON/可选 UUID/继承方法名推断问题，已显式定型/分离原生方法。检查也发现协议包不应直接导入未声明的 domain，已改为标准库摘要，正式依赖不增。最终记录不以先前局部失败或一次全量替代最终复验。

日志与打包核对在 `.tools/m3-agent-evidence-20261015/`，源文件摘要见[机器记录](evidence/m3_s4_agent_evidence_20261015.json)。未读取/修改 `.env.m3`、Key 或私有预览配置。真实模型请求、费用均为 0；没有启动 Docker、替代 PostgreSQL、真实对象服务、前端、评测、发布或部署，远程 CI 未运行。

## 遗留问题与下一步

`verified` 表示这份校验事实与原件关联可复核，`checked_candidate` 仍是建议，不是工具许可、审批结果、交付事实或 Task 成功。生产者没有完成 AgentRun/SkillRun、工具回执证明、累计执行额度、记忆治理或 Temporal 结果应用，也不把原 ModelCallReceipt 改写为 completed。当前有效认知步骤/截止时间仍由既有原生证明限制；取消或过期响应可由独立传输观察保留，却不能据此获得新决策应用资格。

下一步接入 Activity 内的有界认知调用和结果引用，再由唯一 Temporal 内核调度补参、审批及实际 Skill/Tool；参数组合仍须使用真实受治理回执并逐次授权。真实模型开放还缺精确完整消息计数器、实际账号/报价证明及固定引用和正式 Gateway 装配。三轮真实评测、发布/激活、恢复、新克隆/空卷、浏览器及 S7 候选仍未完成。24 项最终标准、500/100/30/1 元上限、前端/Docker 暂缓及 S8 另行授权保持，M3 目标继续执行。
