# M3 S5 认知请求与返回原件核验执行记录

日期：2026-10-23。起点 `882449567c3ec883dd833ca2741e29d8ca57c295`，分支 `codex/m3-limited-parallel-20261004`。当前仍为 S5 实施，不签署完整隐私、真实运行或 M3 阶段通过。S0、24 项最终标准、原预算和 S8 边界保持。

## 实际返回与原始请求

认知宿主接收未资金化或已资金化请求，有限 Runtime 还可能组合原调用、一次结构修复和再次校验。原模型表、单个回执或决定 Evidence 都不能代替宿主当次实际返回，尤其不能在返回 busy／unknown 后按稍后的可变调用状态重建历史。

正式 `CognitiveActivities` 现要求显式 journal，生产工厂必装配 `SqlTaskAgentCognitionJournal`，复用原 sessions、authority 和 Temporal verifier。宿主在准备前保留完整原始 union 请求，Runtime 完成后把原请求、实际资金化请求、同一个实际 `CognitiveStepResult` 及 SDK Activity id／attempt 交给 journal，再返回同一结果。没有实际返回的失败不补造成功结果；journal 失败则该次 Activity 不能成功返回。

原件沿既有 `ActivityOperation` 保存，身份为 tenant／Task／namespace／Workflow／物理 Run／Activity id／SDK attempt，attempt 严格限于 1 或 2。相同尝试全文相等才幂等复用，观察时间和原件不覆盖；不同尝试分别保存。这里的 SDK attempt 与模型尝试、修复或主备调用不是同一个编号。applied 只表示原件已提交，不是模型成功、SDK 已接收回执、费用已确认或 Task 已完成。

写入事务锁定原 Task，两次核对完整资金化调用、原 operation／reservation、固定 Release／策略／输入／修订、当前 IAM／来源和原生执行。新 capture-only 准入沿原 common preflight 只读核验，不选择目标、不 claim／注册调用、不触发发送或资金转换；原 authorize 的 register／claim／send／receipt／retry／reuse 行为保持。原生专用方法继续真实 query／describe 后检查当前 pending attempt、取消、期限及确切运行，再取得 SDK id／attempt 和完整请求摘要。

## 读取与独立判定

既有准备来源读权围栏增加完整 cognition inventory：最多 64 项，第 65 项拒绝；单份 256 KiB、总量 8 MiB。读取前、中、后和 session 后授权保持，完整清单与 Task 重读；邻接 Task 不进入集合。原始文档、行摘要、身份、范围、Release、物理 Run／代际／build 必须相符。历史读取不补写旧原件。

原生提取兼容完整 `ModelCallInputs | ModelCallRequest`，资金请求的 call key／request hash／reservation 不截掉。观察器以物理 Run／Activity id／最后实际 started attempt 比较完成结果，完整请求与各适用原件逐字段核对。较早尝试可能已提交原件但丢失 SDK 回执，合法保留其当次结果，不冒充最后结果，也不当作多余原件违规。缺原件、旧投影、未完成或未匹配来源保持未知；已有差异保留失败。

观察接入案例、结果归档和当前授权重读；公开 schema 只有计数、固定码和摘要，前端显示明确的认知原件差异说明。专项及案例 verifier 同时固定宿主、工厂、心跳边界、协议、writer／authority、来源 reader、原生 verifier 和提取器等实际实现。完整一致不能单独签发整例隐私通过或员工发布资格。

## 取消与心跳异常

首轮新增边界检查 18 项，8 通过、10 失败，复现 Temporal 取消被转换、心跳错误覆盖原拒绝／两种取消，以及成功路径心跳异常正文外带。独立诊断加载起点原宿主与当前宿主，使用锁定的实际 SDK Failure converter：原成功后清理和原拒绝后清理均带合成私有标记；修复后二者均不带该标记／cause，且保留暂时或永久分类。

认知宿主复用已有显式 Activity 边界，在准备前同步发送固定首拍，原两秒认知脉冲保持；评测／发布仍为五秒。两种取消对象原样传播，主拒绝／取消优先，单独心跳失败固定为依赖未确认。原 SDK non_retryable、next_retry_delay 和 category 保留，原 message／details／cause 不带出；没有替换业务 converter、修改旧 History 或扩大生产重试。

## 验证与实际边界

最终 Python／运行来源 `c3520d8fee098a0f3cd71f6af7877379fb26bc04b289fdaee241d23c467c5398`，**992 项唯一 Python／临时原生检查及 13 项前端专项通过**：512 项核心、355 项相关模型／能力、75 项临时原生／历史及 Replay、50 项完整服务／结果／schema；无 skip 或 unexpected。最后服务组完整运行 750.10 秒。1456 份来源 mypy、1870 份格式及 Ruff、前端类型／lint／格式、OpenAPI／TypeScript 重现和原 20 份 S0 冻结来源通过；严格文档／docx／原型／归档基线与安全扫描另有最终回执。原始命令、JUnit、唯一用例清单、源码与文件摘要归档于[证据清单](evidence/m3_s5_cognition_contents_20261023.json)。不累计开发轮次或旧提交的测试数量。

两个临时 SDK 故障探针运行实际宿主，分别证明心跳失败在否则成功时有限重试两次、主授权拒绝时一次终止；Runtime／journal 为明确软件端口。末次 Activity Failure 固定且无私有 cause，完整原始 protobuf 无指定合成私有标记，正常 SDK Workflow 包装 cause 保留；严格 Replay 不调用 Runtime／journal，原始字节不变。两份实际 History JSON 私有保存并独立重解码复核。

实际 Task 的生产工厂故障注入保留真实 SQL journal 和原生 query／describe／pending attempt 证明，第一次返回 unknown、原件提交后故意丢失回执，第二次由明确 Runtime 端口注入 busy。两次 SDK attempt 分别保存完整原件，末次 History 等于第二原件，Replay 不新增；调用表保持 unknown，没有重新发送。这里的 SQL／IAM／存储／提供方仍为软件端口，第二返回变化是故障注入，不宣称实际模型服务发生状态变化。完整 180 案例结果组验证安全观察归档及当前授权重读。

开发期还保留类型／导入／格式诊断及一次错误的冻结检查脚本名；随后使用仓库已有正式入口重新检查，不改冻结规则。补充发现命令列出 50 项，但误经要求真实执行的结果插件，插件把未执行项记为失败并退出 1；该轮只作为用例发现，不计通过。正式服务组独立执行同一完整清单。既有 Antd List、jsdom 和 Starlette／AnyIO 警告保留。

本轮未运行原数据库、Docker、模型账号或前端。临时 Temporal、软件 SQL／IAM／存储／模型端口、构造 protobuf 与真实协议故障注入分别标注，不能代替真实 PostgreSQL 事务、模型或完整业务验收。原待确认请求 `c4f121cd-0c2f-4b8f-9c52-d427cef7c13a` 不刷新、不执行；原 2 Task／2 元预留保持。

## 剩余工作与下一条完整链

完整隐私判定目前仍没有独立成功路径。下一条有限工程按[四批闭合链计划](../architecture/M3_完整隐私取证闭合链实施计划_20261023.md)执行：从真实 Run／Case 推导全部必需来源和成员，建立原始 History 全字段的内容归属清单，接通所有相关进程完整 stdout／stderr、OTLP 接收和适用读取／导出来源，再汇总为可独立重读的完整 witness。漏进程、重启断段、无 trace id 的输出、未知载荷、采样／丢弃或未关闭窗口必须保持未知；已知违规优先失败。不能只把现有 unknown 改成 passed。

Agent／Tool／Artifact 的 M3 正式运行资产 loader、完整模型计量、账户报价及账单装配，浏览器后半程、M3 故障／灾备和统一验收入口仍有实际工程缺口。真实主备、费用、完整三轮、版本对比、业务浏览器及 S6—S7 尚未通过；S8 另行授权。
