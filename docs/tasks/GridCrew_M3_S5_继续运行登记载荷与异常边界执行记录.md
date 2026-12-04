# M3 S5 继续运行登记载荷与异常边界执行记录

日期：2026-10-23。起点 `be8bd5054102d49497f9d0363ddac6b88539565c`，分支 `codex/m3-limited-parallel-20261004`。当前仍为 S5 实施；本文不签署完整隐私、真实运行、阶段通过或发布资格。S0 冻结、24 项最终标准、预算与 S8 边界保持。

## 缺口与实现

原 Workflow 的每个新一代 Run 会调用 `gridcrew.execution.task.register_continued_run.v1`，将其完整开始请求交给 Tool Worker，核对原生父子 History 后登记原执行链。已有开始／CAN／Checkpoint 内容核验未保留这个 Activity 的完整请求，也未检查它应为空的返回；异常正文可能藏在未覆盖的返回中。

原生读取器现保留私有 `NativeRunRegistrationFact`，核对 tenant／Task／代际／parent，完整请求只用于内部比较。完成结果区分未完成、严格空返回和已知非空／非法返回。空 Payloads、锁定 SDK 的 binary/null 以及严格 JSON null 可识别；多个值、额外正文、非法／非有限 JSON、binary/null 附带数据或额外 metadata 不会当成空返回。原始 protobuf 不修改，不把意外返回正文复制到公开观察或异常消息。

比较复用原 start 派发及独立准备记录重建的每代开始输入，逐项核对登记请求的完整字段。每个子 Run 至少有一次匹配请求并完成空返回；取消后重做登记可以产生多份相同请求，全部纳入清单，取消项不伪造完成结果。未登记／缺失 fact／缺原件／缺完成保持未知。已知基础字段、清空投影序号或返回异常即使伴有其他缺项也保持差异。

有限登记观察嵌入已有任务输入观察，保留原四类 carrier 及其计数；新观察参与父状态和实际案例失败判定，界面说明改为“启动或接续记录”。旧观察没有该字段时仍省略，不回填、重算或声称已经覆盖登记。默认采集、归档双读、结果持久化、再授权读取和生成契约沿用原路径。公开观察只有计数、固定码和未确立范围，不含原请求或返回正文。

## 正式宿主异常出口

核对实际 `TaskRunActivities` 发现：原父／子 History 读取在错误映射之外，原验证／存储异常又以 cause 接入新 ApplicationError。现在从首次 heartbeat、两次读取到验证及原登记调用均映射固定错误并隐藏原 cause；Python 与 Temporal 取消对象仍原样传播。

History 读取的普通／ValueError 保持可重试，验证／存储的 ValueError 保持永久拒绝；已有授权／事实错误继续使用既有 `_activity_error` 分类。外来 ApplicationError 的 non-retryable、next-retry-delay 和 category 保留，原 message／type／details 不带入新错误。父／子原生验证、固定 namespace、原请求完全相等检查、原 Dispatcher 登记及幂等／重试上限不变。没有新增 Workflow、迁移、依赖、权限动作或发送入口。

## 验证与保留失败

最终来源 `28d00859413d83fab78dd37e5a07d41fdaddbcb95d12030210de55e6abdd9b58`，**455 项唯一 Python／临时运行检查及 10 项前端专项通过**：343 项核心（含 46 项新增登记内容／宿主用例）、46 项完整服务／结果／schema、66 项临时原生／M2 与 M3 归档和 Replay（含 4 项新宿主错误探针），均无 skip 或 unexpected。前端仅本轮评测结果页，未执行完整业务浏览器。原始回执、命令、唯一用例和逐文件摘要见[证据清单](evidence/m3_s5_run_registration_contents_20261023.json)。

1430 份来源 mypy、Ruff 检查及 1841 份格式、前端类型／lint／格式、OpenAPI／TypeScript 重现和 20 份 S0 冻结来源通过；严格文档／docx／原型／归档基线及密钥扫描另有最终回执。四份实际宿主错误探针的 SDK History JSON 保存在私有临时目录，证据清单逐份记录路径、长度与摘要；测试在内存中独立核对 Replay 前后原始确定性 protobuf 字节不变，且没有合成私有错误标记。原日志的 Antd List 弃用及 jsdom 伪元素警告保留。

开发失败保留：第一组 90 项通过、8 项失败，原因是新 protobuf 夹具用跨 Run 重复的 scheduled_event_id 关联完成事件，意外改动了父 Run 的准备结果；已改为在具体子 Run 内关联，不放宽生产比较。类型检查也暴露一个同函数局部变量重名、一个旧测试缺少具体 fact 类型收窄和 None 返回测试写法，均已纠正。

最初临时原生探针 4 项失败、2 项实际 Agent 续代通过，诊断确认测试在 Worker 取得首个 Activity 前启用了时间跳跃，服务直接跳至超时；诊断原件保留。修正为先等待真实 Activity 取得，再解锁测试时钟；随后 4 项错误／重试探针及 2 项实际 Agent 父子运行／取消／Replay 通过。最终来源会重新执行并单独计数。

## 实际边界与下一步

临时错误探针运行实际宿主与 SDK，History 读取和 SQL 是明确端口；它不是正式业务 Task 或真实数据库验收。原 Task 续代测试另行运行真实 Workflow、原登记 Activity／原生父子验证与严格 Replay，模型及业务存储仍按该测试声明。原始错误 History 保存于本轮私有测试目录，并由证据清单记摘要；这不证明整个进程、日志、所有 SDK handler 或导出链已无泄露。

本轮不执行或刷新原待确认 `c4f121cd-0c2f-4b8f-9c52-d427cef7c13a` 存储／校准包，不调用模型或启动 Docker、原应用和前端预览。原 2 Task／2 元预留保持；获原确认后仍须刷新当前来源再预检。

完整 History 还包括其他控制／补偿／审批活动、Header／marker／identity、Failure／子链以及来源读取权限和进程／导出窗口。登记内容一致和此处宿主错误边界都不能签完整 `privacy_and_scope`。真实主备、计量／费用、完整三轮、版本对比、业务浏览器及 S6—S7 仍待完成，S8 另行授权。下一步继续其他控制载荷的独立原件和完整运行门禁。
