# M3 S5：诊断 Probe 范围修复

目标 active，S5 尚未完成。承接[四候选与Dataset实际记录](GridCrew_M3_S5_File13实际候选接续执行记录_20261031.md)，已完成的候选、80份独立资料、四个Dataset v1及权限关联均保留。[机器证据](evidence/m3_prior_probe_scope_repair_20261031.json)索引本次真实失败与定向修复。

## 真实采集与停止

十目标正式M3配置API **99371／36556** 曾实际运行，组织可见6项、四个空间各可见其7项；四个空间各登记一个真实诊断Environment，4POST／24GET核验通过。四个独占故障服务已启动，均未作document smoke。

首项真实采集在16项当前来源GET核验后发出1次POST，返回HTTP500 `GC-API-INTERNAL`；立即停止，OIDC会话注销。仅GET恢复未取得成功记录，没有重发POST。只读原库核验：该原intent已持久化，receipt／CaseInput／故障归档Artifact均为0，相关claim审计及outbox保留。四个源均通过host上的 `mode=ro, uri=True`、`query_only=ON` 一致事务读取，document journal及receipt均为0；未用忽略WAL的immutable空视图认定零发送。服务不记录opening控制GET，原异常栈未留，因此不声称已证明本次500的唯一异常位置。

保存UID／PID／启动时刻／完整argv、fresh全局native RUNNING=0后，仅一次SIGINT停止99371。未取消Task，未停止资料／故障服务、前端或七项基础服务；未改变原unknown或费用占款。本次模型调用、Task和Run均为0。

## 窄修复与验证

使用实际Registry／Environment pins离线复现确定缺陷：独立 `PriorFaultProbeV1` 把组织级Tool／Connector与空间级target的 `scope_allows` 参数方向写反，必然拒绝合法父级依赖。修复仅对Tool／Connector使用target作为消费范围，Environment对target的原围栏单列保留；未放宽跨租户／组织／空间、身份、摘要或发送前重验。

仅改Probe源码及对应测试两文件。38项定向测试通过，包括两个临时真实HTTP503正例、组织Registry配空间Environment及19项零发送反例；Ruff／格式／mypy通过。首次mypy未带仓库MYPYPATH的配置失败保留，修正路径后两文件通过。临时HTTP是软件端口验证，不冒充OIDC、真实先验或评分。

源码 `f64ea52ec523bfa0a2e5f099f1aeeca503462eba34caabb4e23b7dd0157f593d`。14个部署binding中仅诊断Probe实现摘要改变，其余13个（含旧8项）逐字段保持；输入／输出Schema不变。新Probe实现 `e4b7f7a11a9ba18cf9bbe7419eb6cc855aadfd4d87e4748b3f5e65dd89839c3d`，producer为 `e5eb1a8152e3401cf40434b84ec48e6472da397f996fd763ed1b76e836fd5850`；observer随实现改变，评分pin仍为 `ae09…46fc`。SQL未变，未重复886项数据库检查或既有全量软件套件。

## 必要接续

现有case唯一约束禁止给同Dataset v1／case换key绕过原unresolved intent；原请求不修改、不擦除、不重发。通过正式接口给四个现Dataset各追加v2，复用现20份空间来源登记，保持两个File版本的相同数据／模型／环境／规则条件；不重建员工、候选、80份资料或普通来源环境。诊断Tool须追加真实新实现版本，不能把旧v1摘要冒充新实现。

此记录对应修复已软件验证、API尚未重新采用的时点。下一步用新source启动关闭模型的原API，实际读回新Probe与四Dataset v2后冻结新的诊断请求，取得12份真实原件，再完成240项Goal／4Suite和720评测。旧5da来源程序及其未变组件与新API／Probe代码版本分列，不把旧进程标成已更新。原预算、最终标准、S6／S7和S8另行授权保持。
