# GridCrew 文档索引

**M3 当前在 S5，尚未验收，正式评分 0／720。** 重复读取修复19818e16下，原N02实测48.826913009秒、原N03第三轮73.844438659秒完成，均无人工等待；N03只有一次提供方请求，不能把上一轮两次请求的全部耗时差归于读取优化。随后S09模型正确请求审批，但发布来源UUID多一位字符，参数无效、未接纳计划，窗口在八条关闭／172条未启动时停止并保存最终原件，控制器正常注销退出0。现已将纯模型字面量UUID解析错误接入既有一次Schema修复；328项相关软件、严格类型及Ruff通过，原回复只读重验仍拒绝，真实修复／审批待复验。完整720、同一浏览器员工闭环、S6／S7及另行授权S8保持。[本次证据](tasks/evidence/m3_uuid_literal_format_repair_20261109.json)。

[准入修复](tasks/evidence/m3_total_task_availability_fix_20261105.json)的82项检查及真实Run创建已通过；原账本和原子预留不变。原13714项Python、962项PostgreSQL、27份M3 History和21项M2兼容结果保留各自来源，不代替最终S7。[真实界面入口](http://127.0.0.1:52219/account)已只读核验24名员工并截图。

详细进度见[验收推进状态](tasks/GridCrew_M3_验收推进状态_20261104.md)、[容量与接续记录](tasks/GridCrew_M3_4096容量采用与真实验收接续记录_20261105.md)。既往145项中断、软件范围和失败原件均保留；尚需完整720正式评分、浏览器发布／正式Task闭环及剩余S6／S7，S8另行授权。

## 工作基线

1. [AGENTS.md](../AGENTS.md)、[任务索引](tasks/index.md)。
2. [M3任务书](tasks/GridCrew_M3_数字员工装配与Agent运行时正式任务书.md)、[已批准最小执行方案](tasks/GridCrew_M3_真实验收最小执行方案.md)。
3. [架构索引](architecture/index.md)、[ADR-014](architecture/adr/ADR-014-m3-usage-based-acceptance.md)。
4. 按需查[产品资料](product/index.md)、[M2→M3交接](baseline/M2_M3_BASELINE_HANDOFF.md)、[开发指南](development/index.md)、[运行手册](runbooks/index.md)。

## 历史

[本次开工前索引](index_history_20261104_start.md)保留旧状态及前轮证据；[更早索引](index_history_20261102.md)继续保留。历史中的“未授权／未运行”仅描述对应时点，不覆盖后续明确授权和实际执行。
