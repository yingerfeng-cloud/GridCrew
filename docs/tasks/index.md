# GridCrew任务书索引

**M3 当前在 S5，尚未验收，正式评分 0／720。** 已按用户要求接入全 OpenAI：Luna 主／Terra 备，验收路由不再选择火山或百炼，复用已有 `OPENAI_API_KEY`。16 项新模型用例、20 文件严格类型、20 项 S0 来源核验通过；数据库 969 项用例已核验（整轮 967＋修正测试异常类型后定点 2），另空库／M2 升级 1 项通过，临时资源已清理。原 4096／最多 2 次及预算不变。原库迁移、全 OpenAI 策略 v10 与同员工新候选已完成真实登记；尚未启动新模型真实 Task，下一步先验证 N02。旧批次 94 份 History 和原失败保留。[当前证据](evidence/m3_all_openai_switch_20261106.json)。

[准入修复](evidence/m3_total_task_availability_fix_20261105.json)的82项检查及真实Run创建已通过；原账本和原子预留不变。原13714项Python、962项PostgreSQL、27份M3 History和21项M2兼容结果保留各自来源，不代替最终S7。[真实界面入口](http://127.0.0.1:52219/account)已只读核验24名员工并截图。

详细进度见[验收推进状态](GridCrew_M3_验收推进状态_20261104.md)、[容量与接续记录](GridCrew_M3_4096容量采用与真实验收接续记录_20261105.md)。既往145项中断、软件范围和失败原件均保留；尚需完整720正式评分、浏览器发布／正式Task闭环及剩余S6／S7，S8另行授权。

## M3权威入口

- [正式任务书](GridCrew_M3_数字员工装配与Agent运行时正式任务书.md)、[阶段标准](GridCrew_M3_阶段拆分与验收标准.md)、[24项追踪](GridCrew_M3_实施计划.md)。
- [已批准最小执行方案](GridCrew_M3_真实验收最小执行方案.md)、[ADR-014](../architecture/adr/ADR-014-m3-usage-based-acceptance.md)、[阶段门禁澄清](GridCrew_M3_S0_设计冻结与运行门禁澄清提案.md)。
- [M2→M3基线交接](../baseline/M2_M3_BASELINE_HANDOFF.md)。

原500／100／30／1元预算、合成非敏感资料、唯一账本及未知占款保持。继续完整720正式评分、浏览器创建／发布闭环、S6和S7，S8另行授权；不进入M4。真实批次运行时保持源码和HEAD固定；当前失败窗口已结束，修复后应重新准备匹配运行包。文档记录不代替验收。

## 已验收与历史

- M0：[任务书](GridCrew_M0_终局架构冻结与工程骨架正式任务书.md)、[独立报告](GridCrew_M0_独立验收报告.md)。
- M1：[任务书](GridCrew_M1_平台基础与核心领域模型正式任务书.md)、[独立报告](GridCrew_M1_独立验收报告.md)。
- M2：[任务书](GridCrew_M2_Temporal可靠执行内核正式任务书.md)、[独立报告](GridCrew_M2_独立验收报告.md)。
- [开工前索引原文](index_history_20261104_start.md)、[更早索引](index_history_20261102.md)。
