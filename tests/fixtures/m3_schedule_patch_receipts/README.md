# M3 原生 Schedule 接收回执向量

这些 JSON 是 `tests/test_m3_schedule_native_receipts.py` 在隔离的本机 Temporal CLI 1.8.3 / Server 1.31.2 上实际取得的原件；复制时没有改写历史、身份、时间或命令。原始文件、字节数及 SHA-256 见 `fixture-index.json`。离线测试替代历史查询端口，不能冒充本轮又发出了真实 RPC。

`direct` 验证原触发和补跑已被接收、返回丢失后，撤权及命令过期仍可只读确认。补跑被真实重叠策略跳过，没有新增执行。`continued` 还在自建服务降低 Continue-as-New 建议阈值，以公开 Schedule 暂停 API 推动原生历史自然续代；生产观察器仅查询历史，不调用内部 Signal。

`native-results` 中原始命令与配置来自明确的 SQL/IAM/发布软件端口；原生 History、重叠跳过、续代及接收证明来自真实 Temporal。没有运行 Task 业务 Worker、模型、PostgreSQL、Docker、浏览器或预览，不能据此宣布完整业务验收通过。原生系统工作流格式属于锁定版本的兼容适配；不支持、超界或已过保留期的来源继续保持未知。
