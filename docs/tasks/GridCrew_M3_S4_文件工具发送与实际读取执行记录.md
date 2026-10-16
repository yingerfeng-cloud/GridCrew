# M3 S4 文件工具发送与实际读取执行记录

日期：2026-10-16；输入提交 `20984fe`。承接[输出记录与前序回读](GridCrew_M3_S4_能力输出记录与前序回读执行记录.md)，实现文件 Tool 的受控发送记录和实际字节读取入口。遵守用户当前决定：前端、预览后台、Docker/PostgreSQL 均继续暂缓，真实模型调用和费用为 0。

## 修改文件与行为

- `contracts/file_tool_dispatches.py`、`application/task_file_tools.py`：新增内部文件发送事实、发送权持有对象和实际观测端口。事实绑定原 ToolCall/ToolCallAttempt/Task、具体能力与实现、原请求/Release/参数摘要、实际原生身份、主体、超时和时间。随机 owner token 只留进程内，repr 隐藏；数据库仅存其摘要，不进入请求、History、Evidence、Audit 或 Outbox。没有公开 API 或客户端授权标志。
- `persistence/file_tool_dispatch_models.py`、`file_tool_dispatches.py`：只接受实际文件 Tool，不能以 Skill、资料 Tool 或任意外部写入替代。先执行原参数/当前 IAM/Release/DataScopePolicy 检查，再复用原登记及真实尝试准入；事务内沿用 Task 共享锁，复查当前原生身份、原登记/待执行 operation、单调次数和实际父 Skill 尝试。最后刷新具体资源与一份当前权限快照，再原子保存不可变发送事实、Audit 和 Outbox。
- 同一原生尝试仅能首次申请发送；已有发送记录即返回明确的未决拒绝，不将 `admission.existing` 当作重发许可。中断、超时、取消、字节错误或结果丢失均保留原发送事实。确有新的受核验原生重试时，可在既有三次/operation、四次/Task 总额度内另行准入并重读这个只读文件；旧持有对象不能越过新的准入次数继续读。没有为不支持幂等的外部写入添加重发规则。
- `tool_gateway/platform_tools.py`：新增正式 Task 文件 Gateway，逐次申请上述持久发送并在提交后、实际读取前重新核验持有对象、原生身份和当前权限。复用诊断文件工具的字节校验实现，但使用独立正式 authority 与有界下载，不借用 diagnostic permit 作为运行来源。校验实际活动 Artifact/固定版本、clean/available、媒体类型/大小、实际下载 SHA、UTF-8 和 JSON，再由真实字节计算字符数与行数。超时覆盖发送后复核与 I/O；不支持有界存储时由既有 ArtifactService 拒绝，不能退回整块读取。
- 部署实现摘要纳入新的内部端口和发送契约源码。变更后的实现不再匹配此前固定的旧实现摘要；不得改写已有 Release、原决策或 History 以消除差异。默认 M3 执行工厂仍关闭，真实发布前需按既有版本治理重新固定候选。
- `0041_m3_file_tool_dispatches.py`：同租户登记/尝试/Task/主体 FK、每尝试唯一发送、插入来源图及 UPDATE/DELETE 不可变守卫；文件 Tool 结果必须关联同一次实际发送及对应参数/实现/原生身份。已有发送历史时拒绝降级。没有更新 Task 或 activity_operations 状态，也没有回填伪发送。ORM 注册、原生 catalog 检查准备、预览准备元数据的 head 同步到 0041；未执行预览脚本。

文件、源 SHA、检查结果与日志摘要见[机器记录](evidence/m3_s4_file_dispatch_20261016.json)。

## 验证结果

新增 17 项软件测试：15 项使用实际来源/IAM/登记/准入/发送服务及正式文件 Gateway，SQL、原生身份和对象存储边界为显式替身；2 项离线 ORM/迁移结构检查。验证直接/内嵌调用、一次发送与真实字节数量、重复拒绝、取消留痕、另一次原生重试计数、Audit 故障原子回滚、提交后撤权/原生身份/计数/摘要/持有 token/参数变化、真实返回字节不符、拒绝 Skill 与其他 Tool、旧发送 fencing 和最后探针中撤权。没有伪造结果表或成果成功。

专项 **133 passed**；完整后端软件 **2530 passed / 277 deselected**，85.35 秒，0 skip，1 个既有 Starlette 弃用提示。mypy **681 源文件**、Ruff、**683 文件**格式、OpenAPI/TypeScript 可复现和 S0 **20 源冻结**检查通过；contracts/application/persistence/tool-gateway 四包离线构建成功。新增 1 项 integration catalog 检查仅准备，数据库/e2e 未运行。完整 `upgrade head --sql` 已离线生成到 0041，不是 PostgreSQL 执行、trigger 正确性或并发证明。严格资料、安全和 wheel 字节核验见机器记录。

构造验证时发现测试错用了 Task 不存在的 status 字段，改为核验其版本/输入摘要以及原 operation 未应用；补齐下载替身的准确类型、显式导出与格式。首次专项 2 败/11 通过，修复后 17 项新增检查及完整回归均通过。几次精确补丁因格式化后的上下文不匹配被拒绝且没有写入，重读后应用；没有通过放宽生产校验消除失败。

最终自查补强参数摘要的 SQL JSON 类型守卫，防止 JSON null 绕过正则判断；随后两项离线 schema 检查通过并重新生成完整 SQL。严格资料基线、安全扫描 1194 个候选源、四包中六个生产模块的 wheel 字节核验、差异检查均通过。生产字节与 91 个第三方锁记录保持一致性，未运行数据库解析或约束实证。

本轮尚未把文件观测上传为输出 Artifact，也没有原子发布实际 Result/Evidence/活动关联，未将观测交回原 Task Activity 完成或设 Task 成功。没有实际运行 Worker/Gateway/数据库链路。上述软件验证不能签署真实 Fixture、工具完成或完整 Task 验收。

## 遗留与下一步

将正式 Gateway 的实际观测接入既有 M1 Artifact 上传及同事务 Result/Evidence/链接/Audit/Outbox 发布；持有对象用于核对真实发送来源，发布后的结果须经当前权限回读，避免恢复后重复调用或应用迟到结果。随后接入文件 Skill、资料 Connector 的真实服务回执、默认 Worker 和原 Task 交付。

真实模型账户/计价资产及主备/修复/费用验证、正向补参/审批/接管/Continue-As-New、三轮评测、发布与浏览器、原生数据库约束和并发仍待完成。没有读取、复制、输出、摘要或修改真实 `.env.m3`/Key。依赖锁及 91 个第三方记录保持，M3 未完成，24 项最终验收、500/100/30/1 元预算、S8 单独授权均不变。
