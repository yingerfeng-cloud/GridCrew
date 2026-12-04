# GridCrew 测试与 M1 验收

## 快速回归

```bash
python scripts/gridcrew.py test
python scripts/gridcrew.py check
```

单元与架构测试不连接真实基础设施；Temporal Workflow 测试使用官方 Test Environment，验证失败重试历史与 Replay 确定性。

## 前端

```bash
pnpm -r test
pnpm -r typecheck
pnpm -r build
GRIDCREW_PLAYWRIGHT_CHANNEL=chrome pnpm test:e2e  # 可复用本机 Chrome
```

Vitest 覆盖加载、失败、空状态和成功结果；Playwright 必须访问真实 Web/API/Temporal 链路，禁止用页面路由 Mock 代替验收。

## 真实集成

启动完整环境后执行：

```bash
export GRIDCREW_DATABASE_URL='postgresql+asyncpg://gridcrew:<local-password>@127.0.0.1:5432/gridcrew'
export GRIDCREW_INTEGRATION_API_URL='http://127.0.0.1:8000'
uv run pytest -m integration
python scripts/verify_worker_recovery.py --env-file .env
```

集成层覆盖迁移升级/降级/再升级、API → Temporal → 跨 Worker → PostgreSQL/S3、Activity 重试、Workflow ID 幂等，以及 Tool Worker 停止后恢复。缺少显式环境变量时集成测试会跳过，避免普通测试误连环境。

## M1 最终验收

必须使用全新克隆和专属 Compose project。环境生成器只写入 git 忽略文件，随机生成本次凭据，并拒绝覆盖已有文件：

```bash
python scripts/generate_m1_verification_env.py \
  --output .env.m1-verify \
  --project-name gridcrew-m1-acceptance \
  --postgres-port 15432
export GRIDCREW_ENV_FILE="$PWD/.env.m1-verify"
python scripts/gridcrew.py bootstrap
pnpm --filter @gridcrew/web exec playwright install chromium
python scripts/gridcrew.py up
python scripts/gridcrew.py verify-m1
```

验收入口先检查完整服务、迁移和全量 `check`，再引导受控身份/租户 fixture，执行全部真实 integration、认证 M0 Smoke、Worker 恢复及三个浏览器闭环。之后它短暂停写源环境，将 PostgreSQL、Keycloak 与 S3 恢复到独立空项目，运行恢复后浏览器验收，删除目标项目及其卷并恢复源服务。任何 pytest skip、Playwright skip、依赖缺失或清理/恢复失败均以非零退出；敏感 dump 只在临时目录存在，最终仅保留无凭据回执。

## M2 S6 执行指标与本地告警增量

补参/补偿/隔离接续：`test_m2_trace_delivery.py` 在真实八轮原Task读取waiting_input、在原撤权Failed任务采集失败告警；`test_m2_task_compensation.py` 配真实OTLP时新建专属UUID空库/namespace，核验真实Activity retry、待补偿、Update结果未知与原任务恢复后的清除。普通S5模式不改变；最早年龄是创建年龄，不是进入unknown的时间。新增 `test_m2_dispatch_quarantine_observation.py` 使用真实Server身份冲突，通过原正式递送重试进入隔离，不直接写状态；关闭probe后仍隔离，不能称业务Task已运行。三文件完整组合需零skip，结果/首次失败/原Task保留见[补偿观测引用](../tasks/evidence/m2_s6_compensation_observation_references.json)；它不是History归档、灾备或S6整体验收。

`workers/dispatcher/tests/test_observation.py` 是软件边界双替身，不是业务交付证据。新增 SQL reader 使用只读重复读与有界样本；Task Query 只增加最高已发起投影序号。`test_m2_trace_delivery.py` 五条真实路径新增 actual pending age、原Agent停止/恢复、等待阶段、Schedule真实名义迟发/overlap、native close 未对账与对账清除的 Collector 核验，严格按当前 SDK process resource 关联，防另一实例零值假阳性。真实pending等待原记录超过60秒，不回填创建时间。五项零跳过通过（108.62秒）。

原隔离入口仍为 `verify_m2_s5_existing_project.py --project gridcrew-m1-m2s3 --database-name gridcrew_test_s4_regression_20260927`，配原 OTLP/Collector/Jaeger endpoint；用 `PYTEST_ADDOPTS=-rP` 输出已通过测试的有限运行引用，不输出完整指标或业务正文。首次误传 `-k` 被入口参数校验拒绝、无执行；需选择软件/诊断用例时通过 pytest 环境参数，但阶段组合必须完整且零skip。新增 `test_m2_dispatcher_observation.py` 在专属空 UUID 库与唯一 namespace 中核验服务端真实 READ ONLY、产品进程指标和 SIGTERM；不创建Task或把空范围Gauge当交付。当前结果见[执行观测手册](../runbooks/M2_EXECUTION_OBSERVATION.md)与实施计划，剩余告警/fatal/灾备不得被这些子结果替代。

## 门禁对应关系

- `frontend`：格式、Lint、类型、Vitest、构建；
- `python`：Ruff、mypy、pytest、Workflow Replay；
- `architecture`：Python/TS 依赖边界与 Compose 安全基线；
- `contracts`：OpenAPI 与生成 TS 漂移；
- `integration-smoke`：使用 `verify-m1` 验证真实基础设施、迁移、身份、文件/事件、浏览器、Worker 恢复与隔离恢复；
- `security-and-license`：Secret 与第三方许可证。

## M2 S5 既有隔离项目复验补记

`scripts/verify_m2_s5_existing_project.py --project gridcrew-m1-m2s3 --database-name gridcrew_test_s4_regression_20260927 <tests/integration 文件...>` 只复用已核验的四个健康、未暂停回环服务和非空测试库；不创建/删除服务或卷，凭据不输出/落盘，0 skip 门禁必须保留。Worker 故障只结束用例自己创建的进程，DB/S3 暂停须精确项目/端口核验并 finally 恢复。

`test_m2_projection_order.py` 的两代 Run 是 SQL 边界 fixture，不代表真实 Continue-As-New；`test_m2_s5_legacy_replay.py` 只读复验该保留环境的升级前 History，不能代替 S6 脱敏归档/跨 build 或 S7 全新克隆空卷。历史 fixture 专项恢复工具只处理实施计划固定记录的四个 Run，通过 live 恢复命令完成，不直接改执行状态。详细阶段证据见 [M2 实施计划](../tasks/GridCrew_M2_实施计划.md)。

## M2 S6 历史兼容子门禁

`tests/test_m2_history_archive.py` 是非集成的必需门禁，读取四类真实合成 fixture 归档，解码隐私检查、SHA/事件/范围核验及全部父子 History 严格离线 Replay；没有服务依赖，缺样本失败。实际旧代码跨构建由 `test_m2_worker_upgrade.py` 验证；`test_m2_continue_as_new.py` 的 8/16 轮续跑及 `8-True` 原生轮询故障验证保持冻结阈值，无 Worker 新 Run 不推定 build/终态。仅实际采集时使用专属导出变量，正常门禁不覆盖样本。详见 [History 手册](../runbooks/M2_HISTORY_REPLAY.md)。

`scripts/verify_m2_s6_owned_waiting_resume.py` 仅处理本计划第 13 节五个确切失败 fixture，在唯一保留测试库核验 first Run/代际、真实 OIDC 补参/审批、原任务续跑/成果字节/native Replay；不是通用重置工具，也不作为全新环境验收入口。无 SQL 执行状态改写、删除或新建替代 Task。

## M2 S6 Worker 健康与退出子门禁

`test_m2_worker_health.py` 必需真实 Temporal/PG/S3 与 Collector，缺配置失败不 skip。三个真实入口、新自有 namespace、原生失败重试/hash/Replay、正常 SIGTERM/ready 1→0、在途 Activity drain、三类真实初始化失败和有效同伴清理分别核验。辅助 Workflow 仅 SDK 生命周期探针，不制造 GridCrew Task/投影/终态。单元 health/server/protobuf 与启动资源 mock 仅验证软件边界，不当作真实执行或 Collector 证据。专用观测服务与命令见 [Worker 健康手册](../runbooks/M2_WORKER_HEALTH.md)；不暂停四个保留服务，不消费 default 回归任务，不证明协调恢复或 S7 全新环境验收。

2026-09-29退出故障修正仅取消未启动SDK初始化；已运行同伴的实证要求先观察真实自有poller。未捕获致命进程hook清理已结束异常帧，仍自然非零，不改业务异常/History。沙箱端口限制失败必须获准原范围重跑，不跳过；诊断进程被强制停止不算退出门禁通过。

新增物理子门禁 `test_m2_publisher_lifecycle.py`：正式 publisher 入口/真实租约、数据库实际锁、SIGTERM 当前批排空且下一事件不认领，及 Inbox 已提交/ACK 被阻塞时 SIGKILL→自然租约到期→正式入口重启。Task/不可变事件 SHA 不变，Inbox/checkpoint 单次、原 start transport 未递送，不冒充业务完成。`test_m2_sdk_runtime_fatal.py` 与 `m2_sdk_fatal_process.py` 在唯一 namespace/队列运行两个真正 SDK Worker；实际线程池故障触发 SDK fatal，兄弟已 STARTED Activity 排空，同一 RuntimeError/BrokenThreadPool 因果链、自然非零、Collector 当前实例 ready1→0、原 History 关闭/严格Replay核验，不用 mock/启动失败代替。

两文件缺实际依赖失败而不 skip；普通软件单元的信号/资源 doubles 不当物理证据。使用既有隔离入口、`PYTEST_ADDOPTS="-rP -x"` 和原 OTLP/Collector endpoint；与全部 `test_m2_worker_health.py`、`test_m2_dispatcher_observation.py` 四文件完整零skip复验。保留失败 fixture/History，不恢复或递送旧回归 Task。工程门禁在项目内 `UV_CACHE_DIR=$PWD/.tools/uv-cache` 运行，避免沙箱外默认缓存拒绝；缓存拒绝需报告，不能称代码门禁通过。dispatcher空范围测试仍只是观测/正常退出，实际在途正式递送停止保障与协调灾备尚待补齐。

本接续四文件10项完整实际组合已零skip通过（79.94秒），全仓406 Python/113常规integration/e2e排除、15前端、Ruff360文件/mypy272源及安全/许可证/严格基线通过。有限证据、14个当前代码SHA、首次失败与精确资源审计见[进程生命周期引用](../tasks/evidence/m2_s6_process_lifecycle_references.json)，它不是业务Task完成、History归档、协调恢复或S6合取通过。

实际在途dispatcher另由 `test_m2_dispatcher_lifecycle.py` 验证，不能用空范围观测代替：原Server接受的唯一正式Task启动回包被暂扣，SIGTERM不截断当前ACK且第二真实Task不认领；三类正式Worker继续原Task/Run并核验实际文件hash、Artifact/Evidence、SQL/native关闭与严格Replay。该用例复用不变的严格publisher前缀空库bootstrap/输入辅助，但不启动publisher，不扩大测试库权限，不改10秒启动期限或消息字节。首次1项零skip通过，五文件最新11项完整组合零skip通过（74.39秒），完整工程406 Python/114常规排除、15前端、Ruff361/mypy273与严格基线通过。原引用和精确12库/4namespace审计见[在途递送引用](../tasks/evidence/m2_s6_dispatcher_drain_references.json)；协调灾备与S6合取仍未完成。

## M2 S6 四库存储恢复子门禁

`scripts/verify_m2_persistence_restore.py` 创建全新私有配置/独立源目标；真实迁移、四库停写custom archive及S3实际字节恢复，不是M1工具改名或最终verify-m2。完整介质/History/凭据在仓库外0700目录/0600文件，不作为普通附件。当前1项真实测试零失败/零skip通过（35.71秒）：所有者/有效ACL/默认权限/序列、原namespace UUID/History、原等待技术RunSignal续跑/两个严格Replay、目标新Token原主体、目标Server零重启、非空拒绝、源不变和技术Schedule暂停/0发生。软件边界33项；当前全仓437 Python/116常规integration/e2e排除、15前端及工程门禁通过。历史失败、确切Run/项目、九项源码SHA及只读资源审计见[持久层引用](../tasks/evidence/m2_s6_persistence_restore_references.json)。

初始化一次性服务检查真实退出码；非空/部分目标不清理、不重新导入。权限反例防止archive增量ACL继承额外UPDATE；恢复后只读等待原生20秒心跳候选窗自然退役，再确认本次唯一Worker poller，不删membership或修改Server/业务期限。未知transport/Fatal仍直接失败，目标自动重启不算成功。具体运行与恢复顺序见[协调恢复手册](../runbooks/M2_COORDINATED_RESTORE.md)。`test_m2_retained_persistence_cut.py` 仅静态核验第一失败切点到另一新空目标，不冒称当前全新门禁通过。

本探针创建0个GridCrew业务Task，服务OIDC不是人类登录；3.03秒切点/16.03秒持久层恢复（含退役屏障）不是业务RTO。正式完成/补参/审批/待补偿四类原Task、正式暂停Schedule、Artifact/Evidence/Audit、完整build/配置和入口停写、业务授权/续跑/不双跑/RTO尚待验。S6合取/独立阶段提交之前不进入S7，候选未冻结，不执行S8/M3。

## M2 S6 任务与命令追踪子门禁

业务恢复接续夹具 `test_m2_business_restore.py` 经独立 `verify_m2_business_restore.py --prepared-workspace` 在原第九健康/空业务库的前置源与空目标真实通过（1项/零skip、108.29秒）。核验四状态原Task及一次原正式暂停Schedule、5原Task/父Run、原字节与12类不可变事实、真实人类重新OIDC登录/补参/两人审批/受控补偿、拒绝和重复命令无副作用、9个native严格Replay、目标零重启与源切点不变。保守业务恢复总窗53.361192秒包含切点/导入/续跑/最终校验，不当生产SLA。实际ASGI/三个host SDK Worker不是浏览器/三个容器验收；全部早期失败仍保留。新增网络/前置复用软件反例与既有备份/Matching/事件边界53项、mypy289源通过；软件反例不代替真实恢复。仅授权目标私有配置加载单独IPAM override，逐次校验Docker与macOS主机路由，无授权不得清理已有资源。S6当前完整工程与合取仍待检查；见[业务恢复接续引用](../tasks/evidence/m2_s6_business_restore_references.json)。

`test_m2_trace_delivery.py` 在已核实服务中创建专属空 UUID 库并保留真实事实；与默认回归库隔离，执行 canonical dispatcher、三个真实入口、原生等待/完成/Replay、真实 OIDC 双人审批浏览器和 Jaeger/Collector/API 查询。五条真实路径包括 API、浏览器、8轮补参后的两代 Run、无客户端追踪头的原生 Schedule，以及等待审批期间撤销服务身份后拒绝交付。续 Run 逐代 Replay；Schedule 从真实原生触发产生 occurrence，核验独立有限根和固定递送关联，不注入客户端父或伪造 Span。HTTP/递送片段在等待时已结束，独立审批 Trace 由实际 SDK link 关联；有限等待 Jaeger 全部必需片段后判断，不重做业务操作。

正文/URL参数/密钥输出反例、固定 operation/attempt 标签和繁忙指标500点公平采样配套单元门禁。`verify_m2_s6_owned_trace_resume.py` 只处理计划中明确列出的两个原失败等待 Task；`verify_m2_s6_owned_schedule_close.py` 只让两个静态限定的原包装流程观察已 Failed Task 后正常结束，原失败 Task/Run、零 Evidence 和暂停 Schedule 保留。都不是生产恢复或重置入口。最新组合16项和既有阶段回归36项均零跳过；命令、失败记录与实际引用见 [M2 追踪手册](../runbooks/M2_TRACE_OBSERVATION.md)。完整 SDK 故障脱敏、其余告警与灾备仍须通过。

新增 `test_m2_fault_trace_privacy.py` 真实锁定SDK探针，覆盖retry、Activity/Workflow/Query/Update失败、validator拒绝、native timeout、已STARTED Activity取消和uncaught非零。核验原输入/失败/Update History、严格Replay、实际Jaeger异常事件及安全日志；Update completed-span不自动ERROR，必须保留原状态。探针独立namespace/queue、不创建业务Task或成果；17项privacy软件边界只作软件证明。故障专项9项、健康/故障15项及故障/正常追踪/健康/旧源/续Run五文件25项（125.87秒）均零跳过通过；既有业务回归36项（219.73秒）和当前全仓346 Python/15前端、类型/安全/基线也通过，不代表S6整体通过。实际引用见追踪手册。
