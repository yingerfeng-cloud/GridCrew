# M3 停止后的原生拒绝历史

原件来自 `tests/test_m3_schedule_stop_local_temporal.py` 的最终本机实跑，使用锁定 Temporal CLI 1.8.3 / Server 1.31.2。原触发已接收但回执丢失，随后暂停并只读确认原请求；迟到的真实 Activity 被新建准入拒绝，Workflow 失败，严格 Replay 通过。

`native-results.json` 分别保存运行前既有事实、运行后事实及新增量。夹具已有预算绑定，不能将总数误说成新写入；三类新增量均为零。没有撤回服务的 Task 创建权限来代替停止规则。

History、服务版本、实际原请求及结果来自真实 Temporal；SQL、IAM、发布、输入与业务持久化使用明确软件端口。没有真实 PostgreSQL、模型、账单、浏览器或预览验收。`fixture-index.json` 记录原件路径、摘要与实际生产者源码，文件没有改写。离线重放不会再次执行 Activity 或调用模型／工具。
