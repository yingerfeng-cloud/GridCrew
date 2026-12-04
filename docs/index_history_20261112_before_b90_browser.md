# GridCrew 文档索引

**最新停点：S5尚未验收，正式评分0／720。** 当前批次`5c6425bc-e123-5fd2-82b7-2ebc67932d9f`在12项终态后因一笔`model.connection_lost`停止，168项未启动；原请求和未知占款保留，未重发。原控制器27459与专用应用均已正常退出。无密钥元数据诊断复现了代理TLS握手失败，但不能据此回填旧未知请求。Worker现复用已建立的真实HTTPS连接、在退出时关闭，HTTP重试仍为0；518项相关软件检查及本机真实TLS复用通过，外网连接池实证尚待。接续无模型的新克隆／空卷工程检查，以及完整720、界面和剩余S6／S7，S8另行授权。见[当前连接修复与停止原件](tasks/evidence/m3_worker_connections_and_partial_stop_20261112.json)。下文为各时点历史。

**工程接续：** 原新克隆已完成锁定安装，官方Temporal测试服务器经既有本地代理完成下载并真实启动／RPC／关闭；保留了原直连超时。前端质量、格式和lint通过后，全仓类型检查发现四个测试文件的八项问题，现已修正；253项相关用例及2052份源码的完整mypy通过。另以两次无密钥HEAD实证官方端点TLS连接复用，尚不代表模型Task或720验收通过。将对新提交继续完整新克隆／空卷门禁。见[依赖与类型修复记录](tasks/evidence/m3_s7_prerequisite_and_type_fixes_20261112.json)。

**恢复故障已真实复验：** 当前源码`7c3b2e4b`／`fb769ad8…`的原Task `7abe31c9-5627-5e60-88b5-184d25aced04`在模型回执落库、首个Worker强制退出后，由替代Worker在原Activity第二次尝试中完成；只有一次真实模型请求，没有重发。原生67事件、正常OIDC的Task／Artifact／Evidence及真实下载校验已取得。238项针对检查通过；四套既有候选与评测规则保持。该项仅证明一次S6模型回执恢复，正式评分仍0／720，其他S6、界面、S7仍待。见[真实恢复完成证据](tasks/evidence/m3_actual_model_recovery_completed_20261112.json)。

以下为此前封存／界面／Replay事实，原180条任务及失败保留。

**2026-11-12：M3仍在S5，尚未验收。** 当前源码`af7fb051…`／产品提交`2690c327`的首组真实Run `47620666-c5d5-58eb-a7dd-e15f6211b082`已全部180项终态并封存，正常场景三轮P95为77.027／76.746／76.138秒。来源关闭故障已用原日志修复，同一技术评分执行链现已进入保存结果，正式评分仍为0／720；没有重跑模型或业务任务。控制器及十项执行进程均正常退出，原四服务按原ID恢复；真实员工界面及候选v7已通过正常登录读取并截图，尚未发布。接续同一评分后再执行其余三组及浏览器／S6／S7，S8另行授权。见[当前封存与评分接续证据](tasks/evidence/m3_first180_archived_same_chain_score_20261112.json)。

以下为本日较早的历史记录：当时真实 Run 在18项终态处因资料引用 N03 第三轮91.65秒停止，162项未启动；失败保留。编译复用修复及当时的局部验证见[历史实证](tasks/evidence/m3_native_compiler_reuse_20261111.json)。该记录不覆盖上方最新进度，也不证明完整M3验收。

当前首组的180条任务及3条审批子流程，183份实际History已通过当前源码严格Replay，0失败、0模型调用。发布界面增加从原结果索引选择后台核验的入口，服务端完整判定保持；567项前端测试及最终25项定向、Lint／类型／格式／构建通过，实际浏览器发布仍待评分。评分保存失败已保留，同一原链仅接续Save，详细来源诊断开启，仍为0／720。见[Replay与发布入口实证](tasks/evidence/m3_current_replay_and_queued_publication_20261112.json)。

以下为本日较早组件记录；其中旧“待采用／待复测”仅描述相应记录时点。

真实V3的N02已62.7秒完成、原失败N07第三轮79.1秒完成，均一次调用、无修复；随后发现API评测读取漏注册V3，已停止新增Task、保存19条完整History并关闭模型。两处注册已补齐，96项相关检查通过，正在以本轮真实原件核验读取链。见[真实回归与读取修复](tasks/evidence/m3_native_V3_real_regression_and_API_read_fix_20261111.json)。

以下软件／迁移事实按各自记录时点保留。

 新克隆固定提交`bbeb0927`的完整软件选择已通过：Python 15,729项，0失败／0跳过／0异常；前端566项、构建、Python静态检查通过。[完整软件证据](tasks/evidence/m3_fresh_clone_complete_software_20261111.json)不代替完整S7或M3验收。

V26／V27两次真实首条均提前结束，已保存原件、关闭运行并撤回默认正则路径，不再重复付费尝试。显式V3原生参数合约已接入正式工厂、Gateway、校验与独立历史读取；901项相关检查、21份源码严格类型通过，原240Goal／960输入最高7986、0超限，旧960份请求字节不变，原真实三步参数逐值保留。真实提供方／Task尚待复测。见[参数合约修复证据](tasks/evidence/m3_native_arguments_v3_20261111.json)。完整720、浏览器发布与正式Task闭环、真实切备／批准写入、剩余S6／空卷统一S7和24项映射未完成，S8另行授权。原预算保持，没有新增待用户确认事项。0107评分来源迁移已通过59个数据库模块的1045项及空库／M2升级1项验证，临时资源已清理；[原库接续证据](tasks/evidence/m3_native_arguments_v3_SQL_adoption_20261111.json)仍待原库实际采用。

## 工作基线

1. [AGENTS.md](../AGENTS.md)、[任务索引](tasks/index.md)。
2. [M3任务书](tasks/GridCrew_M3_数字员工装配与Agent运行时正式任务书.md)、[已批准最小执行方案](tasks/GridCrew_M3_真实验收最小执行方案.md)。
3. [架构索引](architecture/index.md)、[ADR-014](architecture/adr/ADR-014-m3-usage-based-acceptance.md)。
4. 按需查[产品资料](product/index.md)、[M2→M3交接](baseline/M2_M3_BASELINE_HANDOFF.md)、[开发指南](development/index.md)、[运行手册](runbooks/index.md)。

## 历史

[本次开工前索引](index_history_20261104_start.md)保留旧状态及前轮证据；[更早索引](index_history_20261102.md)继续保留。历史中的“未授权／未运行”仅描述对应时点，不覆盖后续明确授权和实际执行。
