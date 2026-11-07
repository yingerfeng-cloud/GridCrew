# GridCrew 文档索引

**M3 当前在 S5，尚未验收，正式评分 0／720。** 已全用OpenAI：策略13为Terra主／Luna备，复用env:OPENAI_API_KEY。正常N02最新真实完成61.3618秒／认知22.1228秒；此前正常N09为96.1670秒，性能未通过。已查明两者实际使用file.verify.skill.v3；本轮V1来源校验补丁虽有487项软件通过结果，却未覆盖该V3路径，之前定位不准确，已更正且未扩批。最新窗口1条完成／179条未启动并正常结束，模型／Worker关闭，本机API健康且模型关闭。保留原候选、Dataset、Goal与阈值，下一步检查实际V3重复读取；不宣告性能或完整验收通过。

[准入修复](tasks/evidence/m3_total_task_availability_fix_20261105.json)的82项检查及真实Run创建已通过；原账本和原子预留不变。原13714项Python、962项PostgreSQL、27份M3 History和21项M2兼容结果保留各自来源，不代替最终S7。[真实界面入口](http://127.0.0.1:52219/account)已只读核验24名员工并截图。

详细进度见[验收推进状态](tasks/GridCrew_M3_验收推进状态_20261104.md)、[容量与接续记录](tasks/GridCrew_M3_4096容量采用与真实验收接续记录_20261105.md)。既往145项中断、软件范围和失败原件均保留；尚需完整720正式评分、浏览器发布／正式Task闭环及剩余S6／S7，S8另行授权。

## 工作基线

1. [AGENTS.md](../AGENTS.md)、[任务索引](tasks/index.md)。
2. [M3任务书](tasks/GridCrew_M3_数字员工装配与Agent运行时正式任务书.md)、[已批准最小执行方案](tasks/GridCrew_M3_真实验收最小执行方案.md)。
3. [架构索引](architecture/index.md)、[ADR-014](architecture/adr/ADR-014-m3-usage-based-acceptance.md)。
4. 按需查[产品资料](product/index.md)、[M2→M3交接](baseline/M2_M3_BASELINE_HANDOFF.md)、[开发指南](development/index.md)、[运行手册](runbooks/index.md)。

## 历史

[本次开工前索引](index_history_20261104_start.md)保留旧状态及前轮证据；[更早索引](index_history_20261102.md)继续保留。历史中的“未授权／未运行”仅描述对应时点，不覆盖后续明确授权和实际执行。
