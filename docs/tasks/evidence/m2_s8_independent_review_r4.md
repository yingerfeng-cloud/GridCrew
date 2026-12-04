# GridCrew M2 S8 独立技术验收结论（r4）

独立验收代理：`/root/m2_s8_independent_acceptance`。正式验收对象仅为 M2 专属分支的冻结候选，不包含主工作区未提交的 M3 改动。

结论：M2-01—19 独立判定通过；M2-20 的技术实证、候选绑定、证据映射及资源清理已满足，仅待总控完成正式文档/索引/哈希同步、docs-only 收口提交和 M2 工作树干净状态后，由本独立代理二次核对。当前不得表述为“全部20项已正式收口”。本报告不授权进入 M3。

## 1. 验收对象与实际执行

- 候选：`fd7bd4e8bc42fb8b2f63b99bdbd3c43a10cf49c2`，tree `ca7e88f66dc81c74fd0521627bf772bd594a3165`。
- 冻结标签：`refs/tags/codex/m2-s8-candidate-20261008-r4`，annotated tag 对象 `23cc463ce6a17647421a869a843d486830138d6b`。已实际核对，不依赖交接声明。
- 外层全新克隆为本目录 `candidate`，独立本地 main 指向上述候选；独立 frozen 安装自己的 `.venv`。内层统一入口私有验证提交 `e1b4605f79bbc6d46e1ffbc04b74ed1dc557e6a0`，tree 与候选相同。两个 checkout 均干净，558 个受验源码文件的 SHA/执行位逐项相同；两份锁文件也一致。
- 实际唯一完整命令：本克隆 `.venv/bin/python scripts/gridcrew.py verify-m2`。没有 `-k`、resume、断言修改、超时调整或隐藏重试。七个应用服务确实执行原完整 build，不以此前单 api 诊断替代。
- session `3591` / PID `69625`；UTC `2026-10-08T06:11:13.757663+00:00` 至 `06:44:03.491870+00:00`，1969.767 秒，退出 0。
- 专属介质 TMPDIR `/private/tmp/gc-m2s8-media-2z_fwzq3`，0700 且有 UID/device/inode 归属记录。持久私有介质为本报告所在 `attempt-r4-1`，不依赖临时目录继续存在。
- 687 Python 软件测试、19 TypeScript 测试；真实门禁为平台26、M2执行78、浏览器宿主19、恢复3，共126。三类恢复包括平台、Temporal 原生持久状态、原业务任务协调恢复，未另加到126上重复计数。质量阶段127项集成 deselected 留待真实环境执行；其中历史固定切点诊断测试另有显式排除，不是隐藏 skip。
- 统一入口44条命令、内层 fresh clone/install/run 4条、外层 clone/main/frozen 安装3条均退出0；0 skip、0 unexpected、0 flaky。Playwright retries=0。
- 统一脚本 `implementation-results.json` 名称和 schema 仍属于实施门禁回执，内部 `candidate_commit=null` 不是本独立判断；本报告通过外层候选/文件/tree/实际运行绑定及独立源码反审形成 S8 结论，未把 S7 通过宣告当作独立验收。

## 2. 逐项独立判定

| 编号 | 判定 | 独立判断依据及关键反例 |
| --- | --- | --- |
| M2-01 | 通过 | D01 经批准的版本化最小适配关闭；三类正式 Workflow 与 Smoke 分离。Temporal 唯一执行权威；数据库投影/终态对账不决定下一执行步骤，无新平行引擎或 M3 业务越界。 |
| M2-02 | 通过 | 真实 Employee/Release/Workflow/ArtifactVersion 可解析并锁定快照；错误、撤销、跨租户引用拒绝。空库、M1升级、隔离升降级、历史数据和复合范围约束均有实际门禁。 |
| M2-03 | 通过 | 原子业务事实/Audit/Outbox 与命令键约束；提交前后、Temporal成功后丢回执、HTTP超时和补送竞态只产生一个逻辑执行；同键异参拒绝。 |
| M2-04 | 通过 | 真实输入文件、确定性处理、输出字节/hash、ArtifactVersion/Evidence 与真实 Workflow 关闭事实相互绑定，不以文本或模拟完成替代交付。 |
| M2-05 | 通过 | Query 无变更，Signal 接收与处理区分，Update 拒绝/接受/完成可追溯。重复、并发、超时、旧/续 Run 命令不重复执行。 |
| M2-06 | 通过 | 多轮输入版本追加且持久等待，旧轮次/撤权拒绝，输入/超时竞态及等待时 Worker 重启后继续由原 Workflow 处理。 |
| M2-07 | 通过 | 批准/驳回/退回/条件批准/升级、自审批和越权拒绝、输入改变重审均实跑。执行前 Worker 根据可信现状再鉴权；父子流程取消竞态有实际覆盖。 |
| M2-08 | 通过 | 真实 Temporal Schedule，Skip/BufferOne、时区/有效窗口、有限补跑、重复发生、启停/更新/触发竞态及服务身份撤销通过。恢复后原计划暂停且 action 数1，不以数据库记录冒充触发。 |
| M2-09 | 通过 | 真 Worker 停启、DB/S3故障、Heartbeat、重试/超时/取消及晚到 attempt；落地后丢回执以副作用幂等记录消重，错误类别和上限有实际检查。 |
| M2-10 | 通过 | 等待/执行/副作用后取消与真实补偿、补偿失败后受控恢复通过。取消请求与终态分开；不可逆路径关闭；普通 API 无 Terminate/Reset，原生 Terminate 不被宣称能执行补偿。 |
| M2-11 | 通过 | 恢复/重新指派由允许的 Workflow 命令接收，具有权限、原因、幂等回执；任意改状态、绕审批、任意脚本执行拒绝。补偿恢复正例来自真实失败状态。 |
| M2-12 | 通过 | 重复/乱序、相同状态多轮、旧Run/迟到Activity、publisher/DB中断及终态对账实跑；持久单调投影遵从原生关闭事实，不充当工作流执行器。 |
| M2-13 | 通过 | 双租户、多主体、organization/workspace×空条件/tenant条件的8组真实矩阵，500请求/254拒绝；详情/list/timeline/execution/commands/input/cancel/recovery、审批、计划全部管理写、下载/Evidence覆盖。合法正例先成立，拒绝后业务完整快照不变。可信授权 reader、逐资源过滤、Worker再鉴权及管理面限制经反审。 |
| M2-14 | 通过 | 字节/hash、来源/审批/回执关联和事实/Audit/Outbox原子一致。Evidence只追加，与Artifact分离；scope主体无范围Evidence写入拒绝，tenant正例合法，拒绝不追加业务事实；历史证据不可未经授权读/盖/删。 |
| M2-15 | 通过 | 五组真实Trace联结、实际指标、日志脱敏、Worker健康/drain和积压/失败/投影落后可发现。system:diagnose为tenant能力，workspace主体403→仅授该tenant动作200真实指标→禁用该assignment后403。 |
| M2-16 | 通过 | 原生真实History Replay、时间跳跃、Continue-As-New、跨Run去重、原等待任务跨Worker更新继续；兼容语料及真实历史均未绕过确定性校验。 |
| M2-17 | 通过 | 三恢复在独立空目标完成；3份manifest的26个DB/S3/nativeHistory引用逐字节SHA闭合。原5Task/Workflow/Run标识和成果字节保留，等待输入/审批续跑、待补偿恢复、计划不双跑；0丢失/重复。 |
| M2-18 | 通过 | OpenAPI/TS契约无漂移。9份实际Playwright原JSON覆盖10个不同必需spec，真实OIDC多用户完成补参/审批/取消/计划管理、下载字节及刷新事实检查；恢复浏览器核对原任务，不冒称浏览器完成SDK恢复。 |
| M2-19 | 通过 | 本轮新克隆/自有frozen环境/全新源空卷，M0/M1质量、安全/许可证/依赖边界、全部实时集成、浏览器和三恢复合取通过。原52容器/61卷/13网络及完整挂接语义不变，六个精确自有project最终资源0。 |
| M2-20 | 待文档收口 | 候选、独立审查/复验、20项映射、零例外、媒体闭包、清理均已完成；尚待正式文档/索引/哈希、docs-only提交、M2工作树clean及 accepted 标签绑定的独立二次核验，不能预签。 |

## 3. 关键反向审查与实证闭包

权限修复只允许已知 `:read` 动作在 resource/org/workspace 均未解析时作粗粒度集合预检；一旦目标已解析必须匹配可信组织/工作区，写操作和 system:diagnose 不走空目标放行。Schedule 创建先解析真实 release/employee/workspace 再授权；创建执行服务身份另行检查。SqlAuthorizationReader 使用活跃主体/成员、assignment、不可变 policy/checksum 及可信组织范围，未信任请求传入范围。列表逐资源过滤后计数/分页；timeline要求 task:read 与 execution:read，查询真实事件，分页有序无重复，跨task/畸形cursor拒绝，只返回白名单字段。

8份 scope 原回执记录完整请求、合法正例与拒绝前后持久业务快照：原4组476请求/240拒绝，新Evidence4组24/14；不将422错误输入冒充拒绝授权。Workflow组分别使用独立DB/namespace/bucket防跨DB Worker误领。现有真实交付/审批/恢复仍由全门原测试产生，没有用scope夹具模拟完成冒充。

已独立核验168份raw的实际字节、SHA及562个内容寻址blob；其中160份为当前全门，另8份为明确标识的pre-candidate trace回归补充资料。三份恢复manifest及26条引用含实际DB dump、S3对象和原生History，业务cut-index/runtime inventory与恢复清单联结匹配；不是只有摘要JSON。所有10个不同浏览器spec的原report真实保留，S4成功报告不再随临时context销毁。外层metadata、驱动及校验器另有完整保全清单，不将“168 raw”当作全部媒体清单。

原52/61/13 resources-before/after完全相同；完整Mounts对象、网络挂接、running/paused/started/restarts相同，仅对Docker返回Mounts列表的无语义顺序规范化，未丢字段。六个本轮project源/恢复资源全部0，未操作其他用户容器、卷、网络，未全局prune。

## 4. 历史失败、限制与剩余项

历史真实失败不覆盖：旧f760的纯软件范围缺陷与未获准在线副作用探针、旧介质部分遗失；7436旧token预检（未跑full）；r2构建900秒超时及恢复的Buildx日志；单api构建仅环境诊断；r2完整门metrics403源于原workspace诊断正例前提不合法；r3的S4成功媒体删除预检（未跑full）；r4开始前旧基线与外部optiforge容器身份差异导致一次准备断言失败（尚未clone/TMPDIR/建栈）。保留旧/新盘点差异后采用本轮实际存在基线，未改该外部容器；StartedAt不能证明替换时刻或操作者。当前r4 full只启动一次。

本轮只读闭包校验曾有脚本选取普通scope pytest JSON错误、TS19被误当单包计数的本地解析失败，已在closure-review-notes.json保留；修正只读校验器后退出0，没有改测试/原回执/产品或重跑门禁。

无Git remote，远程CI未运行，不伪称远程绿色。现有compose超时stdout保全、失败中的不完整M1备份保留及浏览器timeout管道输出仍有已披露的未来失败排障限制；本轮成功的全部必需原始报告、备份及History闭包已实际验证，未以新增工程标准扩大M2。过去工具安全限制未被推定解除；本轮未重跑受限旧探针，也无新的实际安全拒绝。

唯一剩余项为M2-20文档/Git收口核验。M2产品候选、测试、锁、标签均不再修改。正式docs-only收口SHA不应在自身文档内自引用，可用 accepted 注释标签指向本报告所属收口提交，再由外部记录精确SHA；原r4标签保持不动。

## 5. 私有证据与可入库引用

完整原介质在本目录 `raw/`、`blobs/`，包含敏感env、备份及未脱敏History的私有材料不得提交。可入库脱敏机器引用为 `independent-references-r4.json`；完整外层/内层媒体清单为 `independent-media-manifest-r4.json`；交付文件绑定为 `independent-review-delivery-r4.json`。这些清单不自引用，精确SHA由交付清单绑定。

独立原字节闭包校验为 `independent-closure-check.json`，SHA `0cd60edc7402ebeb3ff902cc903118131ac79ccb69b9a457768092eac5a28728`。原archive manifest SHA `ac064c8a7e22dba0e9789f804246bd464546b1ee50d09e362799afa4b8a899ac`；原implementation回执 SHA `53541b0bff16ee2a3d2312571286dc1e692764d891fcca0421bc56fc8be09d29`；full log SHA `8bd99c82edf068abfd770b345df0827f8d0aa0d0c23c3620f50ef6dd2e5c4e65`。
