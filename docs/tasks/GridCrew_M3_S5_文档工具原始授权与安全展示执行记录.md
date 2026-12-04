# M3 S5 文档工具原始授权与安全展示执行记录

日期：2026-10-23。基线：`0af162dd60035cd6980e71673ff4f1e83a66b740`；分支：`codex/m3-limited-parallel-20261004`。

本轮推进已批准的 M3 软件实现，接通文档读取 Tool 的原始授权取证及历史判定。M3 尚未验收；本记录不替代真实模型、数据库和浏览器验收。此前 156 项数据库复验、0053 迁移和一次替代校准已经执行，不重复运行或登记资金。

## 实现与范围

- 正式文档 Tool 在凭据解析后的实际发送入口，保存完整 IAM 检查、固定 Release／数据范围策略／Connector 环境及实际资源属性。直接 Tool 与 Skill 内嵌 Tool 共用现有授权服务，Temporal 仍是生命周期权威。
- 新 dispatch 带发送协议标记。旧无标记 dispatch 不补证发送；确定身份的授权 Evidence 只能提交一次，重复授权拒绝，未收到响应也不能因此重发。授权原件只证明发送准入，真实响应、服务日志和成果仍另行核验。
- 私有原件写入和读回后，重新加载来源并验证执行主体、原生尝试、目标、权限及独立采集身份。最终 Task 显式刷新，防止同一 SQL session 的旧缓存掩盖归属／范围变化；Evidence、Audit、Outbox 在原 Task 锁内同事务提交。该检查不声称跨数据库、Temporal 和网络 I/O 的原子快照。
- 保留所有重复检查，不删减捕获内容。Tool IAM 原件上限 512 KiB、整体 1 MiB，最多 2048 checks／256 snapshots；旧模型捕获的 256 KiB 限额未改。超限或当前权限变化拒绝发送。
- 评测来源从原 Task 的完整 dispatch 清单读取确定身份的授权原件，包含失败和没有结果的 dispatch；孤儿 Evidence 拒绝。读取前后与最终返回均核验当前读取权限及原 SQL／Evidence，不能用今天的执行授权覆盖过去。
- 独立重放从原请求和固定依赖闭包推导必需动作，检查原 IAM、两个选定策略组和最终共享授权快照。原评估器不可用仍未知；结构可归属的原明确拒绝保留为失败。固定资源、参数来源材料化、原远端传输和全部隐私面各自取证，不能从本轮检查升格全例通过。
- 修复普通 Evidence 列表／详情遗漏模型授权私有投影的问题，同时为新 Tool 授权提供安全摘要。对象路径、受控凭据引用、原权限条件不进入普通响应；损坏私有记录返回 unavailable。普通创建禁止冒充运行时授权来源，合法自定义 Evidence 行为保留。

## 修改文件

授权原件与重放：

- [新契约](../../packages/py/contracts/src/gridcrew_contracts/tool_authorizations.py)、[dispatch 协议](../../packages/py/contracts/src/gridcrew_contracts/document_tool_dispatches.py)、[历史来源契约](../../packages/py/contracts/src/gridcrew_contracts/evaluation_capabilities.py)。
- [原始权限重放](../../packages/py/application/src/gridcrew_application/historical_tool_authorization.py)、[判定来源绑定](../../packages/py/application/src/gridcrew_application/evaluation_tool_authorizations.py)、[案例判定](../../packages/py/application/src/gridcrew_application/evaluation_case_judgments.py)。
- [私有写入器](../../packages/py/persistence/src/gridcrew_persistence/tool_authorizations.py)、[发送门禁](../../packages/py/persistence/src/gridcrew_persistence/document_tool_dispatches.py)、[历史读取器](../../packages/py/persistence/src/gridcrew_persistence/historical_tool_authorizations.py)、[完整能力清单](../../packages/py/persistence/src/gridcrew_persistence/evaluation_capability_sources.py)。

生产接线与接口保护：

- [应用端口](../../packages/py/application/src/gridcrew_application/task_document_tools.py)、[Gateway](../../packages/py/tool_gateway/src/gridcrew_tool_gateway/task_document_gateway.py)、[Tool Worker](../../workers/tool/src/gridcrew_worker_tool/capability_factory.py)、[Agent 评测工厂](../../workers/agent/src/gridcrew_worker_agent/evaluation_sources.py)、[API 评测工厂](../../apps/api/src/gridcrew_api/evaluation_reads.py)。
- [Evidence 安全投影](../../apps/api/src/gridcrew_api/private_evidence.py)、[受控创建边界](../../packages/py/application/src/gridcrew_application/artifacts.py)。

新增测试：[写入与发送](../../tests/test_m3_tool_authorizations.py)、[独立重放](../../tests/test_m3_tool_authorization_replay.py)、[当前权限与历史读取](../../tests/test_m3_tool_authorization_reads.py)、[案例判定](../../tests/test_m3_tool_authorization_judgments.py)、[真实 ASGI 展示与创建边界](../../apps/api/tests/test_private_authorization_evidence_http.py)、[生产组合 fixture](../../tests/fixtures/m3_tool_authorizations.py)。文档／发布／历史来源 fixture 和既有成果／Citation 测试同步区分新增授权 Evidence 与成果 Evidence，失败仍保留已经提交的发送准入原件。

完整文件 SHA、测试原件与终态见[验证索引](evidence/m3_s5_document_tool_authorizations_20261023.json)。

## 验证结果

最终统一回归绑定同一源码指纹 `c9faa03e9bbfd445c108b71b274afac39f0556aeda3a41c6081143284e028a21`，各命令前后源码一致：

- 16 份相关文件：**343 通过**，2 项按 integration／e2e 选择排除，不计通过；0 失败／跳过。实际耗时约 353 秒。
- 三份临时回环 HTTP 集成文件：**77 通过**；0 失败／跳过，约 64 秒。与前组不同用例，合计 **420 项通过**，不是整仓全量验收。
- 整仓 mypy：1347 源文件通过；Ruff 静态与 1745 文件格式通过；OpenAPI／TypeScript 可重现、无需更新。S0 冻结 20 来源、2281 个候选文件密钥扫描通过；严格基线的 Word／原型／归档／链接复核通过。
- 开发阶段读侧 85 项、写侧 30 项、重放 28 项、接口 39 项包含在上述回归中，不重复累计。

完整基线链接验证先因本记录引用的验证索引尚未写入而失败，原输出保留；索引补齐后严格复核通过，原失败和最终结果均见验证索引。

原失败保留：读侧首批 17 通过／1 失败，真实嵌套捕获约 298 KiB 超出复用序列化的 256 KiB；改为上述 Tool 专用有界序列化，未删 checks 或扩大模型限制。临时回环测试首次在沙箱内绑定随机端口受限，3 项 setup error；后续仅针对同三份测试使用经自动审批允许的自有临时回环服务，不访问原环境、Docker 或真实模型。它们仍是 SQL／原生／对象存储使用明确软件端口的集成测试。

## 遗留问题与下一步

`privacy_and_scope` 仍只能据已知违规记失败，其他保持未知；`full_privacy_and_scope=not_established`，不签发发布资格。File Tool、发布 preview／lookup／write、人类审批原始授权和交付面尚需分别补齐；全进程 stdout／stderr、重启分段、OTLP 实际出口、丢弃／采样／flush 和下载／导出完整取证仍待实现。

本轮没有数据库迁移，没有运行真实模型、调整预算、启动前端／普通 Worker 或改动原持久服务。原有新一次存储探针与校准确认继续保持待回复；本轮已将原未使用请求离线绑定到当前源码，包为 `.tools/m3-calibration-package-20261022/storage-fix-document-authorization-final/`，准备计划 SHA 为 `55839fb550bb918a5f12dfbdcfbff5edb6d287c02397947b2c1e5cba24d93157`。原请求、66 字节探针、2 Task／8 请求／2 元及旧 2 元占用均未变；原包保留，刷新过程禁止网络、子进程和凭据读取，默认审阅仍关闭实际运行。

下一步继续上述独立实现，并将本轮 SQL 发送门禁纳入下一次具备相应许可的数据库复验；真实 S3、S4—S5 三轮评测、S6—S7 与 S8 单独授权边界均未被本轮软件结果代替。
