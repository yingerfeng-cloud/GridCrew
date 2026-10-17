# GridCrew M3 S4 Agent 人工审批轮次执行记录

日期：2026-10-17；输入 `8c2304fe4a8b5c8857face5ac95742ed94bad380`；分支 `codex/m3-limited-parallel-20261004`。上一轮审批主题准备已提交，是实际进展；本轮推进原人工审批内核的主题消费，目标保持活动。

## 修改与真实边界

新增类型化子流程输入、准备引用原生身份/风险摘要、当前父子/Activity 证明与受保护来源重验。原 `HumanApprovalWorkflow`、审批存储和控制 Worker 消费 Agent 主题，原轮次、决定、条件目录、timer、回执和取消规则继续使用。登记和决定有原子 Audit/Outbox，最终撤权/取消可回滚；M2 文件交付载荷没有填假 checksum。技术与事件见[架构增量](../architecture/M3_Agent人工审批轮次增量_20261017.md)。

正式 Task 尚未调度这一新链路，也没有批准后执行许可。探针的父流程为准入探针；实际主题生产/消费者和原人工子 Workflow 运行，SQL/IAM/blob、模型响应、预算与其他未运行端口明确为替身。没有真实模型、数据库或客户工具验收，没有新依赖、迁移、公开 API 或第二内核。

## 验证与失败

定向 **102 passed / 7.31s**，涵盖真实捕获来源读取/语义重验、原轮次/命令/条件/回执、变更与撤权、最终取消/Outbox 故障回滚、原生父子关系与无法核验的拒绝。五个 Python wheel 离线构建，13 个修改生产模块与安装包字节相同。Mypy 824 源、Ruff/格式 1,047 文件、公开 OpenAPI/TypeScript 字节复现、冻结 20 源和离线锁检查通过；最终完整软件回归 **3,647 passed / 373 deselected / 0 skipped / 352.79s**，比输入提交净增 57 个软件案例，另一个原软件取消案例转入实际服务专项。新增 58 个软件案例的断言保持；373 项 integration/e2e 中，本轮实际 CLI 另验 4 项，其余 369 项未运行。五个 SDK 人工审批案例包含在软件回归中，逐个严格 Replay 无额外来源/登记 I/O；有 1 条既有 Starlette/AnyIO 弃用警告。

SDK 首次审批探针发现 Replay 的即时 build 为空；改为从实际准备回执携带已存 binding，未使用配置补值。随后发现 Replayer 默认 `ReplayNamespace` 与实际执行命名空间不符，设置实际命名空间后复验。超时探针又发现父 Query 时间未随子 timer 前进；改用子 Activity 的实际时间戳后，批准、要求修改、超时、取消和篡改案例通过并严格 Replay。

SDK 重启探针实测父 Query 返回 `Timeout expired`，批准被拒绝。进一步诊断中，将错误假设为 build 字段校验、将 RPC 状态假设为 DEADLINE_EXCEEDED 的断言失败；实际桥返回 CANCELLED。根因未完全定位，这些失败保留，不记通过或跳过。该环境不作正向重启证明；使用 SHA 锁定缓存 CLI 的实际 Temporal 内存服务，保持原人工链路验证重启和 Replay，并由独立故障测试证明 Query/Describe 不可核验时拒绝。

完整软件首次 **3,647 passed / 1 failed / 372 deselected / 404.19s**，原有补参取消场景超时，服务日志出现 `ACTIVITY_UNKNOWN for scheduledEventId=37`。原代码单独复现 **1 passed / 6 deselected / 1.71s**，没有据此把全库失败改成通过。保留早到取消的触发时机、12 秒界限与全部断言，将该场景改由实际 CLI 服务验证；最终实际 CLI 合取 **4 passed / 9 deselected / 23.43s**，包括两项原 Task 跨 Run/旧命令/登记取消、原样的补参早到取消和人工子流程跨 Worker 重启；严格 Replay 无重复 I/O。其后重新运行完整软件得到上述 3,647 项通过，首次红色结果保留。其余 integration/e2e 不因软件通过而视为通过。

初轮软件失败还包括测试替身把模型 receipt 列表当作命令 receipt、整行 chain 查询返回了代际整数、缺少 add_all；修复替身后，真实生产校验保持。类型失败包括不存在的 Task trace 字段、SDK result_type 的类型别名、测试覆写签名/类型与 Any 返回；已修正。格式/import 初检失败保留。

逐源 SHA、构建和原日志索引见[机器记录](evidence/m3_s4_approval_rounds_20261017.json)。最终严格文档/Word/原型/归档及密钥检查、各源和日志 SHA 均收录在机器记录；没有把局部通过标为整阶段验收。

## 遗留与下一步

接通受保护审批详情和实际指派入口，落实人工等待的剩余自动时限、批准/条件的独立消费与 Gateway 最终核验，再启用正式 Task 调度；要求修改、升级接手、接管和真实预览写入继续推进。S4、M3-12/M3-15/M3-22、真实模型/三轮评测、部署恢复及 24 项最终验收未整项通过。

M2 产品/验收标签/资料及冻结源保持；Docker/PostgreSQL、前端与预览后台继续暂缓。本轮未读取真实凭据、未请求供应商或客户系统，真实模型生成 0，累计真实生成仍为 0。500/100/30/1 元预算及 S8 另行授权保持。
