# GridCrew 文档索引

**当前：M3 仍在 S5，正式评分 0／720，尚未验收。** 受验产品为 `b90cd36f`（源码指纹 `558ea9a1…`），M2 产品接续关系保持。

**当前已验证：** 同一新克隆的 16,175 项软件选择通过；当前代码对 196 份真实 History 严格 Replay 全部通过；三类岗位的真实浏览器装配全部通过，覆盖保存、刷新续编、并发修订拒绝、候选冻结回读及发布前阻断。未完成正式发布、入职和正式 Task 浏览器闭环。

**模型停点：** 新 Run `d3132e5d-7224-5378-9dfd-76850f49bf9f` 的首条 N02 在连接阶段出现 `ConnectError`，未取得提供方 HTTP 回执；该 Task 原生 FAILED，179 项未启动，未知回执保留，未人工改写用量、释放占款或重发原请求。控制器 16705 已正常退出，不得重启或据旧进程记录重复执行。

**工程停点：** 质量检查与空库迁移已通过，随后锁定 Temporal UI 镜像下载 TLS 超时；经现有本机代理的独立官方注册表读取也连接超时。原临时测试项目已精确收尾，原有容器／卷／网络前后完全一致；保留当前新克隆和已通过日志，不重复软件检查。完整 S7 未通过。

详见[当前实证](tasks/evidence/m3_b90_browser_and_network_stop_20261112.json)。恢复稳定外网连接后继续真实评测、发布闭环、剩余 S6／S7 和 24 项联合判定；S8 另行授权。模型与 Worker 当前关闭；[真实界面预览](http://127.0.0.1:52219/account?view=employees)已恢复。

[本轮前索引原文](index_history_20261112_before_b90_browser.md)保留历史状态；旧“待运行／进行中”不覆盖上述当前结果。

## 工作基线

1. [AGENTS.md](../AGENTS.md)、[任务索引](tasks/index.md)。
2. [M3任务书](tasks/GridCrew_M3_数字员工装配与Agent运行时正式任务书.md)、[已批准最小执行方案](tasks/GridCrew_M3_真实验收最小执行方案.md)。
3. [架构索引](architecture/index.md)、[ADR-014](architecture/adr/ADR-014-m3-usage-based-acceptance.md)。
4. 按需查[产品资料](product/index.md)、[M2→M3交接](baseline/M2_M3_BASELINE_HANDOFF.md)、[开发指南](development/index.md)、[运行手册](runbooks/index.md)。

## 历史

[本次开工前索引](index_history_20261104_start.md)保留旧状态及前轮证据；[更早索引](index_history_20261102.md)继续保留。历史中的“未授权／未运行”仅描述对应时点，不覆盖后续明确授权和实际执行。
