# M3 S5 评测发布异常与原生历史边界修复

日期：2026-10-23。基线：`a59c188a622bcf5195566d481d5502a31d8f0e63`；分支：`codex/m3-limited-parallel-20261004`。

状态：实现与定向软件／临时原生验证完成；完整 History 隐私、真实运行及 M3 仍未验收。原存储探针／模型校准请求继续待原确认，本笔不刷新或运行该包，不启动原业务环境、Docker、模型或前端，不登记身份或资金。

## 原问题与实现

原 `EvaluationActivities._execute` 与 `EmployeePublicationActivities.publish` 只映射已知来源／权限错误。其余异常从实际 intent、原生核验、执行及读取后复核端口直接交给 Temporal；锁定 SDK 的 `DefaultFailureConverter` 会把 `str(exception)`、栈和 cause 写入 Failure。实际转换器反例确认，任意错误诊断文本和已有 SDK Failure 的正文／details 会进入原始 protobuf。日志或 Trace 出口过滤不能修复这个持久化入口。

现为三个评测 Activity（observe／close／save）和一个发布 Activity 增加明确的业务错误边界。未预期的非取消错误返回固定 `GridCrewEvaluationActivityFailed`／`GridCrewPublicationActivityFailed` 和“结果未确认”消息，不把未知错误宣称为业务成功或永久权限拒绝。已有 SDK ApplicationError 的 non_retryable、next_retry_delay 和 category 保留；任意 type、正文、details、cached Failure 和 cause 不复制到新错误。调用点使用 `from None`，原异常对象、参数及已有 Failure 保持，未修改全局 converter 或重写旧 History。

新 `activity_boundary.py` 复用原五秒心跳，覆盖首次心跳、后台脉冲和清理阶段。心跳 ValueError 不误判为永久业务来源拒绝；后台心跳失败不能覆盖已经发生的权限拒绝、asyncio 取消或 Temporal 取消。若业务返回但脉冲失败，结果保持未确认，交由原 Workflow 的有限重试恢复原事实。没有进程内重试、额外状态机或第二套执行权威。

两类 Activity 原先的已知来源错误、当前授权前后围栏、原命令匹配和取消控制保持；Workflow／队列／超时／最多三次尝试及数据转换器均不改。发布已提交但回执丢失仍读取原 operation／receipt；评测已保存或来源已封闭后也沿原稳定身份恢复，不补建发布、资金或结果。

修改文件：两个正式 Activity 模块；新增共用边界、软件测试和原生测试各一份；两份既有评测／发布原生测试增加原始字节检查。文档与阶段索引同步，逐文件摘要见[证据清单](evidence/m3_s5_activity_failure_boundary_20261023.json)。

## 验证与原件

最终 Python／运行来源 SHA：`24a63f6ccf97ba6feaf77423d6a0e6434fa27fc503b6b187329e75755515366b`。**146 项唯一测试通过，0 失败、0 跳过**：131 项软件边界／现有入口／出口隐私及架构，15 项临时本机 Temporal 与严格 Replay。

新增 60 项软件检查直接调用四个正式 Activity 方法，在初次 intent、原生核验、服务执行及最终两次围栏注入错误；核对原 SDK 转换器、缓存 Failure、显式重试 metadata、初次／后台心跳，以及拒绝／两种取消优先级。无异步孤儿任务或进程内重试。原异常仍保留在进程内 context，但实际待发送 Failure 不含注入文本、任意 type、details 或 cause。此观察不等于已持久归档原诊断。

新增五项原生故障测试保留实际派发器、Workflow、Activity 原生证明和宿主：评测三个阶段分别耗尽原三次尝试；发布普通错误三次、显式 SDK 永久错误一次，均按原生失败结束，未产生评测结果或员工发布。直接检查全部 HistoryEvent 原始 protobuf，包括最终 Activity Failure 和父 Workflow Failure；合成私有标记未出现。Replay 后调用次数及原始事件字节保持。

同批继续执行既有十项原生用例：评测等待、来源封闭／保存后回执丢失、256 次观察后的 Continue-As-New、取消及错误 memo；发布通过／未知、原子提交后回执丢失和错误 memo。新私有故障标记未进入原始历史；结果只保存一次，发布／门禁／审计行数及原请求恢复符合原断言。原生身份核验未替换为手填成功，SQL、案例模型和 journal 边界明确为软件端口；这不是原持久环境、真实模型评测或客户系统验收。

全仓 mypy 1,406 个来源、Ruff、1,813 个文件格式通过；OpenAPI／TypeScript 可重现、20 项 S0 冻结来源保持。严格资料、密钥检查、实际命令及日志摘要见证据清单；没有前端改动，不重复借用以前的前端结果。

开发阶段 73 项软件和五项新原生检查已在各自来源通过，最终以本段固定来源完整组合为准。首次全仓类型检查发现测试把 SDK 的只读事件序列标成 list，以及从未公开 re-export 的宿主模块访问 SDK activity；已改用 Sequence 和直接 SDK 导入，未增加忽略或改变产品判定。原失败回执保留。

## 遗留与下一步

本笔只约束四个 Activity 内的未预期非取消错误，以及其正常调用与心跳清理。参数在 SDK 进入宿主前的解码／服务端错误、其他宿主、原生取消详情、原生身份／字段和子链内容尚须独立绑定来源；原异常在内存中保留不代表已有受保护诊断归档。完整进程 stdout／stderr、Trace／指标采集与实际关闭窗口仍需取证。

历史读取／案例隐私判定不因本笔升为通过；旧失败、未知回执和旧结果不改写。下一步继续补齐其他原始字段及采集／归档／下载的独立来源和权限，接续实际模型／费用、三轮、业务浏览器与 S6—S7；S8 仍需独立授权，冻结任务书、架构、依赖和预算保持。
