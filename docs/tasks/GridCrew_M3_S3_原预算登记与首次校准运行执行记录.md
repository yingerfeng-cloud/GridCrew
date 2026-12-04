# M3 S3 原预算登记与首次校准运行执行记录

日期：2026-10-22。输入 `f9e3b71e6290e5ffb9372be3a32f129b2ceb6806`，分支 `codex/m3-limited-parallel-20261004`，运行代码指纹 `b727a2d1945ea9696b33fbad7da2ad1c8e208ceea18d59324e9054ad26dbae35`。用户对[具体方案](GridCrew_M3_S3_原预算登记与首次校准运行方案.md)明确回复“允许原预算登记和这一次有界校准（推荐）”。同一原环境、原 API、原五项身份和预算上限保持；本次许可不开放前端、普通 Worker、正式模型或完整评测／发布。

## 原预算真实登记

在原库／OID `16388` 的 `gridcrew` 数据库，以原人类主体、固定键 `m3-funding-pool:enroll:v1` 和空正文发送一次登记。当前资金计划 SHA `69638f01473ccda0679bb9e7eb19b571b4bfcd14f3887ad913b1e566630a0a49`。

实际入口退出 0，`execution-d8c9d65a4d004b93a4e14dd64b981f6b.json` 为 `original_enrollment_verified`。API 原回执、原库 Pool、成功 Audit／Outbox、主体和正文摘要一致；原预算上限为 CNY 500／100／30／1 元。绑定唯一原来源 `.tools/m3-funding/m3-acceptance-v1.source.json`，不创建第二资金来源，不充值或重置额度。

登记前 Pool／Account／Reservation／TaskBinding／登记 Audit／Outbox 全为 0，登记后 Pool、登记 Audit／Outbox 各 1，Account／Reservation／TaskBinding 仍为 0。原账户与占款事实摘要未变。再次显式只读入口退出 0，已有来源／回执一致，没有再 POST；人类会话退出。

## 校准发送前核验

沿当前校准准备计划 SHA `10498926cb62cec3539d5ebaaba9db6cbf62e9aebf9b8e893a36a78fc801606b` 和原准备请求 `3f3548c3-17e2-43e8-8af7-96b85d29b3d1`。真实 `--inspect` 的 `execution-1362c3eeeac44fe38ad48c8f80d97474.json` 状态为 `observed_prerequisites_runtime_still_closed`，缺项为空；实际身份、四动作／原组织空间、Release、私有桶、唯一原资金及来源核对通过。此预检没有读取模型 Key、注册 Task 或启动 Worker。

## 本次运行状态

显式 `--run` 在 2026-10-22 11:48:53—11:49:00 UTC 失败，原回执 `execution-71fa855f93d24624a49d4e22863fe982.json` 记录 `IntegrityError`，包装器退出 1。已生成原严格计划与启动尝试标记，诊断 Worker 已进入原生轮询；异常后退出，没有自动重试。原日志与独立执行回执位于 `.tools/m3-calibration-package-20261022/approved-first-run/`。

原严格计划摘要 `21087c6b3d3b69489372b6c11f4ae6f697ab1c94da6cfc5e1b166094221c6601`；窗口为 11:48:58—12:03:58 UTC。该计划、内存凭据绑定 ID、物化文件及启动标记保留。失败后不重读模型 Key、不重建原快照，不把新运行冒充原运行恢复。

## 失败后的独立核对与原因

11:55:30—11:55:32 UTC，使用原数据库 `gridcrew`／OID `16388` 的只读事务核对：原 Pool 为 1；Task、校准 Run／Task／Send／Receipt／Stop、ActivityOperation、Dispatch、执行链／投影以及预算 Account／Reservation／Settlement／TaskBinding 均为 0。Temporal 对原父执行 ID 返回明确 `NOT_FOUND`，不是超时或本地文件推断。结合发送必须经过该原生执行及持久发送事实的入口，确认此次未发送模型请求、登记事务完整回滚，原预算登记保留。

原 PostgreSQL 在相同失败时间窗的日志命中了固定错误 `budget graph, counters or receipt history differs`。`0023_m3_model_budget` 的提交时约束只接受 `model_call → employee_release`；`0052` 的校准登记实际使用 `model_calibration → task`，却没有同步扩展这个约束。因此首次正确的校准占款也会被拒绝。此前 147 项数据库检查中，校准只覆盖结构与缺图拒绝，没有真实 `register_plan` 成功路径；这些通过结果不能证明本次装配可运行。

第一次只读核对因本机沙箱 socket 权限失败，未得到状态；取得本机只读工具权限后，上述原库／Temporal 核对完成。两次回执分别保留。日志只提取匹配源码的固定错误，不保存原 SQL 参数或密钥。

## 修复与接续准备

新增 `0053_m3_calibration_budget`，保留已执行的 0023／0052。它扩展同一个预算一致性函数，校准分支必须关联原不可变清单、真实 Task、摘要、原轮账户及一元预留；普通模型分支、四维计数与结算历史约束保持。存在校准事实时拒绝降级。

新增 9 项真实 PostgreSQL 用例，覆盖旧 0052 重现失败、0053 两 Task 原子成功／幂等、第二 Task 拒绝后全部回滚、非法用途／目标／摘要、计数篡改、无计划的裸校准占款，以及实际 store 的投影→输入→发送登记→首次回执／未知占款。这些用例使用明确的合成 IAM／native／blob 端口，不调用提供方；当前仅发现，尚未执行数据库。

当前 22 模块共 156 项数据库复验包已离线准备，新的运行准备请求 `42491e6b-477b-40c9-8e71-d417b3aaf4aa` 也已离线准备，尚未创建严格 Plan、读取模型 Key 或启动任何运行。具体接续范围见[修复复验与替代校准方案](GridCrew_M3_S3_预算约束修复复验与替代校准方案.md)。原许可明确不迁移原库、只运行一次，故原库应用 0053 和替代校准需该具体方案获准。

## 验证与后续边界

运行前同来源 253 项相关软件、mypy 1322 源、Ruff／格式、S0 冻结和严格资料检查通过，见[前一轮记录](GridCrew_M3_S3_独立执行身份真实登记与权限核验执行记录.md)。本轮未执行数据库复验或修改原库；新增迁移源文件，依赖锁、旧迁移及冻结来源保持。

最多 2 Task／8 请求／2 元预留计入原额度；任一未核验、失败或未知即停，不自动重发或新建清单。账单核验前实际费用未知；完整计量、主备、720 case-run、业务浏览器、S6—S7 和 S8 仍分别待完成。

当前修复来源 `415facaa660d4983449868184613f32d6da723b065f8bd976995a9a6731afc7f`：218 项相关软件全部通过，0 失败／skip／unexpected；mypy 1324 源及 Ruff／格式通过，156 项数据库仅发现。首次软件复验 217 通过／1 失败，原因是新增保留断言只对一侧去除了前导空格，修正后完整复验通过；原报告保留。S0 20 份冻结源、严格资料校验和密钥扫描通过，13 份历史原件、双锁及 0023／0052 原迁移字节不变。证据索引见[本次机器记录](evidence/m3_s3_first_calibration_failure_and_budget_fix_20261022.json)。
