# GridCrew 文档索引

- [M3 真实输出提前结束与正则兼容候选](tasks/evidence/m3_argument_regex_portability_20261110.json) — 首条失败已收尾；软件验证通过，真实兼容复验待执行。
**M3仍在S5，尚未验收，正式评分0/720。** 最新真实Run为28条终态／152条未启动：N02为65.817秒、N07首轮84.290秒；N07第三轮因参数JSON错误触发第二次模型请求，并有工具60秒超时重试，最终155.856秒，已按原90秒门槛停止、保存全部28份History并正常注销。新增V26只约束提供方生成语法，不修补返回或推断参数；746项相关、47项最终接线、81项真实IAM读取检查通过。原240Goal的960组输入全部不超过7941，旧960份线缆字节与全部业务／原Schema值保持；尚未真实重测。见[原失败与生成约束修复](tasks/evidence/m3_argument_syntax_generation_fix_20261110.json)。

[准入修复](tasks/evidence/m3_total_task_availability_fix_20261105.json)的82项检查及真实Run创建已通过；原账本和原子预留不变。原13714项Python、962项PostgreSQL、27份M3 History和21项M2兼容结果保留各自来源，不代替最终S7。[真实界面入口](http://127.0.0.1:52219/account)已只读核验24名员工并截图。

详细进度见[验收推进状态](tasks/GridCrew_M3_验收推进状态_20261104.md)、[容量与接续记录](tasks/GridCrew_M3_4096容量采用与真实验收接续记录_20261105.md)。既往145项中断、软件范围和失败原件均保留；尚需完整720正式评分、浏览器发布／正式Task闭环及剩余S6／S7，S8另行授权。

## 工作基线

1. [AGENTS.md](../AGENTS.md)、[任务索引](tasks/index.md)。
2. [M3任务书](tasks/GridCrew_M3_数字员工装配与Agent运行时正式任务书.md)、[已批准最小执行方案](tasks/GridCrew_M3_真实验收最小执行方案.md)。
3. [架构索引](architecture/index.md)、[ADR-014](architecture/adr/ADR-014-m3-usage-based-acceptance.md)。
4. 按需查[产品资料](product/index.md)、[M2→M3交接](baseline/M2_M3_BASELINE_HANDOFF.md)、[开发指南](development/index.md)、[运行手册](runbooks/index.md)。

## 历史

[本次开工前索引](index_history_20261104_start.md)保留旧状态及前轮证据；[更早索引](index_history_20261102.md)继续保留。历史中的“未授权／未运行”仅描述对应时点，不覆盖后续明确授权和实际执行。
