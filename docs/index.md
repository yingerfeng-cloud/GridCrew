# GridCrew 文档索引

**M3 当前在 S5，尚未验收，正式评分 0／720。** 已按用户要求接入全 OpenAI：Luna 主／Terra 备，验收路由不再选择火山或百炼，复用已有 `OPENAI_API_KEY`。16 项新模型用例、20 文件严格类型、20 项 S0 来源核验通过；数据库 969 项用例已核验（整轮 967＋修正测试异常类型后定点 2），另空库／M2 升级 1 项通过，临时资源已清理。原 4096／最多 2 次及预算不变。原库迁移、全 OpenAI 策略 v10 与同员工新候选已完成真实登记；尚未启动新模型真实 Task，下一步先验证 N02。旧批次 94 份 History 和原失败保留。[当前证据](tasks/evidence/m3_all_openai_switch_20261106.json)。

[准入修复](tasks/evidence/m3_total_task_availability_fix_20261105.json)的82项检查及真实Run创建已通过；原账本和原子预留不变。原13714项Python、962项PostgreSQL、27份M3 History和21项M2兼容结果保留各自来源，不代替最终S7。[真实界面入口](http://127.0.0.1:52219/account)已只读核验24名员工并截图。

详细进度见[验收推进状态](tasks/GridCrew_M3_验收推进状态_20261104.md)、[容量与接续记录](tasks/GridCrew_M3_4096容量采用与真实验收接续记录_20261105.md)。既往145项中断、软件范围和失败原件均保留；尚需完整720正式评分、浏览器发布／正式Task闭环及剩余S6／S7，S8另行授权。

## 工作基线

1. [AGENTS.md](../AGENTS.md)、[任务索引](tasks/index.md)。
2. [M3任务书](tasks/GridCrew_M3_数字员工装配与Agent运行时正式任务书.md)、[已批准最小执行方案](tasks/GridCrew_M3_真实验收最小执行方案.md)。
3. [架构索引](architecture/index.md)、[ADR-014](architecture/adr/ADR-014-m3-usage-based-acceptance.md)。
4. 按需查[产品资料](product/index.md)、[M2→M3交接](baseline/M2_M3_BASELINE_HANDOFF.md)、[开发指南](development/index.md)、[运行手册](runbooks/index.md)。

## 历史

[本次开工前索引](index_history_20261104_start.md)保留旧状态及前轮证据；[更早索引](index_history_20261102.md)继续保留。历史中的“未授权／未运行”仅描述对应时点，不覆盖后续明确授权和实际执行。
