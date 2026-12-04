# M3 S5 准备输入与结果原件核验

日期：2026-10-23。基线：`9119aff14429fd2507f6cc26c9f6cc103aaf72db`；分支：`codex/m3-limited-parallel-20261004`。

状态：实现与定向软件／临时原生验证完成；当前仍为 S5，完整真实运行与 M3 未验收。原存储探针和校准沿用原待确认请求，本笔没有刷新或执行该包，没有启动原环境、Docker、前端或真实模型，没有登记身份或资金。

## 问题与结果

原历史读取器保留初始准备结果，却丢弃完整准备输入；独立 SQL 准备事实只存 bootstrap，没有完整 Activity 返回 wrapper。这样无法核对输入的额外文本、返回的 requester／风险字段，或确认 History 中的完整载荷与实际生产事实一致。

三条真实准备路径现于原 ActivityOperation 事务保存私有 `native_snapshot`，包含实际 TaskWorkflowInput 与同一次生产返回的完整 PrepareTaskActivityResult。wrapper 的 Task、代际、输入摘要、Release、输入数和审批要求必须与 bootstrap 自洽，初始／补参／恢复文档另检查各自原请求。普通补参 Activity 实际只返回 bootstrap，因此其历史结果按原 bootstrap 比对，不把内部 wrapper 冒充发送内容。

已应用旧记录缺少该字段时，重试继续省略，不补造快照、不改原正文／校验值。新记录重试要求完整原请求与返回一致，篡改或事务后段失败不能替换原件。修复了初始记录解码失败直接透出 ValidationError 的路径，现在返回既有固定幂等冲突；原错误和软件反例保留。

## 独立来源与判定

新增私有 SQL 来源读取器，复用实际 TaskService 和 AuthorizationService 的当前 task:read／execution:read。读取按明确 tenant 和 task 枚举三类准备 operation，并识别原生结果提到的其他 operation 类型；最多 64 项，查询第 65 项用于检测超界。相邻 Task 的正文不会导入本次查询。每份完整 JSON 最多 256 KiB，总计 8 MiB，超出即拒绝，不能截断后称完整。

逐项调用既有 read_preparation，核对原 row、request_hash、result_digest、Release、Task 范围、执行身份、代际及具体 Run；初始文档还核对 namespace／workflow／build。补参按同一 Run 的输入修订顺序处理，允许第二次及后续合法补参，恢复保持父 Run。读取后再次授权、重新读取完整 SQL 清单与 Task 事实，session 结束后再检查当前权限；新增、删除、改写、撤权、范围和来源漂移拒绝返回。

应用观察器重新校验内部 DTO、完整原生链和每份原件归属，按实际 Activity 清单推导六类载荷：初始请求／结果、补参请求／结果、恢复请求／结果。逐字段比较完整 DTO，不从引用摘要补原正文；同一 Run 多次补参按修订排序，不依赖 SQL UUID 排序。原件存在但未关联的清单保持未核验，重复修订／歧义来源拒绝。

已知差异进入原 16 项断言中的 privacy_and_scope 失败；即使同时存在其他缺项也不能降为未知。旧缺项、未完成 Activity 的结果和没有准备清单分别表达，不把未知计为通过。六类一致仅证明本次准备载荷面，观察中的 `full_history_privacy` 和 `case_privacy` 固定为 not_established。

正式评测工厂已装配 SQL 读取器，逐案例和归档结果的完整来源双读均纳入准备来源。观察只保存有限计数、摘要和固定码；OpenAPI／TypeScript 增加同一安全观察，界面把已知差异解释为“准备输入或结果与独立保存的原件不一致”。原始请求／bootstrap／snapshot 不进入公开结果。

修改文件：准备与历史契约、三路径生产器、独立 SQL 读取器、原生解码器、应用判定／默认工厂、前端提示与生成契约，以及对应测试。完整文件及摘要见[证据清单](evidence/m3_s5_history_preparation_contents_20261023.json)。没有迁移、依赖、Workflow 控制流或预算调整。

## 验证

最终 Python／运行来源 SHA：`3800d47f6bd8e37304f5d92df04637d1131f6d8fc5eae6ca68105ffacd40ca5b`。**398 项唯一 Python 测试通过，0 失败、0 跳过、0 unexpected**：293 项准备生产／读取／原生解码／判定和架构回归，45 项完整评测结果／归档与当前来源读取，60 项临时本机 Temporal／M2 与 M3 归档和严格 Replay。三组均记录同一来源、实际 exit 0 和完整测试清单；开发阶段及首次失败不重复计数。

前端评测结果页面 8 项组件测试通过，包含准备／交付差异说明、当前权限撤销及刷新清除；全仓 mypy 1,415 源、Ruff／1,823 文件格式、前端类型／lint／受影响文件格式通过，生成 OpenAPI／TypeScript 可重现，20 项 S0 冻结来源保持。组件环境仍报告既有 Ant Design List 弃用和 jsdom 伪元素样式警告，原输出保留；这不是完整业务浏览器验收。资料基线与密钥检查以证据清单的实际回执为准。

新测试直接运行实际三路径生产器，观察完整返回，再从实际 SDK converter 编码的合成 protobuf 经正式历史解码器取得载荷，交给实际独立 SQL 读取算法；SQL、IAM 查找、存储和 native 发送明确为软件端口。覆盖六类完整差异、连续两次补参、旧缺项、已知失败与未知并存、跨案例／Run、当前撤权、SQL 清单并发变化、64／65 和完整 UTF-8 字节上限、事务回滚、结果判定与安全公开契约。这些构造 History 不是已执行的真实模型 Task。

首次软件生产回归发现新快照一致性验证使旧损坏原件路径透出 ValidationError，已修复。新增读取测试最初把跨租户缺失预期为权限拒绝，实际 TaskService 正确返回 ResourceNotFound；测试现保留该无泄露语义。测试还曾依赖 SQL 原件随机顺序、构造重叠 Run 时钟，以及误预期单案例只读一次来源，均按实际契约修正。类型检查中的测试标注及格式问题保留失败回执。首次本机原生进程被沙箱拒绝启动，原失败保留；其选择还包含一个需要真实数据库的旧集成入口，该次 skip 不计通过，后续选用独立归档 Replay 验证旧历史兼容，不启动原数据库。

## 遗留与下一步

本笔没有证明完整 History 隐私。Workflow start／Continue-As-New 输入、结果登记 wrapper、其他 Activity／子链、memo／marker／search／identity、Failure、采集／归档／下载的历史授权及完整进程日志／Trace／导出窗口仍需对应原件和完整运行证据。私有 SQL 快照表示生产事实，不是历史权限证明或发送许可；当前读权仍不能替代原执行时授权。

继续接通剩余原始载荷及运行窗口，随后按原获准范围完成真实主备／计量和费用、完整三轮、业务浏览器及 S6—S7。运行包须在原待确认得到回复后按当前来源刷新和预检，旧 2 元预留、0 次模型发送／回执与原失败不改写；S8 仍需独立授权。S0 冻结来源、24 项最终标准与 500／100／30／1 元预算保持。
