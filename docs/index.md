# GridCrew 文档索引

**M3仍在S5，尚未验收，正式评分0。** 首批真实Run已180／180原生终止（31完成、13取消、136失败，含预设拒绝；不是案例通过数）。严格归档遇OTLP收尾响应容量缺陷，未能写入正式评分；原始失败和缺失关闭证据保持，不补写通过。

已采用有限16MiB收尾修复：本批原件的8项实际gRPC对照、30项相关回归通过；两实现脚本及新增测试strict类型通过。修复验证0模型请求。S06任务限制与真实故障观察已区分，新治理v5及205项回归通过；N10为租户ID抄录错误，服务端正确拒绝，按原正常路由门槛计分。接续先核对3项S06再放行其余任务；旧runtime32与计划须刷新。

本地[界面入口](http://127.0.0.1:52219/account)已恢复，单API运行，模型和业务Worker关闭。前端565项测试、Lint／类型／构建通过；独立副本的完整Python回归仍在执行，不能记作S7通过。原500／100／30／1元预算及未知占款保持。完整评分、业务浏览器闭环、S6／S7仍待完成，S8另行授权。

当前状态以[180项执行与收尾记录](tasks/GridCrew_M3_S5_180项执行与采集收尾故障记录_20261104.md)和[本次证据索引](tasks/evidence/m3_s5_terminal180_and_otlp_control_fix_20261104.json)为准；[累积记录](tasks/GridCrew_M3_S5_真实评测输入与开工采集接续记录_20261104.md)保留旧时点，不代表当前仍在重试旧单例。

最新[决策修正与复验记录](tasks/GridCrew_M3_S5_决策边界修正与定向复验_20261104.md)包含N02／N10原件、Trace定向复验和统一软件入口采用边界。

## 工作基线

1. [AGENTS.md](../AGENTS.md)、[任务索引](tasks/index.md)。
2. [M3任务书](tasks/GridCrew_M3_数字员工装配与Agent运行时正式任务书.md)、[已批准最小执行方案](tasks/GridCrew_M3_真实验收最小执行方案.md)。
3. [架构索引](architecture/index.md)、[ADR-014](architecture/adr/ADR-014-m3-usage-based-acceptance.md)。
4. 按需查[产品资料](product/index.md)、[M2→M3交接](baseline/M2_M3_BASELINE_HANDOFF.md)、[开发指南](development/index.md)、[运行手册](runbooks/index.md)。

## 历史

[本次开工前索引](index_history_20261104_start.md)保留旧状态及前轮证据；[更早索引](index_history_20261102.md)继续保留。历史中的“未授权／未运行”仅描述对应时点，不覆盖后续明确授权和实际执行。
