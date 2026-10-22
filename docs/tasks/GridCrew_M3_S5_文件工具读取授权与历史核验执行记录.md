# M3 S5 文件工具读取授权与历史核验执行记录

日期：2026-10-23。基线：`df3dcd23b0652a079b614f3c2c25febe7501784e`；分支：`codex/m3-limited-parallel-20261004`。

本轮继续已批准的 M3 实施，补齐 File Tool 在实际文件读取前的原始授权及历史核验。此前获准的 156 项数据库复验、0053 迁移和一次替代校准已经执行；本轮不重复运行、登记资金或释放原占款。完整 M3 仍未验收。

## 实现与边界

- 直接 File Tool 和 Skill 内嵌 File Tool 在同一 Gateway、原 Task／原生尝试下执行。新增协议标记和一次性授权 Evidence；旧无标记的 dispatch 不能补证后再次读取，已消费授权不能复用。
- 在 `ArtifactService.download_bounded` 的真实对象 GET 之前提供内部复核回调。每次检查都重新取得原范围和指定版本、验证存储／扫描资格并检查当前下载权限。调用方必须完成检查，空回调、检查失败后吞异常、并发或逃逸后再调用均拒绝；HTTP 没有新增授权参数。
- 私有授权原件写入、读回后，在原 Task 锁下再次加载固定 Release、数据范围策略及 Skill／Tool 闭包，复查原生尝试和当前权限，再调用上述真实下载检查。原源与完整授权必须相同，独立采集身份及刷新后的 Task 归属再次核对，Evidence／Audit／Outbox 同事务提交后才进入 GET。
- 原件记录实际 Artifact 范围／状态及指定 Version 的 key、SHA、大小、媒体类型、扫描／存储状态、创建者。原始检查的末项明确绑定下载内部的 `artifact:download`，该权限快照必须同时覆盖执行者全部必需最终动作；早期同名检查或其他主体的允许不能替代。
- 保留既有 GET 后围栏：读取期间撤权、范围或指定版本变化时拒绝返回内容。本轮历史原件证明的是读取准入，不证明物理 GET 已发生或成功，也不声称 IAM、数据库、Temporal 与对象 GET 之间具有分布式原子快照。
- 历史评测从完整 File／Document dispatch 清单读取授权原件，包含失败、无结果及孤儿记录检测。读取原件前后使用当前读取权限；原件实际捕获的执行者及依赖读取检查独立重放。未知评估器保持未知，结构可归属的原拒绝保留失败，不能由今天的授权洗白。采集／归档自身的 Evidence:create/read 当前检查位于捕获范围外，本轮尚不证明这些动作的完整历史授权。
- File／Document／Model 授权 Evidence 在普通列表／详情中仅展示类型校验后的安全摘要，错误或额外字段返回 unavailable；对象路径、权限原件不进入响应。普通创建不能冒充 File 授权来源。整体 `privacy_and_scope` 仍不因本轮通过而升格，发布资格不签发。

## 容量问题与修正

组合回归发现：真实生产组合代码经软件 SQL／原生／对象存储端口执行时，发布前置 File 核验产生 **1,835 个检查、5 份快照、985,553 字节 IAM、1,004,566 字节完整原件**。复用文档工具的 512 KiB IAM 上限导致读取前拒绝，原失败和计量记录保留。

File 专用限额调整为 IAM 1 MiB／整体 2 MiB，仍保留 2,048 checks／256 snapshots、严格 JSON 深度／节点上限和完整逐项重放；超限拒绝，不删重复检查。文档工具的 512 KiB／1 MiB、模型捕获的 256 KiB 及所有预算／模型请求上限保持。共用辅助函数只接受明确列举的限额，默认值不变。这是原始证据的有界容量修正，不增加工具执行权或新的工作流内核。

容量修正后的组合测试又正确发现软件 fixture 的政策读取端口只有最终检查、没有执行真实 IAM 读取。已让该端口调用现有 AuthorizationService，保持原权限集合与重放规则；修正后的完整原件包含 1,865 条检查／5 份快照，两次实际捕获与持久化 IAM 逐项相同并全部重放通过。原失败和修正后完整发布组合通过记录均保留。不是为通过测试补写允许记录。

## 修改文件

- [File 授权契约](../../packages/py/contracts/src/gridcrew_contracts/file_tool_authorizations.py)、[dispatch 标记](../../packages/py/contracts/src/gridcrew_contracts/file_tool_dispatches.py)、[内部读取端口](../../packages/py/application/src/gridcrew_application/task_file_tools.py)。
- [真实下载边界](../../packages/py/application/src/gridcrew_application/artifacts.py)、[Gateway](../../packages/py/tool_gateway/src/gridcrew_tool_gateway/platform_tools.py)、[一次性门禁](../../packages/py/persistence/src/gridcrew_persistence/file_tool_dispatches.py)、[原件写入](../../packages/py/persistence/src/gridcrew_persistence/file_tool_authorizations.py)、[Tool Worker 接线](../../workers/tool/src/gridcrew_worker_tool/capability_factory.py)。
- [File 历史重放](../../packages/py/application/src/gridcrew_application/historical_file_tool_authorization.py)、[共用 IAM 重放](../../packages/py/application/src/gridcrew_application/historical_tool_authorization.py)、[受保护历史读取](../../packages/py/persistence/src/gridcrew_persistence/historical_file_tool_authorizations.py)、[完整清单](../../packages/py/persistence/src/gridcrew_persistence/evaluation_capability_sources.py)、[判定绑定](../../packages/py/application/src/gridcrew_application/evaluation_tool_authorizations.py)、[案例指纹](../../packages/py/application/src/gridcrew_application/evaluation_case_judgments.py)。
- [Evidence 展示](../../apps/api/src/gridcrew_api/private_evidence.py)、[共用有界捕获／读取](../../packages/py/persistence/src/gridcrew_persistence/tool_authorizations.py)，及对应新测试、原 File／Skill／发布组合 fixture 和结果断言。

完整修改文件、SHA、命令、实际退出码及测试原件见[验证索引](evidence/m3_s5_file_tool_authorizations_20261023.json)。

## 验证结果

- 19 份相关测试文件共 **600 项唯一用例通过，0 失败／跳过／异常**，涵盖文件准入、原件写读、独立重放、安全展示及 File／Skill／发布组合。此为定向软件验证，不是整仓回归，也未运行真实 PostgreSQL／Temporal／对象存储／模型。
- 上述批次来源为 `b1aeeeea5db9a80e68efdb07e088528c5e536185690ee4a670d239042822f93e`，期间来源保持。随后全仓类型检查发现测试引用了未显式导出的模块别名；仅将该测试改为直接导入同一辅助函数，生产代码未变。源清单逐文件核验只有 `tests/test_m3_file_tool_authorization_replay.py` 变化，最终来源 **`f929bee3636b5b96c2b8e8387865ca522a34a45886795ea3e8ca0f1ace5fca6c`** 下重跑该文件全部 **36 项通过**，与前批节点一一对应，数量不重复累加。
- 最终来源的全仓 Ruff、1,756 文件格式、1,356 源类型、生成 OpenAPI／TypeScript 契约及 S0 20 份冻结来源检查通过。测试有一项既有 Starlette／AnyIO 弃用警告，无跳过；完整运行门禁未据此签发。
- 严格项目基线检查通过，包含来源哈希、任务权威、文档链接、DOCX／原型及归档核验；没有修改已批准 S0 冻结来源。
- 首次定向批次曾在最后一次测试编辑落盘前启动，来源发生变化，已停止本轮自己创建的测试进程组，保留原输出且不计通过项；稳定来源下重新完整执行得到上述 600 项结果。容量、软件政策读取及测试类型导入的原失败均保留，不隐藏或改写为成功。
- 全仓 2,292 份候选文件的密钥模式扫描通过；另对本轮 31 份 Python 源码／测试只读检查，未发现真实凭据或客户原数据。所有执行记录与准备材料保持密钥引用，不包含密钥值。

同一尚未使用的 `c4f121cd-0c2f-4b8f-9c52-d427cef7c13a` 校准准备请求已离线绑定最终源码；新目录 `storage-fix-file-authorization-final` 的计划 SHA 为 `1d8a9b2a3e3f85f09251460631109c457f0480295660c7f8080c1da71095e70a`。只更新来源与目录引用，原对象／身份／预算、66 字节探针及最多 2 Task／8 请求／2 元范围保持，旧包原样留存；未执行存储、资金或模型动作。具体见[原接续方案](GridCrew_M3_S3_本机存储修复与校准接续方案.md)。

## 遗留与下一步

本轮没有数据库迁移、真实模型请求、原桶探针、前端或普通 Worker 启动；上述新 SQL 原子路径仍需后续获准的真实 PostgreSQL 复验。原确认中的新一次存储探针／有界校准保持原请求与范围，不重复发问。

继续补齐发布 preview／lookup／write、人类审批、交付及采集／归档自身的原始授权；所有所属进程日志、Trace、重启分段、采样／丢弃／flush 与下载／导出完整覆盖仍待实现。真实 S3 主备／计量、S4—S5 三轮评测、业务浏览器、S6—S7 门禁及另行授权的 S8 均不能由本轮软件结果代替。
