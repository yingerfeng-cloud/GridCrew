# M2 实施证据索引

- [S6 最终合取引用](m2_s6_final_gate_references.json)：当前源码工程469 Python/15前端、12文件41项真实组合、四状态业务恢复1项、八份历史18项离线门禁、当前源码SHA与资源核对。S6阶段门禁通过、待单独提交；S7/S8/M3未开始，不是候选冻结或独立验收。
- [S6 2026-09-28 真实接续运行引用](m2_s6_runtime_references.json)：46 项修复后集成组合的自有 fixture；仅脱敏执行标识和链，不是 History 归档、候选冻结或 S8 独立验收。
- 四类实际历史及各自 manifest：[`tests/fixtures/m2_history/`](../../../tests/fixtures/m2_history/)；8 份真实父子 History，含现场等待与 S5→S6 同 Run 接续。安全/来源/离线门禁说明见 [History 手册](../../runbooks/M2_HISTORY_REPLAY.md)，不是灾备恢复或 S8 结论。
- 决策、命令、失败/修复、验证和未完成项见 [M2 实施计划](../GridCrew_M2_实施计划.md)第 13 节。
- [S6 Worker 健康原生运行引用](m2_s6_worker_health_references.json)：新自有 namespace 的三个入口原生 smoke，含首轮真实失败和后续完成；只有执行引用，不含载荷/凭据，不是业务 Task、History 归档、协调恢复或冻结候选证据。运行保障实证见 [Worker 健康手册](../../runbooks/M2_WORKER_HEALTH.md)。
- [S6 四库存储协调恢复引用](m2_s6_persistence_restore_references.json)：当前全新源/空目标的四库事实/权限/S3、原技术Run恢复/续跑/Replay与暂停计划，含真实ACL/启动失败及保留环境。0个GridCrew业务Task，非四状态业务恢复、业务RTO或M2-17/S6合取通过；完整敏感介质不入Git，顺序与边界见[协调恢复手册](../../runbooks/M2_COORDINATED_RESTORE.md)。
- [S6 四状态业务恢复接续引用](m2_s6_business_restore_references.json)：第九原前置环境的实际四状态原Task恢复已通过，含人类OIDC/权限拒绝/原成果/9个Replay/暂停计划与业务计时、历史失败及授权清理记录。最终S6合取已通过见上方新引用，候选尚未冻结；敏感数据、Token/完整History仅在仓库外私有介质。
