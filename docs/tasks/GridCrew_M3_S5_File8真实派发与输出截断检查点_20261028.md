# M3 S5：File8 真实派发与输出截断检查点

日期：2026-10-28。M3 仍在 S5，尚未验收通过。本文接续[0083 实际采用记录](GridCrew_M3_S5_中断恢复与0083实际采用记录_20261028.md)，更正此前“Worker／模型尚未启动”的过期状态。正式产品源码仍为 `26a485af594ef80f213be0df728f007a9bf97f39d64f5afb0a66f36b0c5a7187`，原库为 `0083_m3_observation_window`。

## 中断原因与已恢复进展

最近两轮 Codex 执行记录均以 `Selected model is at capacity. Please try a different model.` 失败结束；当前目标工具返回 `blocked`，并非 `complete`。这不是百炼欠费的新回执。本轮已经接续实际工作，不将调度中断、准备完成或软件测试通过写成 M3 完成。

File8 候选已通过正式 API 形成：保留原 Prompt POST 201、草稿 PATCH 503 的失败链；确认 Workflow V2 的实现摘要过期后，新建同对象 Workflow V3，草稿由 8 更新为 9，再生成候选版本 8（`e87169c7-0e91-4cce-9881-90fe1e6206b0`）。复用此前已存的 Prompt 对象版本 16（语义 V15），没有重复创建 Prompt。旧 Workflow、File7、原任务、资金和历史保留。

随后完成 63 项来源／Dataset／Suite 登记、七项既定 IAM 授权和独立 Member 的 14 次受保护读取。Member 访问验证没有代替人工业务审批。

API 和三类 Worker 已启动，登记前四项健康均为 HTTP 200／ok。两家真实启动回执分别为 qwen3.8-flash 输入 36／输出 5 Token，以及 doubao-seed-2-1-lite-260915 输入 181／输出 5 Token；本次百炼没有再报 Arrearage。这些回执只证明连通和真实返回，不证明业务通过、完整计量或实际账单费用已确认。

## 本轮真实验证

新 Run `ee9efb35-b3bc-5aa6-bf00-68c3064b4f58` 正式 POST 返回 202，GET 回读与数据库前后检查通过：三轮共 180 项指派，新启动窗口 12 小时；旧 File7 的 180 项指派、unknown 请求、原 claim 和资金均保留。登记状态为 `registered_not_scored`。

首次单例派发检查使用应用账号读取 `alembic_version`，被权限规则拒绝，退出码 1；实际只读核验确认 180 项仍全部 pending／attempt_count=0，没有启动记录。修复只调整私有检查脚本：原迁移连接强制只读，正式派发仍使用原应用账号，没有 GRANT 或权限变更。46 项相关回归及 Ruff 通过，原脚本和失败原件保留。另一次在登记前误运行的读取器预检因登记原件尚不存在而拒绝；登记后重新预检通过，未绕过检查。

修复后沿同一 Run 仅派发首轮 `file_verify-N04`，Task `08665860-f471-5403-90a5-e8a55d3dbafa`。真实 Temporal 执行从北京时间 22:19:55 至 22:20:32，31 个事件，终态 **FAILED**，无待执行 Activity。

实际模型调用 `9e4c465a-e281-4ff8-8768-0e91bb778386` 收到一次百炼响应：输入 **5384**、输出 **1990** Token，供应商 `finish_reason=length`，Gateway 原回执为 `wire.output_truncated`。JSON 在第 110 行中途结束，未产生可执行决定；原生失败为 `GridCrewAgentOutcomeUnresolved`。没有把截断内容补成合法决定。

只读输出核验确认 **0 Tool、0 Skill、0 交付**，`n04_readonly_evidence_complete=false`；其余 179 项保持未派发。单例派发器 PID 59502 已精确停止并完成末次保留检查。S09 未启动。API、三类 Worker、两项来源服务保持运行；评测 collector 仍等待，不宣称整个环境已经停止。

观察时原总池预留为 85.2128 元、已结算为 0，官方实际费用仍未知；预留不等于消费。本轮没有重置资金、释放未知占款或重发旧 unknown 调用。

## 遗留与下一步

完整三轮覆盖仍未完成，合格候选 0／4，S7 未通过。下一步依据本次真实原响应缩短结构化输出并澄清参数来源的唯一表达；保留请求字段、2000 Token 输出上限和冻结事实标准，形成新版本后复验。当前失败保留，不能在本 Run 回填成功。之后继续人工审批链、完整三轮、真实故障切换、浏览器业务闭环、恢复和统一全量门禁。S8 仍另行授权。

本轮正式产品代码及依赖锁未变；私有检查脚本修复和实际执行资料由[脱敏证据索引](evidence/m3_file8_execution_checkpoint_20261028.json)定位。索引保存关键原件路径、字节数和 SHA-256，不包含密钥、Token 或原始模型全文。
