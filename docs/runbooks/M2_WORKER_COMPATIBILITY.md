# M2 Worker 兼容发布与构建观测

状态：S6 兼容子门禁已有真实证据，S6 整体未通过。Temporal Server 1.31.2、Python SDK 1.30.0 和既有锁文件保持；未启用自动版本路由、未声称零停机升级。四类归档/离线门禁见 [History 手册](M2_HISTORY_REPLAY.md)，本手册不能替代协调灾备演练。

## 1. 两种构建身份

员工快照 `workflow_build_id` 只标识 Task 创建时锁定的实现契约，不是实际进程构建。Agent Worker 设置 `temporal_worker_build_id`，原生 History 的 WorkflowTaskCompleted 才证明某个 Run 真正由该构建处理。

执行详情分别返回 `workflow_build_id` 和每个 Run 的 `worker_build_observations`。观测包含原生 event_id、build_id、发生时间，且同 Task/租户/Run 组合受数据库约束。首 Run、续 Run、同一 Run 的多个构建都可保留。没有原生事件时保持空列表，不用配置、进程 identity 或 inherited_build_id 冒充新 Run 已被 Worker 处理。旧 `worker_build_id` 已标记 deprecated，历史兼容字段不是 runtime 观测权威。

## 2. 受控兼容窗口

1. 对锁定候选运行严格检查，并以新代码 Replay 保留的旧真实 History；不得移除旧 patch、删除样本或关闭确定性检查。
2. 在接入层设置受控维护窗口，冻结新 Task 写入和新命令递送；由有权限的操作流程暂停相关 Temporal Schedule。记录原暂停状态和现有精确 Task/Run 引用，不能通过改数据库业务状态替代暂停。
3. 保留正在等待补参/审批的原 Workflow；不取消、不重建 Task。正常 SIGTERM/SIGINT 只停止属于本次部署的旧 Worker，让在途 Workflow Task/Activity 收尾，核验进程正常退出和旧 poller 已全部消失。
4. 再启动通过 Replay 的兼容 Worker，配置明确且有来源的 SDK build_id。S5 的严格输入契约不能读取新的 continuation 载荷，因此旧、新 poller 不得混用同一正式队列；未经过验证不能自称自动滚动路由安全。
5. 用原 Task、原命令身份继续已授权补参/审批；核验 first/current Run、修订、审批决定、稳定 operation、成果字节和 Evidence，没有用新任务替代原等待任务。
6. 核验 native History 实际出现旧、新 build，且没有 WorkflowTaskFailed/确定性失败；将该事实追加到查询镜像。镜像不选择下一步执行，也不按构建配置复活任务。
7. 完成上述检查后恢复入口和原本允许运行的计划。未知投影/历史、退出失败或兼容失败时保留维护状态并报告；不得靠 Terminate、清历史、改事实或另起任务掩盖问题。

三类 Worker 当前统一对正常进程停止信号执行 Worker.shutdown，并设置 20 秒 graceful shutdown timeout；不能把强杀当优雅退出。自有双队列就绪、上限与失败退出见 [Worker 健康手册](M2_WORKER_HEALTH.md)。跨构建实证只正常终止本次测试创建的旧 Worker 进程，没有操作既有容器/用户卷。

## 3. 可重复子门禁

`tests/integration/test_m2_worker_upgrade.py` 从 S5 精确提交 701b19b 归档 Workflow、Contracts、Domain 代码，在独立进程优先加载这些真实旧模块；源文件 SHA-256 与 Git blob 交叉验证，不能仅给当前代码换一个旧 build 名称。缺少 Git 源对象时失败，不跳过。子进程只接收隔离 Temporal 地址和公开测试配置，不接收数据库/S3/OIDC 凭据。

真实 OIDC 双主体建立两个原 Task：一个在 S5 Worker 上等待输入、另一个等待审批。新代码先 Replay 父子 History，旧进程正常 drain 后才启动 S6 Worker。原 Task 在相同 Run 继续并完成，旧、新原生构建事件分别保存，一份成果/operation/Evidence 与实际 S3 SHA-256 一致；同事件重复幂等、同键异参和错租户/Task/Run 拒绝，不可变触发器拒绝改写。

详细命令、首次失败/修复、结果及未完成门禁保存在 [M2 实施计划](../tasks/GridCrew_M2_实施计划.md)第 13 节。该子门禁不证明四类历史样本归档、Trace/指标、Worker 全部健康路径或包含 Temporal 的空目标灾备恢复已通过。
