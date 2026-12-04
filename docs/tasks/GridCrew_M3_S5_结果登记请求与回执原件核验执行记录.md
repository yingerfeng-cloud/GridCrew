# M3 S5 结果登记请求与回执原件核验执行记录

日期：2026-10-23。起点 `b26dce2655008e8ccc4f653b6699566d6a2d9e16`，分支 `codex/m3-limited-parallel-20261004`。当前实施仍为 S5，本文不签署阶段通过、整例隐私或发布资格，不修改 S0 冻结及 24 项最终验收。

## 原问题与修改

上一笔已比较完整交付结果，另已核对准备、启动和接续载荷；但 `RECORD_RESULT` 的任务请求和完整返回 wrapper 尚无独立原件。只检查其中的交付结果，不能发现 correlation／trace、投影序号、额外正文，或 wrapper 中的 requester、审批、风险及输入数量变化。

正式 `SqlTaskAgentControlStore.record_result` 现在先校验完整入参，继续核验原交付实际字节、当前权限和原输入，再在同一交付／执行链锁及事务中保存完整私有 `TaskAgentResultRegistration`。原件使用既有 ActivityOperation 表，稳定身份由原 tenant／Task 决定；保存实际请求、实际返回、Scope／执行身份、native Run／build、输入修订与时间及摘要，随后提交原 `result_recorded` 投影。它是执行事实，不调度或推进另一套任务。

重试仍经过原当前权限和字节核验。已有原件必须完整相同，不覆盖请求、回执或时间；捕获或投影失败共同回滚。已存在旧投影但缺少新原件时不补写、不重算历史，也不把后来重试当成最初原件。原交付的 receipt、Evidence、Artifact 和补偿行为不改写。

## 独立读取与完整比对

既有 `SqlEvaluationPreparationSources` 当前 Task／execution 读取围栏内接通独立登记读取器；默认 Worker 和归档来源双读沿用既有装配。SQL 按 tenant／Task 枚举登记类型及稳定 operation 身份，第 2 项即拒绝歧义，完整文档 256 KiB 上限。核验原 operation 元数据、请求及文档摘要、Scope／Task／执行身份／Run／代际／parent／build／Release、输入修订，并要求唯一已提交投影的 Run、序号、状态和固定摘要一致。

在当前授权再次核对之后，登记与投影的完整清单和行摘要再次读取；Task 行及 session 后的当前权限围栏保持。邻近 Task 的对象不能混入，读取不锁库、不写入、不追加权限。

原生观察从完整 Activity 清单计算请求与完成结果两类数量，将实际解码的 `RecordTaskResultInput` 与 `PrepareTaskActivityResult` 整体比较。已知差异即使同时有缺项也保持失败；没有保存的旧原件、缺失 native 载荷或未匹配原件保持未知。两个载荷一致只证明这个内容面，不能证明整份 History、原执行授权或整例隐私。

新观察接入既有案例判定、归档双读、结果持久化与再授权读取；公开契约仅暴露有限计数、摘要、固定原因码及明确的未确立范围，原请求、回执和时间不进入 API。界面显示“结果登记请求或回执与独立保存的原件不一致”，不暴露原正文或内部原因码。

## 验证结果

最终来源 `76dafb74b469af2ecb86868b462f66b499a3fd35152f7e755c3ce164c620a807`。**456 项唯一 Python／临时运行检查及 10 项前端专项通过**：335 项核心（含 51 项新增登记核验）、46 项完整服务／结果／schema、75 项临时原生／文档 HTTP／M2 与 M3 归档和 Replay，均无 skip 或 unexpected；前端仅本轮评测结果页 10 项，未运行完整浏览器业务验收。命令、原件、逐文件摘要和真实边界见[证据清单](evidence/m3_s5_history_registration_contents_20261023.json)。

mypy 1425 份来源、Ruff 检查及 1836 份格式、前端类型／lint／格式、OpenAPI／TypeScript 重现和 20 份 S0 冻结来源通过；严格文档／原始 docx／原型／归档基线与密钥扫描另有最终回执。原生检查使用自有临时 Temporal 和 loopback 文档服务，模型、SQL、存储及外部业务端口仍按各测试声明，不能称为原环境真实验收。原始日志中的 Antd List 弃用和 jsdom 伪元素警告保留。

首轮开发检查原件保留：145 项通过、1 项失败、13 项 setup error。失败为新 schema 测试未使用仓库既有惰性生成配置；13 项错误为沙箱拒绝绑定临时 loopback 服务，不是模型或原数据库故障。另有新测试 protobuf 动态字段类型及返回值类型未完整标注，已按实际类型补齐，不使用忽略规则。最终验证使用明确的无真实凭据配置；临时服务仅使用本轮独立端口，不触碰原运行环境。

## 遗留与下一步

本轮没有调用模型、运行原存储探针、启动预览、刷新原校准包、执行原库迁移或重登记身份／资金。原 `c4f121cd-0c2f-4b8f-9c52-d427cef7c13a` 探针／有界校准请求及既有 2 Task／2 元预留保持，后续运行仍须原确认和当前来源刷新。

其他原始 History 字段、Header／marker／identity、Failure／子链、采集／导出原始权限以及完整进程输出窗口仍需补证；整例 `privacy_and_scope` 保持未确立。真实主备模型、计量／费用、完整三轮和版本对比、业务浏览器与 S6—S7 仍未完成，S8 另行授权。下一步继续这些完整取证及运行门禁，不能以本轮定向软件结果代替最终验收。
