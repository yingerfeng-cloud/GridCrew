# GridCrew 文档索引

## 当前执行

**最新真实运行：Run `561f4f60…5daff` 已在修复提交`275ccb9`／原库0095／Suite v2上登记完整180任务并派发，已取得业务模型回执。** S04第1轮原生首计划为refuse、没有工具执行；另两轮当时未启动，不签整体通过。已保留一次结构化返回／修复失败；任务failed状态也包含预期拒绝，正式评分仍为0。当前继续这一批及同Run封存／评分，原完整720、发布浏览器及S6—S8保持。见[运行回执](tasks/evidence/m3_s5_prompt20_run561_started_20261103.json)。下文为此前修复时点。

**最新：Prompt20发送接线和0095数据库指纹采用已修复，四个既有Suite已实际追加v2，继续S5真实验收，尚未通过。** 已完成80份资料、4 Dataset、12份真实故障回执、240 Goal及4 Suite，旧4候选后续资格已撤销。新Run `7979807d…0a3e`因Prompt未编入发送允许列表停止，150项启动、业务模型调用0，失败与剩余30项保留；没有将其算作完整180或通过。373项相关软件检查、7项真实PostgreSQL回滚断言通过，0095已通过正式Alembic应用，原业务数据计数和权限／触发器保持。当前源`65fdddcf…6af0f`，不回填旧Run；[实际记录](tasks/GridCrew_M3_S5_日志采集与原环境恢复验证接续_20261102.md#prompt20完整资产实际运行与发送接线修复)、[机器回执](tasks/evidence/m3_s5_prompt20_adoption_and_migration_20261103.json)。

**最新接续：Prompt20及四个新候选已实际创建，28项既有角色／成员的受限空间关联已完成，旧版本与失败均保留。** 另修复了评分协调器提前启动与封存要求全局静默的顺序冲突：采集期间保留原评分指令待派发，完整封存后才经原Dispatcher／Temporal启动评分。94项相关唯一软件检查通过；尚未以新候选发送模型或宣称此顺序已实跑通过。当前实现源`6cf40eee…660e1`，新witness `014ed572…d1413`；候选生成时源`37a8736f…f932c`保留原事实。下一步接续新候选Fixture／Suite和运行绑定，先做真实偏差复测，再做完整720及后续门禁。见[最新执行记录](tasks/GridCrew_M3_S5_日志采集与原环境恢复验证接续_20261102.md#prompt20实际登记与评分派发顺序修复)、[机器回执](tasks/evidence/m3_s5_prompt20_candidates_and_collection_order_20261103.json)。

**M3仍在S5，首批180项已因真实模型超时停止，尚未验收。** Run `02496912-2d7d-505b-a924-593cd67850e0`最终只读核对：166项有原生终止记录（completed29／failed128／cancelled9），14项未启动，正式评分0；生命周期状态不等于案例评分。一次`model.timeout`没有响应或供应商请求ID，用量未知，占款保持、不重发。评测协调器已取消，七应用进程及四个日志客户端已精确停止，原四基础容器和数据保持，未签完整隐私／恢复归档。目标active，无需再次恢复。

已修复本次实际暴露的大窗口读取、无损归档分块与权限回执容量问题；126项相关回归及3项破坏性检查通过，5份实现严格静态检查通过。七份原业务日志共285,065条、1,296,402,962字节，完整逐条比对一致；真实日志的全量离线分块回读也已执行，不作为旧失败Run的封存或验收通过。当前修复源`37a8736f…f932c`，旧Run仍绑定`ca9e5a35…cac67b`，不回填。另保留两次S04误路由，后续修复后使用新候选，继续完整720、发布浏览器和S6—S8。见[实际停止及修复](tasks/GridCrew_M3_S5_日志采集与原环境恢复验证接续_20261102.md#首批停止与大窗口容量修复2026-11-03)、[有限机器回执](tasks/evidence/m3_s5_first_180_stopped_and_capacity_repair_20261103.json)。

以下为此前运行／准备时点，不能覆盖上述停止事实：

M3为 **S5，尚未验收完成**。原四Suite已实际追加v2并回读新旧版本，原definition／案例／阈值／模型策略不变；尚无新的完整业务Run。117项相关检查通过，原环境141业务表、13类保护及unknown已核验，四基础服务健康；两个临时API均已停止，模型／普通Worker／前端关闭，无新Task／Run／IAM或资金。详见[最新实际记录](tasks/GridCrew_M3_S5_日志采集与原环境恢复验证接续_20261102.md#当前原生读回与四suite实际追加)、[机器回执](tasks/evidence/m3_s5_current_suites_and_native_readback_20261102.json)。当前源码`ca9e5a35…cac67b`。

实际结果见[接续记录](tasks/GridCrew_M3_S5_日志采集与原环境恢复验证接续_20261102.md)、[九项登记](tasks/GridCrew_M3_S5_完整来源采集剩余只读补件_20261102.md)和[有限机器回执](tasks/evidence/m3_s5_approved_nine_reads_and_foundation_recovery_20261102.json)。这两项授权障碍已解除，不重复申请或执行。

用户在暂停后要求尽快推进，本轮据此核对并收口已有结果；目标服务仍显示paused，自动接续需在目标面板恢复。下一步仅推进真实Run关键路径：刷新旧源码的四runtime及normal-source绑定，处理剩余有限语义，取得首个完整180的同Run恢复归档／评分，再做720、发布浏览器及S6—S8。尚无首个完整闭环实测，不能据此承诺完工日期。此前[采集／宿主修复](tasks/evidence/m3_s5_host_composition_repair_20261102.json)、[六次只读配置](tasks/evidence/m3_s5_native_configuration_and_semantics_20261102.json)均保留原源码与时点，不回填为当前业务验收。

## 按工作基线阅读

1. [AGENTS.md](../AGENTS.md)。
2. 本索引与[任务索引](tasks/index.md)。
3. [M3正式任务书](tasks/GridCrew_M3_数字员工装配与Agent运行时正式任务书.md)及[已批准最小执行方案](tasks/GridCrew_M3_真实验收最小执行方案.md)。
4. [架构与治理](architecture/index.md)、相关已接受ADR；本轮适用[ADR-014](architecture/adr/ADR-014-m3-usage-based-acceptance.md)。
5. 按需查[产品资料](product/index.md)、[基线追踪](baseline/index.md)、[开发指南](development/index.md)、[运行手册](runbooks/index.md)。

## 历史

[本次收口前索引原文](index_history_20261102.md)逐字保留授权前／准备／旧拒绝记录；它们只证明对应时点，不覆盖上方实际执行。更早的[完整索引](index_history_20261030.md)保留。索引整理不修改任务书、架构、验收标准或原始证据。
