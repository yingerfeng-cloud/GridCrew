# M3 S5 启动接续与检查点输入原件核验

日期：2026-10-23。基线：`53f81cf10c17ee670f7af411a9fba5aa5db017fe`；分支：`codex/m3-limited-parallel-20261004`。

状态：实现与定向软件／临时原生验证完成。当前仍为 S5，完整隐私、真实运行及 M3 未验收。原存储探针／有界校准请求和预算保持，本笔没有刷新或执行原运行包，没有启动原服务、Docker、真实模型或前端预览，没有登记资金和身份。

## 原问题与独立来源

上一笔核验了准备 Activity 的请求／结果，但 Workflow 的开始与 Continue-As-New 输入仍仅保存 checksum 和接续引用，完整 correlation／trace／projection 等内容未进入独立比对。Checkpoint 的完整请求与结果也缺少 SQL 原件联接。

原生读取器现保留开始、接续的完整 TaskWorkflowInput 为内部来源；不改写原始 History，缺少新字段的旧来源继续省略。DTO 重验实际 Task／代际／父 Run，并要求原完整输入与已有接续投影一致，禁止只改投影后借用另一任务的原输入。

独立 SQL 来源沿上一笔 Task／execution 当前读权、前后围栏和完整清单复读，增加原 start 派发记录。查询只限当前 tenant／task／start，读取第 2 项检测歧义，单份完整 UTF-8 文档上限 16 KiB。核验原 payload_hash、command／request id、原 requester、范围、Release／输入、Workflow／build 和已接纳首 Run；按实际派发器的四个值还原完整启动 DTO。额外字段、错误类型、错归属、未接纳或不一致来源拒绝，缺失旧记录保持未知；过期的原命令不被当成新的发送许可。

原 start DTO 仅在内部保存；源 checksum 还包含完整 SQL row stamp。原读权在首次查询前、完整读取后和 session 结束后复核，start 清单也按完整原件重新读取。新增／删除／改写／撤权不能借已取得的引用逃过末次检查。原 SQL Task／准备／派发记录均为业务事实；本笔只读取证和评测，不执行任务调度或改变生命周期。

## 重建与判定

观察器从原派发请求开始，按完整 native Run 链与每个父 Run 的最后一份实际准备事实重建：

- 初次开始输入：原派发器明确发送的 tenant、task、correlation 和 trace，及原 schema 默认字段。
- Checkpoint 请求：该 Run 的原开始请求，加独立 SQL 的当前完整 bootstrap。
- Checkpoint 结果：原准备 operation id／receipt checksum、下一代际／父 Run、输入修订／摘要和原 deadline。
- Continue-As-New 与子 Run 开始：原开始请求保留业务上下文，只替换为上条独立接续引用，projection_sequence 清空。

准备 Activity 自己会分配 projection_sequence，不能把其请求直接等同于开始输入；Checkpoint 使用开始请求，Continue-As-New 明确清空该序号。多次补参以原修订序列选择当前准备，保持 Task 的原时间额度。旧 M2 普通接续或缺少独立来源时不猜测 Agent reference，不补造通过。

四类载荷按实际 Run／Activity 清单推导计数，完整 DTO 逐字段核对。完整原件缺失时，已经独立掌握的基础字段和清空序号规则仍可产生已知失败，不能被其他缺项降为未知。接续缺少唯一完成的原生 Checkpoint 单列为未核验。已知差异进入原 16 项断言中的 privacy_and_scope 失败；四面一致仅证明这些载荷，case_privacy／full_history_privacy 固定 not_established。

正式工厂沿已接通的准备来源装配本笔读取；案例、完整来源双读及归档结果读取包含原派发事实。持久化与 OpenAPI／TypeScript 只增加有限计数、摘要和固定码，原输入、派发 payload 和 bootstrap 不进入公开结果；界面新增“启动或接续输入与独立保存的原件不一致”的说明。

实现／验证指纹包含实际转换器、Workflow、Checkpoint 读取与派发器代码资源；当前标准 Python 镜像安装全部 workspace 包，缺资源时拒绝取证。没有新增依赖、迁移、预算、权限动作或第二套执行内核。完整修改文件和逐文件摘要见[证据清单](evidence/m3_s5_history_task_input_contents_20261023.json)。

## 验证与真实边界

最终 Python／运行来源 SHA：`e7f81e1850b254c67be912742206701f380f41f21fea6dcb5944d13b7baf05b5`。**354 项唯一 Python 测试通过，0 失败、0 跳过、0 unexpected**：246 项原件／输入／来源／边界和架构回归，46 项案例、结果持久化与归档，62 项临时本机 Temporal／M2 与 M3 归档和严格 Replay。三组使用上述同一源码、真实 exit 0 与完整测试清单；开发与旧来源结果不重复计数。

前端评测结果页面 9 项组件测试通过，覆盖新增启动／接续差异说明以及原权限／刷新边界；全仓 mypy 1,419 源、Ruff／1,828 文件格式、前端类型／lint／受影响文件格式通过。生成 OpenAPI／TypeScript 可重现，20 项 S0 冻结来源保持；公开 schema 不含私有完整输入和派发来源。严格资料与密钥扫描以证据清单的实际回执为准。

新增软件组合使用真实准备生产器的 SQL 格式、正式 protobuf converter／历史提取器、实际独立来源读取和实际案例判定；外部 SQL、IAM 查找与 SDK 发送明确为软件端口。原生内容在真正的开始／接续／Checkpoint protobuf 上改动，再经正式提取器重读；覆盖其他原生因果链接仍一致时的完整差异。实际 TemporalTaskClient 的 SDK 端口另捕获真正发送 DTO，与独立 SQL 投影比较，未用第二个手写请求构造器冒充发送。

覆盖完整匹配、多次补参、原件／旧输入缺失、已知差异与未知并存、错误的原请求／接纳状态／命令、相邻 tenant／task 隔离、16 KiB UTF-8 上限、重复／变化清单、最后撤权，以及安全公开契约。新观察还实际经完整 180 案例结果保存、回读和当前来源重验。软件组合不证明真实数据库、模型或实际费用。

临时本机 Temporal 继续核验初次输入、人工等待与父／子接续的实际开始／接续输入、真实 Worker、取消和严格 Replay；业务模型／SQL／工具端口保持明确。独立 M2／M3 留存 History 继续回放。没有运行原持久环境或业务浏览器；组件测试的既有 Ant Design List 弃用和 jsdom 伪元素样式警告保留。远程 CI 未运行。

开发阶段首次有两项预期匹配失败：旧合成夹具把恢复 Activity 的序号 2 也写入 CAN／子开始输入，实际 Workflow 明确清空；夹具已修正，没有放宽序号比对。类型检查发现一项测试的可空引用标注，已明确原引用。首次完整核心 209 通过／2 失败：旧边界测试重分配了 native target，却未同步重分配新保留的完整开始输入；测试现同时改原输入归属，生产校验保持。该来源未结束的软件组已按精确本轮进程组停止，退出 -15 原件保留；最终统一来源重新执行，不借用首次已通过的 62 项原生结果。

## 遗留与下一步

本笔不代签完整 History 内容、原始 metadata／header／marker／search／identity／Failure 和子链语义，也不证明准备／派发／采集／归档／下载当时的完整 IAM 或进程日志／Trace／导出窗口。SQL 原件是独立内容来源，当前读权不能代替发送时授权；一致比较不授予执行或发布资格。

接续结果登记 wrapper 和其余载荷的独立原件，再完成全进程取证、真实主备／计量与费用、三轮、业务浏览器及 S6—S7。原待确认的运行包须先按当前来源刷新和预检，旧 2 Task／2 元占用、0 次模型发送／回执和原失败保持；S8 仍需另行授权。冻结 S0、24 项最终标准及 500／100／30／1 元上限保持。
