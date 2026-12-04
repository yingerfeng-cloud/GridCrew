# M3 S4 资料工具正式发送与 HTTP 回执执行记录

日期：2026-10-16；输入提交 `b0341af`。承接[文件 Skill](GridCrew_M3_S4_文件Skill执行与成果发布执行记录.md)，新增正式 Task 资料 Tool 的发送、当前目标核验与真实 HTTP 观测入口。前端/预览后台、Docker/PostgreSQL 继续暂缓，真实模型请求/费用为 0。

## 修改文件与行为

- 新增 `contracts/document_tool_dispatches.py` 与 `application/task_document_tools.py`：发送事实绑定原 ToolCall/operation/实际尝试/Task、请求/参数/Release/实现/Schema、具体 Connector/environment、受保护的已登记目标及摘要、稳定服务请求键、原生身份、主体、时间与期限。目标只含已批准的 loopback 合成协议和受控凭据引用，不含凭据值；私有持有 token、响应正文及输出在 repr 隐藏，不进入 History 或事件。
- 从文件发送器提取 `persistence/pending_tool_checks.py`，共用原登记/实际准入、最新次数、原请求和原生身份/父 Skill 尝试检查，文件发送保留原最后动作复核。没有另建计数器或任务内核。
- 新增 `persistence/document_tool_dispatches.py`：按原参数/当前 IAM/Release/DataScopePolicy 验证后，只接受实际资料 Tool 的唯一固定 Connector；真实版本/部署、活动环境、固定环境快照及当前目标目录必须相符。不是从模型读取 URL，也不把诊断许可换标签冒充正式执行。事务内沿用 Task 四次共享锁与每操作三次准入，原生身份和当前目标/权限再核验后，发送事实、Audit、Outbox 同事务追加。
- 每原生尝试仅有一次发送持有权；已有记录拒绝同次重发。真正新的只读原生重试另计次数，但服务 `operation_key` 保持原稳定 operation，不能通过换键重置身份或额度。提交后、解析凭据后和实际 HTTP 前都重新验证目标、权限与当前原生尝试。超时/错误可能留下未决发送事实，不伪造结果或 Task 成功。
- 新增 `tool_gateway/task_document_gateway.py`，并从既有诊断适配器提取私有有界 HTTP 读取函数：正式入口与诊断入口各自授权后共用传输。固定 canonical loopback、GET 路径、禁代理/重定向/压缩、无适配器暗重试、连接/请求期限和 98304 字节响应上限继续成立。验证输出 Schema、请求键、资料键/版本、Base64 解码实际长度与 SHA，返回原始响应字节及真实服务端回执/时间的进程内观测。凭据仅用于已登记目标的私有请求头，事实与日志不保存值。
- 新增 `0042_m3_document_dispatches.py` 和具体 ORM：同租户登记/尝试/Task/主体 FK、每尝试唯一、不允许改删；插入图核验真实原生准入、固定 Registry/Connector/环境快照及 Release 环境引用。资料 Tool 结果须有同次真实发送事实。存在历史时拒绝降级；没有更新 Task 或 activity_operations 状态。ORM 注册、原生 catalog 检查准备和离线预览 head 同步到 0042；未执行预览脚本。

源码与 SHA 见[机器记录](evidence/m3_s4_document_dispatch_20261016.json)。部署源码摘要更新，既有 Release/决策/History 不回写；没有新依赖或公开路由。

## 验证结果

新增 **20 项软件测试**：直接/内嵌调用、一次发送、真实准入次数与稳定请求键、提交后撤权/原生身份/计数/持有对象/目录变化、Audit 原子回滚、缺目标先拒绝、七种契约伪造、ORM/保存 DDL 与环境/Connector 守卫。新增 **22 项真实 HTTP 测试**，与原诊断入口 30 项合计 **52 passed**，10.34 秒；验证真实资料字节/原始 JSON/服务 UUID 回执、14 种响应故障、凭据解析中的三类变化、真实请求头、明确新原生重试及登记期限。没有 HTTP mock response。

HTTP 服务由测试创建独立监听端口和处理线程，流经真实 loopback socket；服务内容和请求日志可核对。SQL/原生身份、Registry/权限/环境为明确替身，**不证明真实数据库、Worker 或完整 Task 已完成**，也不是最终持久独立服务 Fixture 或三轮评测。新增 1 项 PostgreSQL catalog 检查仅准备；没有用它替代 Docker/数据库复验。

专项 **85 passed**，25.19 秒；完整后端软件 **2600 passed / 300 deselected**，108.63 秒，0 skip，1 个既有 Starlette 弃用提示。300 项未纳入该回归门禁，其中上面的真实 HTTP 项另行定向运行；原生数据库/e2e 仍未运行。mypy **699 源文件**、Ruff、**701 文件**格式、OpenAPI/TypeScript 可复现及 S0 **20 源冻结**通过。完整 `upgrade head --sql` 离线生成成功，不代表 PostgreSQL 解析/约束实证。四包构建及生产模块字节、91 个第三方锁不变、最终资料/安全核验见机器记录。

实现中修正了克隆迁移导致的 down_revision 名称、SQL 文本长行和类型/导入；这些在离线生成和最终回归前完成。原诊断 HTTP、文件发送/发布和文件 Skill 均继续回归通过。没有删减实时授权、次数或响应校验来通过测试。

## 遗留与下一步

当前只产出正式进程内 HTTP 观测，**没有发布资料 ToolCallResult、输出 Artifact 或专用 Evidence**，没有将观测作为 TaskAgentReceipt 交付或注册默认 Activity/Worker。下一步将实际观测及固定目标/原始字节证明接入共用 M1 输出与证据发布，再完成资料引用 Skill、默认 Worker 和原 Task 交付。

真实模型账户/计价/计量与费用资产、真实主备/预算结算、正向补参/审批/接管/Continue-As-New、三轮评测/发布/浏览器及原生数据库并发约束仍待完成。没有读取、复制、输出、摘要或修改真实 `.env.m3`/Key；没有启动前端、预览后台、Docker、PostgreSQL 或远程 CI。M3 未完成，24 项最终验收、500/100/30/1 元预算和 S8 单独授权保持。
