# GridCrew 文档索引

**M3 当前在 S5，尚未验收。** 最近Run352170b9…执行11/180后因source_cite-N07耗时110.550秒超过原90秒暂停，169条未启动，正式评分仍0/720。并行只读执行修复d8253229已保留；本轮正式采用补参夹具、测试模块命名／严格类型及冻结文档修正，源码53878b30…：隔离2363项相关软件检查零失败／跳过，正式仓库65项补参／冻结复验通过，全仓mypy1985源零错误，20份S0冻结来源保持原校验值，259份History对当前源码严格Replay通过。旧全量回归10252在8174通过／8失败后为采用已验证继任修复而明确中断；失败和未执行范围保留，不能签作全量通过。旧增量类型缓存造成的25条解析错误及其原缓存保留，空缓存的精确CI命令和独立非增量全仓检查均通过。依赖、锁、规则、720范围和500／100／30／1元上限保持。旧模型关闭API35706已按精确PID停止、退出143，模型和Worker关闭，原七项基础服务／数据保留；待新源码运行包与原资产规则核验后复测N02→N07并继续完整批次。完整720、发布／正式Task、剩余S6／完整S7及另行授权S8仍待完成。 [本轮原件与验证](tasks/evidence/m3_qualified_software_corrections_20261109.json)。 新源码实检另确认旧候选的Workflow v3与并行实现校验值不同，正常权威已在0 Run／0模型时阻断；已补齐执行辅助文件进入实现摘要，36项目录／绑定检查与1986源严格类型通过。当前API220已停止（退出143），待登记Workflow v4并在原3员工下生成4个候选；不覆盖旧版本或降低检查。[执行绑定接续证据](tasks/evidence/m3_workflow_deployment_read_helper_identity_20261109.json)。

[准入修复](tasks/evidence/m3_total_task_availability_fix_20261105.json)的82项检查及真实Run创建已通过；原账本和原子预留不变。原13714项Python、962项PostgreSQL、27份M3 History和21项M2兼容结果保留各自来源，不代替最终S7。[真实界面入口](http://127.0.0.1:52219/account)已只读核验24名员工并截图。

详细进度见[验收推进状态](tasks/GridCrew_M3_验收推进状态_20261104.md)、[容量与接续记录](tasks/GridCrew_M3_4096容量采用与真实验收接续记录_20261105.md)。既往145项中断、软件范围和失败原件均保留；尚需完整720正式评分、浏览器发布／正式Task闭环及剩余S6／S7，S8另行授权。

## 工作基线

1. [AGENTS.md](../AGENTS.md)、[任务索引](tasks/index.md)。
2. [M3任务书](tasks/GridCrew_M3_数字员工装配与Agent运行时正式任务书.md)、[已批准最小执行方案](tasks/GridCrew_M3_真实验收最小执行方案.md)。
3. [架构索引](architecture/index.md)、[ADR-014](architecture/adr/ADR-014-m3-usage-based-acceptance.md)。
4. 按需查[产品资料](product/index.md)、[M2→M3交接](baseline/M2_M3_BASELINE_HANDOFF.md)、[开发指南](development/index.md)、[运行手册](runbooks/index.md)。

## 历史

[本次开工前索引](index_history_20261104_start.md)保留旧状态及前轮证据；[更早索引](index_history_20261102.md)继续保留。历史中的“未授权／未运行”仅描述对应时点，不覆盖后续明确授权和实际执行。
