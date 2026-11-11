# GridCrew 文档索引

**2026-11-11：M3仍在S5，尚未验收，正式评分0/720。**

本轮失败 Run 已在93项终态处停止，94份父子 History 保留，87项未启动。已正式接入参数名约束：新请求使用 V6 上下文与原生投影 V2，旧 V3 请求的960份提供方字节逐一保持；Prompt27、四候选及240个 Goal 复用。独立 PostgreSQL 的1071项及空库／M2升级1项全部通过；原库0109已接续，业务行数、函数身份／ACL、触发器和约束保持。四个原 Suite 已追加为 V2，输入最高7754／8000。完整软件检查正在运行，完整720及后续验收尚未通过，模型仍关闭。见[本轮修复与实证](tasks/evidence/m3_native_argument_keys_20261111.json)。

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
