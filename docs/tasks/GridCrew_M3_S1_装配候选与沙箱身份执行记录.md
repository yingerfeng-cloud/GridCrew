# M3 S1/S2 装配候选与沙箱身份执行记录

日期：2026-10-13；输入提交：`7ae6855`。本轮按已批准 V1.3 阶段边界推进候选构建，不签 S1/S2 整体通过。源文件 SHA、原始日志索引及失败见[证据](evidence/m3_s1_assembly_candidate_20261013.json)。

## 实际变更

原候选接口在授权后固定返回 503。本轮接入完整构建：已保存草稿必须具备职责、禁区、真实 Skill/Workflow、五类策略及可委托 PermissionPolicy。请求只包含原因、Idempotency-Key 和 If-Match，员工身份、Release 序号、沙箱身份与空间均由服务端确定。

逐节点读取和授权真实版本，检查当前状态、SHA、版本与部署实现，冻结 Position→Template、Skill→Tool、环境→Connector、DataScope→PermissionPolicy 等完整依赖图。知识仍逐来源再授权；私有环境正文不进入候选、API、Audit 或 Outbox。现有组织级草稿的范围约束保持，不能通过候选把其他工作空间资料扩大为组织共享。

构建仍写入唯一 `employee_releases`，追加 assembly 来源、原草稿修订与 checksum；不改 M2 acceptance_import 正文。员工排他锁保护同一 Release 序号，草稿锁及不可变具体引用保护构建输入。Release、依赖节点/边、PermissionPolicy 引用、隔离上下文/绑定及引用型 Audit/Outbox 同事务保存。重试返回原回执；草稿已续编后仍须重新授权历史候选及其所有传递依赖。

每次首次构建建立实际独立 Workspace、service Principal、TenantMembership、ServiceIdentity、唯一该空间的 WorkspaceMembership 和 evaluation context/binding。没有 RoleAssignment、业务成员资格或登录凭据；`internal:employee-evaluation-context:<context-id>` 是内部上下文引用，不是 Key 或已经签发的 Token。模型预算账本及运行中的权限交集属于 S3/S4；现阶段评测启动关闭，不能因此声称预算运行验证已通过。

创建回执保留 `not_started` / `not_published`。评测结果、发布、正式激活仍需后续真实事实。此次正向候选使用已安装的 M2 Workflow 和实际 M3 文件 Skill/Tool；它证明完整候选可构建，不证明 M3 AgentWorkflow 或模型智能链路已运行。

## 验证与真实失败

- 软件回归：1110 passed / 242 deselected / 0 skip，18.63s，退出 0；保留原有 Starlette 弃用警告。该全量运行早于新增五个候选回执契约用例；随后相关契约文件 17 passed（含新增 5 例），0.07s。
- 原生 PostgreSQL / ASGI：首轮 95 passed / 1 failed，35.87s。失败是新增撤权测试用了不合法 `revoked` 状态；修正为真实 `disabled`，第二轮 96 passed / 0 skip / 0 warning，38.11s。
- 原生正向覆盖真实完整候选、传递 Tool 自动锁入、独立空间/身份及零角色、旧 Release 不变、候选正式资格拒绝、同键并发回执、不同键序号串行、CAS、跨组织和关闭传递 Tool 的零业务副作用、草稿续编后的历史回执及当前权限撤销。
- 两次外层资源合取均退出 1：现有容器和卷盘点保持，仅默认 `bridge` 网络 ID 变化；专属容器/网络按确切 ID 与 label 清理。网络事件日志只有本次专属网络的创建/连接/断开/删除，没有对应默认网络重建事件，变化原因未证实。不能把功能绿色改称本轮资源门禁通过。
- 新增了真实沙箱授权断言及“无效 Workflow build 导致 Release 插入失败时，空间、身份及全部业务事实一并回滚”的数据库用例；其最后一次复验没有执行。自动审批因上述默认网络变化风险拒绝第三次 Docker 运行。本机没有可用 native PostgreSQL；用户明确选择“暂缓 Docker 复验，继续界面实现”，保留这两项缺证，不以静态检查冒充执行。
- mypy 411 文件、Ruff 检查与格式、严格项目基线、S0 原 20 源保护、脱敏扫描（最终 738 源）、OpenAPI/TypeScript 可重现、全工作区类型检查及 2 项 TypeScript 契约测试通过。新 API 201 和生成类型已同步。

调用模型 0 次，费用 0 元。没有读取或显示两家 Key；没有模型请求、客户系统调用、真实 EvaluationRun、publication、activation 或远程 CI。

## 剩余与下一步

候选构建已落地；三类模板、八步界面、完整岗位装配和 S1/S2 整阶段验收继续实施。独立沙箱的动态执行权限、预算预留与模型/工具账本由 S3/S4 补齐，真实 Fixture/三轮/发布依旧按 S4/S5。资源异常和新增数据库复验缺证必须保留，当前按用户指令暂缓 Docker 复验，之后取得继续验证授权再处理；不会为了绿色结果忽略默认网络差异。

下一步推进真实装配界面及岗位模板；S8 仍须另行授权，不进入 M4 或生产。
