# M3 S5 原生交付载荷与独立原件核验执行记录

日期：2026-10-23。基线：`90a15c23445671c367aecb26595b8208edf4b707`；分支：`codex/m3-limited-parallel-20261004`。

状态：实现与定向软件／临时原生验证完成。整例隐私、真实运行和 M3 尚未验收；原存储探针／校准请求继续待原确认，不重复执行或登记身份、资金。

## 原问题及实际实现

`TemporalEvaluationHistoryReader._delivery` 原先只保留六项引用，丢弃 `InspectTaskArtifactResult`／`TaskWorkflowResult` 的完整 `content_summary`，也没有提取 `RECORD_RESULT` 输入。SQL／Evidence／实际 Artifact 的历史读取独立核对了原回执及四项摘要，但结果同样只返回简化投影。因此三处原生摘要被改写或加入额外正文时，简化引用仍可相同，没有进入独立案例失败判定。

现保留 DELIVER 的完整原结果、RECORD_RESULT 的完整输入和准备结果、Workflow 的完整原结果。原件仅在内部来源中使用，任意摘要不作为安全展示；新增完整结果与 Task／Run／简化引用的身份不符时拒绝。原始 protobuf、业务异常、Workflow 执行与旧 History 不改写。旧可选字段省略时仍按原序列化，缺少旧原件不补造。

`SqlEvaluationDeliverySources` 只有在原 operation receipt、受保护 Evidence、完整子结果与实际 Artifact 字节及四字段摘要全部一致，并完成当前权限和最终来源围栏后，才返回独立完整回执。未验证来源不能携带该回执；其摘要只允许实际 v1／v2 profile、结果数量、Tool 次数与实际 manifest 摘要。

新的应用核验器从完整原生活动清单推导三类应读载荷数量，与独立原回执逐字段核对，不接受调用方筛选的成功子集。已知差异优先于缺证，缺失原件保持 `not_recheckable`；三类全部一致仅记该交付面的 `verified`。完整 History 与整例隐私固定为 `not_established`。案例判定保存的观察只有计数、校验和、来源 pin 与固定原因码，已知差异使原 `privacy_and_scope` 为 failed，并进入同一结果持久化及旧新来源核验。

公开结果契约新增的观察不包含原件或任意摘要，OpenAPI／TypeScript 同步生成；界面将本项失败解释为交付内容与独立原件不一致，不新增内部原因码展示。当前读权、原冻结规则和发布资格保持。

## 验证与证据

最终 Python／运行核验来源 SHA：`84cf3b594960761fc337a7c5eca6f9eba60feb629f1a9d3f70ae24dc8338faeb`。**279 项唯一 Python 用例通过，0 失败、0 跳过**：核心历史／来源／独立判定 223 项，完整结果保存／回滚／读取 29 项，临时原生 Task 与 Replay 27 项。前端完整软件组合 **504 项通过，0 失败、0 跳过**；生成契约及界面文件另按修改清单记录实际字节摘要，不能把 Python 来源指纹称为全部前端来源。

新增 12 项测试使用真实软件 producer／SQL、权限、Artifact／Evidence 读取算法，但 SQL、模型和原生传输明确为软件端口。构造实际 protobuf，经正式编码与原读取器解码后进入独立回执比对和案例判定；它不是实际执行的企业 Task 或真实模型评测。分别替换三处摘要、交付 operation／源 Artifact，证明原件保持且差异到达实际案例失败；缺项与已知差异共存时失败仍保留。另验证公开契约没有原件／任意摘要投影，旧缺省不补写。

另使用测试拥有的临时 Temporal 服务执行原 Task 内核与 Replay，核对新提取与现有成功、取消、重试、补参、审批／拒绝、失权和观测路径兼容。该临时原生运行仍不等于原 PostgreSQL／S3／模型环境验收。

全仓 mypy 1,400 个来源、Ruff、1,806 个文件格式、前端／契约类型和前端 lint／格式、可重现 OpenAPI／TypeScript 通过。冻结来源、严格资料与密钥扫描以及全部命令／退出码／原件摘要见[证据清单](evidence/m3_s5_history_delivery_contents_20261023.json)。前端 JSDOM 的伪元素提示与 Starlette 既有弃用提示保留；未进行浏览器验收。

失败保留：早期 CAN 时序 fixture 改成继续运行却留下旧完成结果，已显式移除其旧完整原件，生产校验未放宽；动态 protobuf 构造及状态 Literal 的类型推断已用明确类型修复。首次 251 项组合为 249 通过／2 失败：新完整回执身份校验抛出的 ValidationError 未转换为有界业务错误，现已修复；另一项在修改 verifier pin 期间由完整来源双读围栏拒绝。该批来源前后不同，不计最终验证。固定全部源码后完整 29 项持久化复验通过。

初次生成契约发现预期的新字段漂移，现按正式生成器同步并验证可重现。首轮前端实际执行全量 504 项，503 通过／1 失败，原因是新测试使用了与既有界面不同的判定文案；测试已按真实“失败”标签修正，未改产品判定。最终全量前端再次通过，初批及开发阶段原件不覆盖。

## 遗留与下一步

本笔只覆盖交付 Activity 结果、登记输入中的交付结果及 Workflow 最终结果；不覆盖登记 Activity 的其余准备载荷、全部 N+5 个 Activity、memo／header／marker／search attributes、原生身份、Failure 与子链语义。当前已有 raw boundary v1 继续保留其缺证语义，不能由本笔局部一致改写为完整隐私通过。

下一步继续完整 History 内容来源与字段绑定，以及固定验收进程的 stdout／stderr、Trace／指标完整窗口。采集／归档本身、早先 M1 创建／上传、API 入队与下载／导出来源、真实主备／计量、三轮、浏览器及 S6—S7 仍待完成；S8 仍需独立授权。冻结任务书／S0、架构、依赖锁与预算不变。
