# M2 真实历史归档、脱敏与离线回放

状态：S6 已单独提交 `614c130`；S7 完整实施门禁已通过并随阶段提交冻结候选，见[最终S7引用](../tasks/evidence/m2_s7_final_gate_references.json)和[执行报告](../tasks/GridCrew_M2_执行与验收报告.md)。S6 历史归档/Replay、真实未观察续Run及阶段合取证据见[最终S6引用](../tasks/evidence/m2_s6_final_gate_references.json)。归档本身不是灾备备份、业务执行成功证明或 S8 独立验收，S8尚未执行。版本仍为 Temporal Server 1.31.2 / Python SDK 1.30.0。

## 1. 归档来源与完整性

`tests/fixtures/m2_history/` 保存四类自有合成 fixture 的真实完整 History：成功、等待补参、等待审批、取消/真实补偿，共八份父子历史。没有客户、生产身份或原文件正文。补参与审批样本在原 Task 的 live Query 确认等待后采集，之后再次核对等待；不是裁剪完成 History 伪造等待。成功样本与补参样本具有相同 Task/Run，后者事件恰为前者的完整前缀。

每类 `manifest.json` 保存原 Task/Run/Namespace、采集时间、锁定 Server/SDK、生产测试文件、源文件 hash、历史事件数/末事件、原生 build、原 History hash、归档字节 hash 和脱敏路径。等待样本来自 Git 对象 `701b19b9de2f285a0f81d0720f77795bb6c5af4f` 的真实旧 Worker；成功样本保留 S5→S6 两个实际 native build。元数据明确采集时 S6 尚未提交、候选未冻结，不能将 parent commit 当 S7 候选。

Query 的 `phase` 是运行观察，不是终态权威；例如成功样本的最后 Query 仍可能是 committing_approved_result。Completed/Canceled 结论必须核对原生末事件和真实业务/成果证据，不由 Query 文本或最后 Activity 推断。

## 2. 精确脱敏，不改执行语义

`tests/m2_history_archive.py` 只由两个已登记的真实 fixture 测试调用，导出目的地固定、拒绝 symlink 和既有 case，普通测试不写归档。导出前核对父/子 Workflow ID 属于同一自有 Task，并以当前代码回放脱敏后的完整历史，失败不输出样本。

仅移除三类非执行字段：进程/本机 identity、sticky 队列中的本机名称、异常栈本地路径。保留正常业务队列、事件 ID/时间/顺序、patch、所有命令与结果 Payload、UUID/摘要、审批和真实 build；`gridcrew-command:<UUID>` 取消身份是回执证明，不能脱敏掉。合成 UUID 不是生产个人标识，任意换 UUID 会破坏摘要/幂等/父子关系，禁止这样“匿名化”。

安全门禁解码所有 json/plain Payload 后递归检查，不能只扫描外层 base64。原生搜索属性仅接受锁定 SDK 的已知 type metadata；缺 encoding、额外未知 metadata、任意 binary/加密/自定义 codec、有凭据/Token/Cookie/邮箱/文件正文的字段或文本均拒绝，不通过删 Payload 解决。binary/null 只接受空内容。安全错误只打印字段路径，不回显内容。

History JSON 使用 SDK 原生序列化并固定 SHA，只有该目录的 `history-*.json` 不经通用格式器改字节；manifest 仍由通用格式器检查。此精确格式例外不关闭安全、完整性或确定性门禁。

## 3. 必须执行的离线门禁

```bash
.venv/bin/python -m pytest tests/test_m2_history_archive.py -q
```

无需 DB、S3、OIDC、浏览器或 Temporal Server。全部八份历史通过标准 SDK Replayer（保留默认确定性检查）；缺样本、hash 改变、事件/父子范围错、真实等待反例不成立、安全扫描失败或不可重放均失败，不 skip。附带测试验证同 Run 前缀、脱敏幂等、编码内秘密、缺/坏 metadata、未知 codec 和拒绝覆盖。该文件纳入普通全仓 Python gate，不能仅在可选 integration 中运行。

普通真实兼容/补偿测试不设置 `GRIDCREW_M2_HISTORY_CAPTURE_ROOT`。初次采集命令及实际结果记在实施计划第 13 节；已有归档不得自动覆盖。未来需要新增版本样本时追加新 corpus 并保留旧兼容样本，先核对来源/范围和审核差异，不能删旧样本来让新代码通过。

## 4. 续 Run 尚无 Worker 的物理边界

`test_m2_continue_as_new.py` 的 `8-True` 用例使用真实 Server、真实八轮输入/审批及冻结阈值。测试专用 loopback gRPC 故障夹具逐字转发实际 RPC/回包，只暂存本 Task 新 Run 的真实 Poll/eager Workflow Task，绝不构造任务/History/结果。Token 只在内存中；原 Worker 实际 shutdown 后才取新 Run 原生 History。

此时父 Run 已 ContinuedAsNew，新 Run Started 但没有 WorkflowTaskCompleted。验证器返回 observation_pending，应用映射为 WorkflowHistoryUnavailable；公平对账只标 unknown，不伪造 build、不提前追加执行链或终态、不生成成果。新 Worker 直连真实服务后，原 Task 在同一链合法推进并正常交付，旧命令去重/迟到旧 Run/原生 Replay 均继续验证。断开本次故障代理产生的取消/连接警告不是普通优雅退出证明；正常退出仍见独立旧源进程门禁。

## 5. 保留与恢复边界

仓库归档只包含可公开的自有合成历史，用于版本兼容，随源代码保留；不是通用生产 History 下载器。真实服务的 Namespace 保留期必须单独核验和记录，当前本地 Compose 初始化为 1d；关闭 History 过期/不可见仍保持 unknown，不能据此认定成功、删业务事实或导入此 JSON “恢复”原任务。

真实 History/业务/身份/对象备份必须受控、不得提交密钥或敏感原始 dump。S6 的协调恢复证据不能代替 S7 全新克隆/空卷与恢复后浏览器复验；归档或离线 Replay 同样不能替代这些门禁。详细失败/修复、验证和剩余项见 [M2 实施计划](../tasks/GridCrew_M2_实施计划.md)第 13—14 节。

## 6. S5 之前的三路径兼容样本

S7 发现外层 History JSON 的 patch 文本检查不成立：原生 `core_patch` ID 位于 base64 编码的 `patch-data` Payload。`native_patch_ids` 解码该原生 Payload 后核验。已有 S5/S6 success 样本确实包含 S5 budget/order patch；它只能证明自身历史可重放，不能证明没有这些 patch 的旧分支。

`tests/fixtures/m2_legacy_history/` 追加普通成功、审批成功（父/子）、无副作用取消共四份完整真实历史，源为精确 Git 对象 `109483418c92474df6153ac6e4c3c0f4134aaed6` 的 S4 Workflow/Domain/Contract。Worker 导入路径、源码 SHA、原生 build 和三条路径均校验后，由当前 Replayer 严格通过再导出。仅按第 2 节脱敏，四份原生 JSON 字节精确排除通用格式器；manifest 不排除。既有 S5/S6 样本不覆盖、不删除。

这组是旧源码在新自有服务上的真实复现，不是已保留旧 Task 的续跑，也不是恢复。S4 没有 S5 才实现的业务取消 Update，取消样本由原生 Cancel RPC 生成；当前业务取消/权限/补偿必须另过真实门禁。独立空 S7 源使用专属 UUID 数据库及 Namespace，不能混入其它回归库；失败保留原事实，不以改状态或删除失败记录修复。

离线必需入口：`.venv/bin/python -m pytest -q tests/test_m2_legacy_history_archive.py`。它执行四份实际 Replay、初次输入为空时省略新增可选字段的真实 wire 检查，以及外层文本扫描漏判的反例。正常集成重现不设置 `GRIDCREW_M2_LEGACY_HISTORY_CAPTURE_ROOT`，不会覆盖已有 corpus。S7 统一入口、完整恢复和最终候选门禁已通过，S8仍须独立复验，不能用此离线入口代替全量。
