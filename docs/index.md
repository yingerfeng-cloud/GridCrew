# GridCrew 文档索引

**M3 当前在 S5，尚未验收。** 原浏览器员工真实首例 Task 已 COMPLETED，但自动耗时154.656秒，高于90秒门槛，原失败保留，另179条未启动；正式评分仍为0/720。修复前源码 dc3ab0e… 的完整Python软件回归现已结束：15,232通过、0失败／跳过／unexpected，不代替S7。性能修复已提交 e05d8178：只在单次能力／交付Activity内复用相同完整输入的纯编码字节，不复用权限、来源、原生证明或执行许可；正式代码481项相关测试、8份实现严格类型及Ruff通过，无新依赖。纯编码基准通过，真实Task性能尚未复测，不能据此签90秒通过。前端563项通过保留原来源；整树类型检查、完整720评分、同一浏览器员工发布／入职／正式Task、主备故障切换实证和剩余S6／S7仍待完成，S8另行授权；暂无可信完工日期。本轮0模型请求、0新Task。[本轮证据](tasks/evidence/m3_pure_read_encoding_adoption_20261109.json)。

[准入修复](tasks/evidence/m3_total_task_availability_fix_20261105.json)的82项检查及真实Run创建已通过；原账本和原子预留不变。原13714项Python、962项PostgreSQL、27份M3 History和21项M2兼容结果保留各自来源，不代替最终S7。[真实界面入口](http://127.0.0.1:52219/account)已只读核验24名员工并截图。

详细进度见[验收推进状态](tasks/GridCrew_M3_验收推进状态_20261104.md)、[容量与接续记录](tasks/GridCrew_M3_4096容量采用与真实验收接续记录_20261105.md)。既往145项中断、软件范围和失败原件均保留；尚需完整720正式评分、浏览器发布／正式Task闭环及剩余S6／S7，S8另行授权。

## 工作基线

1. [AGENTS.md](../AGENTS.md)、[任务索引](tasks/index.md)。
2. [M3任务书](tasks/GridCrew_M3_数字员工装配与Agent运行时正式任务书.md)、[已批准最小执行方案](tasks/GridCrew_M3_真实验收最小执行方案.md)。
3. [架构索引](architecture/index.md)、[ADR-014](architecture/adr/ADR-014-m3-usage-based-acceptance.md)。
4. 按需查[产品资料](product/index.md)、[M2→M3交接](baseline/M2_M3_BASELINE_HANDOFF.md)、[开发指南](development/index.md)、[运行手册](runbooks/index.md)。

## 历史

[本次开工前索引](index_history_20261104_start.md)保留旧状态及前轮证据；[更早索引](index_history_20261102.md)继续保留。历史中的“未授权／未运行”仅描述对应时点，不覆盖后续明确授权和实际执行。
