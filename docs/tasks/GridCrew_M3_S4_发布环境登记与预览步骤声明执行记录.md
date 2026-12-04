# GridCrew M3 S4 发布环境登记与预览步骤声明执行记录

日期：2026-10-18；输入 `320f20e11d3bae5a91d1d063e4ab62f9bd900634`；分支 `codex/m3-limited-parallel-20261004`。上一轮已实现隔离 HTTP 协议，本轮为正式预览生产补齐环境和原计划的数据前置，继续完整 M3 目标。

## 实现和文件

修改 contracts 的环境 profile/受保护目标及 Task 计划、application 的原环境服务/发布目标/计划投影、Tool Gateway 的 Connector Schema/默认部署元数据与独立写入类型工厂、API 的私有 loader/安全投影/实施描述，以及前端环境 API 校验、用途显示和生成契约。新增环境/存储解码、发布计划与实际决策来源读取检查；接口、客户端和原目录检查同步验证。

发布目标不再被当作只读配置。原创建、修订、历史读取、CAS 和幂等端口复用；变更受控目标后旧引用可读但失去执行资格。默认目录增加 Connector 元数据，保持运行未验证；publication Tool/Agent 默认执行目录仍关闭。原计划服务器侧声明待预览步骤，实际高风险 execute/低自治仍被拒绝，补参先行，旧计划缺省未知且字节保持。

逐路径权限、字段/身份约束及具体边界见[架构增量](../architecture/M3_发布环境登记与预览步骤声明增量_20261018.md)。逐文件、原始日志/JUnit、构建模块和基线见[机器记录](evidence/m3_s4_publication_enrollment_20261018.json)。没有新依赖、迁移或公开写入参数，公开契约仅三个读取字段的枚举扩展。

## 验证和边界

完整软件回归 **4,098 passed / 437 deselected / 0 skipped / 1 warning**。相对输入保留原 4,061 项并新增 37 项软件检查；旧负例中四个收集时生成的 UUID 参数仅在确切函数内归一比较，原始 JUnit 保留。原生和 HTTP 均为兼容复验，不增加唯一新场景数。定向早期 143 项及实际写入决策/计划读取的 49 项通过，最终完整结果不与定向重复累加。

既有 Temporal 合并 **41 passed / 9 deselected / 0 skipped / 143.74s**，原 Task/人工子流程严格 Replay。实际 HTTP/独立进程 **29 passed / 0 skipped / 3.11s**，包含原只读及 publication 的连接丢失/恢复。两者均不是新预览 Activity 已执行的证明，其他 367 项 integration/e2e 未运行。

前端离线 **308 tests / 32 files / 14.23s**；typecheck/lint/build 通过，既有 JSDOM getComputedStyle 和大 bundle 提示保留。前端未启动，未做真实浏览器验收。Ruff/格式和 Mypy **906 源**通过；四个离线 wheel/12 个修改生产模块、20 源冻结、110 包离线锁、严格资料和密钥检查见机器记录。

环境验证实际运行原 ASGI、AuthorizationService、RegistryService、ConnectorEnvironmentService 和 ORM 解码，身份与存储端口为明确替身，不能作为 PostgreSQL/OIDC/事务验收。计划正例使用实际校验器和合成响应的原捕获/回执/证据/读取代码，Registry/blob/native 为替身；读取不新增证据或模型请求，不能冒充真实模型。37 项之外的新增前端检查属于离线客户端证据。

## 失败与修复

初始兼容测试沿用目录总数 6，新增协议 Connector 后按真实目录改为 7。原 publication union Schema 无 object 根，不能通过 Registry 的对象门禁；本轮在 contracts 中添加等价根约束，保留原门禁，并让真实 RegistryVersion 构造和服务读取通过。

首轮新接口检查错误地期望错误 binding 返回 409，实际原 InvalidMutation 为 422；修正精确错误码断言，没有改服务行为。写入 execute 测试暴露原校验器正确返回 approval_required，保留拒绝并改为反例断言。类型/格式检查发现测试 JSON 对象取值、验证器泛型、未用导入与长行问题，按实际类型修正；前端 lint 的 fetch mock any 改为准确 RequestInit 签名，离线前端复验通过。

完整回归首轮为 **1 failed / 4,097 passed / 437 deselected / 367.05s**。旧审批负例把只读 Skill 契约改为 write，新投影正确要求真实 Tool，导致它在预期的审批拒绝点前失败。本轮将该负例改为真实 publication Tool 的受检决定，经原捕获/证据/计划路径读取后，仍因缺少真实预览被原审批准备器拒绝；延迟参数负例保持。类型复验另发现共享测试工厂的新参数影响子类签名，改为该负例局部替换工厂，原共享签名保持；最终定向修复复验 **52 passed / 2.48s**，未放宽生产限制。失败日志和完整最终结果均独立保留。

## 遗留和下一步

继续原 Task 的 Tool 队列预览 Activity、当前原生证明/真实参数与预算、发送事实和独立 Artifact/Evidence 生产，再接原审批主题的受保护预览消费。正式写入的当前批准/dispatch、回执发布、取消与未知对账、独立补偿/人工处理尚未接通，不能据登记和声明签 M3-12、完整 S4 或最终验收。

真实主备、价格/计量/账单、完整 Fixture/三轮评分、发布/灰度/回滚、原生数据库/部署恢复和 S7 仍待完成；S8 另行授权。M2 产品 `fd7bd4e`、接入 `e9304f5`、收口 `15c3df7`、标签及三份补齐资料按[基线对应](../baseline/M2_M3_BASELINE_HANDOFF.md)保持。CNY 总/日/轮/Task **500/100/30/1 元**上限保持；Docker/PostgreSQL 与前端/预览后台继续暂停。本轮未读取凭据或调用供应商，真实生成本轮及累计 0，无推送/远程 CI；M3 目标保持活动。
