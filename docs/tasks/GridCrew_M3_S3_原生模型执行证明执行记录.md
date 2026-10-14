# M3 S3 原生模型执行证明执行记录

日期：2026-10-14；输入提交 `ba9263c`。按 M3 实施授权补齐模型发送前的原生执行证明。Docker 复验继续暂缓，本批没有 Docker、PostgreSQL 或替代数据库运行，没有模型请求、费用、客户系统操作或正式评测。独立 Temporal SDK 测试服务实际运行，范围仅为技术探针，不是正式 GridCrew Task 验收。

## 修改

新增四个包内的 `model_execution.py`，分别提供内部引用契约、原生验证端口、SQL 绑定适配和 Temporal SDK 实现；新增 SQL/SDK 反例与真实 SDK 探针测试。完整修改清单见[机器记录](evidence/m3_s3_native_model_proof_20261014.json)。没有新依赖、锁变更、迁移、公共 API 或前端修改。

`SqlTaskExecutionProof` 从实际 Task、WorkflowExecutionChain 和精确 WorkflowExecutionRun 加载范围、代际、固定 Run ID、Workflow/队列/Build。任务身份、范围、Release、时限、当前代际、Run 关闭状态或 Build 不匹配即拒绝；数据库关系匹配后仍强制调用原生验证器。它不读取执行投影来授予权限，不设置 Task 状态。

`TemporalModelExecutionVerifier` 只接受当前真实 SDK 的远程认知 Activity 上下文，检查专属 Activity/队列、Namespace、Workflow/Run/Type、非本地执行、实际第 1—2 次尝试、90/180/10 秒 Activity 超时/心跳上限、取消和 Worker 停止标记。客户端固定 Run ID，不追随最新 Run。随后查询内部 `model_admission_v1`，核对显式 `model_step` 阶段、完整 ModelCallInputs、Activity ID、Build 与取消标记；Query 要求原生 Run 仍开放。再读取原生 Describe，核对运行状态和该 Activity 的实际 started attempt、非暂停/非取消等待状态，最后复查当前取消/停止与时限。

Query/Describe 分别至多 2 秒，总核验至多 5 秒，无内部重试或缓存。超时、RPC/查询失败和格式不合法均拒绝，错误只包含受控原因，不暴露原始输入或原生错误内容。此证明在 register/claim/send/retry 各阶段重新执行；迟到回执仍由既有独立观察路径处理，不因 Task 取消而抹去收费事实。

原生 Describe 再确认重试上限与当前 attempt；若 SDK 没有返回 retry policy，也必须从该原生记录取得明确上限。新的内部认知 Activity 名称/队列与查询契约没有注册到生产 Worker，旧 M2 Workflow 与 Registry 摘要源均未改。现有 M2 Workflow 没有此查询时会被拒绝，不通过数据库事实假定认知执行就绪。输入外发、实际目标/价格/凭据、回执观察三项证明，以及 Gateway/预算/Activity 的完整组合仍待实现；本类未接入模型发送器。跨代际旧请求会拒绝，已完成回执的跨 Run 复用与实际恢复还须在后续运行组合验证。

## 实际验证和失败修复

40 项专项使用明确 SQL/SDK doubles，覆盖每阶段重新证明、错误范围/代际/Build/关闭 Run、缺少 Activity、队列/类型不符、旧 attempt、输入改变、取消/停止、暂停、未知查询、超时和错误脱敏；另将真实 SQL 执行证明适配接入既有 ModelCallAuthority 的软件组合，确认拒绝时不会到达外发/目标校验。它们不是实际数据库权限证据。

另有 **1 项实际 SDK 技术探针**，使用独立测试服务与真实 Workflow/Activity，验证 5 次 Workflow 执行、6 次 Activity attempt：当前请求验证成功、原生查询输入变化被拒绝、没有准入查询的 Workflow 被拒绝、原生 retry 的两个 attempt 分别验证、实际取消信号到达后证明拒绝并最终读取 `CANCELED`。成功历史通过 Replayer，Activity 观察次数没有增加。探针没有正式 Task/预算/Artifact、模型/HTTP请求或业务成果，不能签 S3 完整通过。

首次实际探针在取消观察处超时：测试 Activity 等待取消时未持续 heartbeat，SDK 无法及时收到服务端取消通知。补齐有界 heartbeat 后发现探针吞掉取消异常并正常返回，原生 Workflow 未按取消结束。探针现改为记录拒绝后继续向 Temporal 传递取消，最终明确核对原生 `CANCELED`，全部断言通过。两次失败日志保留为 `.tools/m3-s3-native-model-proof-20261014/native-sdk.first-failure.log` 和 `native-sdk.second-failure.log`。新测试初期的 async Path/返回类型及导入格式问题已修复。记录生成脚本初次使用系统 Python 的 zip 参数不兼容，已改用工程锁定 Python 重建记录。 强化重试配置检查时，全量回归曾出现 1 failed / 1379 passed；进一步元数据探针实际观察到 SDK `Activity.Info.retry_policy=None`。现改为由原生 Describe 的 `maximum_attempts` 确认 1—2 次上限，字段为 0/未知仍拒绝；SDK 字段存在且超限也拒绝，不将空值当作默认合规。该失败和定位日志保存在 `backend.policy-observation-failure.log`、`native-sdk.policy-observation.log`。

全量后端软件回归、专项、SDK 探针、mypy/Ruff、冻结/严格基线、安全扫描和契约重现结果见机器记录。最终全量回归包含加强的原生取消终态、缺失准入查询与超时/重试上限检查。四个 Python 包的离线 sdist → wheel 实际构建通过，逐字节确认新模块已打入各自 wheel。前端未改，本批不重复运行前端测试。日志位于 `.tools/m3-s3-native-model-proof-20261014/`，不入 Git。

## 遗留与下一步

没有实际 PostgreSQL Task/执行链与原生 Activity 的联合验收，也没有正式模型或费用实证。API/Worker 运行组合、受控输入外发、目标/价格/凭据、实际回执/结算、有界模型发送、Agent/Skill 执行、评测及发布闭环均继续待完成。

继续实现剩余必需证明与实际 Gateway/认知 Activity 组合；当前界面的“运行未开始”状态保持。用户的 Docker 暂缓、500/100/30/1 元额度、完整三轮与 24 项最终门禁、S8 另行授权均保持。S3 与 M3 整体未通过。
