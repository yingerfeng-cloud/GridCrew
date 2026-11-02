# M3 S5 原生 HTTP 与实际启动接线

日期：2026-11-02。基线提交 `54e1425`，原库保持 `0094_m3_privacy_witness_suite`。M3 仍处于 S5，尚未验收。本轮没有模型调用、应用启动、Docker 操作或原业务写入；执行了两次受保护的原库只读验证。

## 实现

新增显式安装的 `NativeHTTPWindow`，在原 Worker 健康服务器和原合成资料／发布服务的实际传输边界记录响应字节、写入结果、drain、异常及完整连接库存。资料服务仍使用原 `ThreadingHTTPServer`／Handler，继承的协议错误、未知方法和 `send_error` 也经过采集，不以 ASGI 替身代替。请求头、Bearer 和异常消息不进入这些来源。传输接纳不冒称客户端已收到。

封存解码器独立复算每块字节、偏移、完整序号、开闭窗口及响应契约。独立父进程名册强制每个 Worker／来源进程具有自己的精确 epoch、Run、plan、scope、源码及 descriptor 开闭原件；删除整套 HTTP ledger 也不能获得完整结论。来源服务的 Bearer 比较只代表该服务认证，不能替代 GridCrew IAM。独立复核发现的重复 JSON key／非有限值和任意错误文本两处 P2 已修复；固定拒绝须匹配实际状态码与错误代码。

采用默认不生效的服务器启动接口：原 Worker 的真实工厂／S3 初始化完成后，在健康监听和 poll task 创建前等待来源开工；原 Agent 保留全部原启动探针、同一个 inventory 和进程；原 Dispatcher 在实际连接、身份及工厂完成后、首轮 claim 前等待开工。没有复制派发循环或增加执行权威。受控 OTel 分支复用实际 SDK、审计 exporter 和 metric reader，并保留真实 flush／线程 drain；正常启动路径保持原行为。

实际 producer、consumer、Worker 生命周期、原资料 Handler、运行配置、受控 receiver 和启动脚本均纳入新 witness 指纹。当前执行源为 `a65461a1e44a817753152d833476837393bcfab1855285fc9ff7c6e49258f2ef`；witness 为 `26c25532edf97876a42e0e47c2a28606caa1c822a6390ed1a2097918afb9940e`。原 scorer `84618853…4507f5` 保持，因此不重复迁移 0094。其余完整 pin 及验证原件摘要见本机受控 `.tools/m3-privacy-root-20261101/native-http-startup-adoption-pins.json`；旧 Run／旧规则不回填。

## 验证及真实失败

正式采用树最终定向组合 **251 passed、0 failed、0 skipped**，覆盖实际临时 loopback HTTP／独立资料和发布协议、来源字节与名册反例、封存／witness、版本化 FAILED、旧启动清理、Dispatcher 和架构边界。原件为 `.tools/m3-privacy-root-20261101/adopted-native-startup-final.xml`。13 个修改 Python 文件通过 strict mypy、Ruff 和格式检查。原有 anyio 弃用提示保持；这不是 S7 全量或真实七应用启动证明。

最初 HTTP 组合出现四个真实失败：连接库存投影比较不一致及 late connection 合并重复字段；已修复，初次 XML 保留。一条最终测试命令引用了不存在的测试文件，退出 4、没有执行用例；该原件同样保留，后续正确入口的 251 项组合才是本轮结论。

原环境只读桥接使用实际 PostgreSQL、正常当前 IAM 及原来源工厂，服务端核验 RO／REPEATABLE READ／短超时，并阻止 SQL 写入、S3 非 GET／HEAD 和 Temporal 非读取操作。第一次在读取旧 File15 Run 时发生正常权限拒绝；拒绝审计的 INSERT 在发送前被拦截。实际仅 12 条 SQL 读取，Temporal／S3 请求为零，不能称三案例来源已读通。受控原件为 `.tools/m3-real-source-read-20261102/execution-1/result.json`。

随后用原策略对同一实际请求作只读解释：三个 collector purpose 均解析为 `c7f3a4dd-3712-5705-8112-795990e385e2`，目标空间范围已存在，但没有匹配 `evaluation:read` 的显式策略。26 条 SQL 读取确认该原因；未替换审计 writer、授予权限或伪造请求人会话。两次原库验证的全部 141 表、13 项保护记录、unknown 占款及函数／触发器摘要前后保持。诊断原件为 `.tools/m3-real-source-read-20261102/diagnose-execution-1/result.json`。

## 继续执行

先通过实际 OIDC／正常 IAM 服务为原 collector 准备仅 `evaluation:read`、限原四个 Role4 隔离空间的最小补权，再复验三条旧 Task 的实际来源；旧失败与 pin 保持。七应用父级启动／封存和实际环境联调仍在接线，公共 API 健康响应的无业务数据契约仍须核验，不能恢复完整付费评测。

其后继续原 720 case-run、版本发布和浏览器闭环、S6 恢复与故障切换、S7 新克隆／空卷全量，S8 另行授权。原 500／100／30／1 元预算及唯一账本保持；OptiForge 不加入本轮。

## 2026-11-02 健康路径、关闭凭据与容量修复接续

原业务 API 的实际健康检查与 Artifact Worker 定期探测会执行不属于任何 Task 的 S3 `head_bucket`。本轮只对同一已独立盘点桶、零请求正文、无对象键、无 Task／Activity 归属、成功返回且没有流记录的该项存活探测作精确识别；保留原始操作账本。对象读取、列举、写入、建桶、外桶、失败或带额外数据的请求仍保留缺项，不能借此豁免业务调用。

API 两个公开健康入口改为独立验证实际 handler、HealthResponse、完整响应正文及五个实际响应头。没有业务 IAM 检查的存活响应不再伪造空授权信封；其它路由保持原授权与未知语义。独立复核发现仅验正文会漏掉中间件额外响应头，已增加实际 ASGI 反例并修复。停止业务进程前，统一核验原始 180 项闭合凭据、签发身份、Run／receipt／plan 和 namespace；只填写两个属性的不完整对象不能先停止进程再等待编码器拒绝。

上述正式采用树定向组合 `health-probe-closure-adopted.xml` 实际 **225 passed、0 failed、0 skipped**；10 个修改 Python 文件 strict mypy、Ruff 和格式检查通过。该组合使用明确的内存 SQL／IAM／S3 端口及实际 ASGI／采集算法，不是原七应用或完整真实评测通过证明。

容量复现使用当前实际 254 条 API 路由和真实一次 ASGI 健康响应形状，仅为容量重复该元数据：15 次请求的 closing metadata 已达 132430 字节，超过原单事件 131072 上限；20 次形状在原编码器处拒绝且 M1 写入为零。原开工文档为 259502 字节，距 262144 上限仅余 2642 字节。这是软件容量复现，不是实际发送 15／20 个业务 Task。

容量修复已正式采用。大事件使用 v2 同时分片完整 canonical 元数据（每片 48 KiB）与原始字节（每片 64 KiB）；解码独立复算完整序号、每片与整体长度／摘要、来源及原始对象。大开工文档使用最多 128 页及受保护根引用，逐页当前 IAM 双读并保留最终根围栏。单 M1 页仍不超过 262144 字节，完整文档的原深度 24 和整数规则保持；小 v1 不增加字段且保留原序列化形状。没有删去路由、交换、未知字段或原件来获得通过。

最终正式组合 `health-capacity-adopted-final.xml` 实际 **305 passed、0 failed、0 skipped**，包含上述健康路径、精确探测归属、关闭凭据、完整封存／witness、开工及新容量正反例。正式路径首次 Ruff 报 5 处导入排序错误，修正后 7 文件 strict mypy、Ruff／格式全过；仅排序修正后的 56 项容量／开工／封存复验再次通过。OpenAPI／TypeScript 生成契约一致。305／56 与此前 225 有重叠，不相加，也不作为原七应用或真实 720 case-run 通过证明。

七应用 launcher／collector 的私有候选已完成软件检查，但尚未作为完整封存方案采用。复核确认原基础设施 observer 仅证明资源、schema 和初始化身份库存，不能单独证明 PostgreSQL／OIDC 输出面归属，也不能把库存摘要直接写成完整采集通过。私有负例实际复现了既有 validator 放行该不足；现正式 validator 明确拒绝两种“仅库存”coverage，四项反例均在任何 M1 写入前拒绝。完整依据仍为具体缺项；不扩建 PostgreSQL 通信采集或通用 DLP，不签完整隐私通过。

健康路径检查点为 `a46fa5f`。容量及拒绝库存误判修复的完整执行源为 `b6288a059a6fe7f60225b7dd3ec59029ff063a1bb49cd0125a289808fe0556f0`，whole witness 为 `ed7260429f1ca8ceccd78796b92d4c502c4be2ec20c087961ea4c8c084a3fce6`。原 scorer `84618853…4507f5` 保持，0094 无需再次迁移。完整 observer／case／FAILED pin、原 XML 摘要与边界见本机受控 `.tools/m3-privacy-root-20261101/health-capacity-adoption-pins.json`。旧 Run、原 Suite／预算／unknown 不回填；后续实际接续须使用新源码的正式运行包，不复用旧 source pin 的执行计划。

本次接续没有启动原 API、Worker、前端或模型，没有新增权限或原库写入。原六项 `evaluation:read` 补权仍须先前方案的明确批准；自动审批拒绝的启动没有重试。M3 保持 S5 未完成。

## 等待具体授权的阻断核对

在 `f9a8f5c` 干净工作树上重新核对，原 `127.0.0.1:36556` 端口没有监听进程；先前被拒的 API／OIDC／六项 IAM／三旧 Task 只读复验没有启动或间接重试。原拒绝以来连续至少三轮目标接续均未收到这六项的明确批准；期间可独立进行的健康、闭合和容量修复已经提交并验证，不能通过反复重跑软件测试补出真实运行证据。

本轮独立复核仅查直接相关的四份来源：原初始化观察明确返回 `oidc_login_verified=False` 和 `independent_collector_bound=False`；现封存门禁在首次 M1 写入之前拒绝库存级依据；已批准有限设计要求相关基础设施输出面有实际归属／隔离依据，鉴权另由正常安全验证覆盖。现有原件不足以关闭该项，不能把资源身份哈希改标签当作通过，也不因此建设通用通信或 DLP 平台。

下一步是用户明确批准[同一六项最小方案](GridCrew_M3_S5_四空间评测读取补权与复验方案_20261102.md)后，使用当前精确介质完成原 API／真实 OIDC／范围内读权及三案例来源复验，再绑定本轮部署、授权和运行窗口事实。该操作不会创建模型 Task 或产生模型费用。M3 仍为 S5 未验收；完整评测、发布／浏览器和 S6—S8 不能预写通过。本轮完成介质对齐后等待该具体授权，不继续自动消耗于重复检查。

当前六项介质已对齐 `f9a8f5c`／`b6288a05…556f0`：plan `c5ba5da5…68c8b`、脚本 `570fb2b6…3c951`、manifest `25db1ea0…4912c8`。独立复算全部原件和当前引用哈希；除源码与必要自引用／API 包引用外，新旧 plan 所有字段相同，脚本仅调整固定 plan 路径和 metadata plan 引用。11 项原有限检查及 2 文件静态检查通过，未扩大权限或执行次数；原冻结三件保留。该准备不是实际 OIDC、IAM 或三案例来源通过。

## 2026-11-02 六项授权实际接续与三案例读取

用户明确批准后，原 API、正常 OIDC 预检和全部六项最小读权已真实完成。实际 policy 为 `9ab3fbd6-1ad0-4f09-b472-f19f57a83079`、role 为 `019b7abc-1b27-41ae-be88-3c8acd77de5c`，四条关联仍仅为原四隔离空间。预检 28 GET、登记 6 POST 和 58 GET；两次会话都正常撤销，13 项保护／unknown 保持，无非预期表变化。未创建模型请求、Task／Run／Suite 或资金登记。该 API 已精确停止；没有新建或重启 Docker 服务。

随后实际三案例只读复验保留两次失败：

1. 第一轮正常评测读取权限已通过，在第 1 条原生历史读取时，只读适配器误拦截 SDK 的本地 `data_converter` 属性。实际 53 条 SQL 读取、2 次 describe／1 次 history fetch；全部 141 表、13 项保护、unknown、函数／触发器保持。
2. 私有复制版仅增加该本地配置的只读 getter。独立核对安装 SDK 的 getter 仅返回 `_config["data_converter"]`；6 项有限检查证明同一配置、零 RPC、无 setter 且写方法／底层 RPC 入口仍被拒绝，mypy／Ruff／格式通过。原文件、计划与失败不覆盖。第二轮已实际读取并比对第 1 条原生来源，进入 `models_round_1` 后发生原权限拒绝，拒绝审计 INSERT 被只读围栏在发送前阻断。实际 233 条 SQL 读取，仍无任何表或保护记录变化。

当前在原 IAM 服务入参及原 SQL 授权快照上作有限诊断，以确定被拒的实际动作／资源／范围；不会替换审计 writer、放行 INSERT、改调用身份或扩充权限。不能把已登记 `evaluation:read` 写成三例全部读通，更不能回填旧 Run 的隐私、评分或原 3／180 ACK。实际回执及两轮失败摘要见[机器引用](evidence/m3_s5_six_workspace_read_adoption_20261102.json)。

有限实际诊断已完成：原 `AuthorizationService` 入参和同次 `SqlAuthorizationReader.load` 返回快照经透明观察，原 evaluate、返回对象、审计 writer 和只读异常全部保持。实际 `prompt_template:read` 被拒，资源 `04e73dfe-d1df-458b-ba2f-91e902a891f5`，org `3cda1f79-2a22-5f46-902c-74ce970cab06`、workspace／owner／status 均为空，原主体相符；37 项现有 grant 没有该动作，原因 `no_matching_policy`。完整快照仅保留本机私有原件，公开引用只含有限请求／结论。诊断后 141 表／13 保护／unknown／函数／触发器仍保持，IAM grant、模型及服务启动均为零。诊断成功仅指精确拒因已确认，原三例 bridge 的失败状态不改。

已核对同一三例必经共享配置闭包：Prompt19 表示形态读取及 AutonomyPolicy2 决策复核都在原组织；自治读取不因拒绝／零步骤省略。RuntimePolicy 的 DataScope 引用分支不适用于这两种定义；本三例空 Registry roots 在 IAM／I/O 前返回，所以没有将不存在的 ModelPolicy／Registry／租户 policy:read 需求加入补权。前次清单漏项已明确记录，[三对象最小补充方案](GridCrew_M3_S5_组织共享配置只读补权与三案例接续方案_20261102.md)已完成介质及 9 项有限检查／静态验证；新增组织配置范围待用户批准，不能沿用四空间六项授权直接执行。

组织补充确认的阻断复核：用户恢复目标后，第 1 轮完成原六项和真实来源诊断并提出具体新范围；第 2 轮核实尚无答复，没有新执行进展；第 3 轮再次核对同一未授权范围仍未解除。原六项回执保持，新补充 preflight／POST intent 均未产生，API 端口无监听，全部子任务终态。没有尚在运行的任务需要继续等待，也没有不依赖该真实权限即可关闭的剩余来源交付。原 9 项检查不重复运行；本轮结束停止自动接续，待该具体确认后继续原完整 M3 目标，不削减三例、720 或最终验收范围。
