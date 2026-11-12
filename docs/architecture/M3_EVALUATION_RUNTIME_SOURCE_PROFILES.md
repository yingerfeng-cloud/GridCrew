# M3 固定评测来源 profile

日期：2026-11-13。这是既有版本化来源绑定的增量，不改变 Temporal、Gateway、权限或评分权威。

原 `s09-publication.v1` 为三个 S09 审批案例绑定 Dataset 中的 `file.records` v1。新增 `review-claims.v2` 保留这些绑定，并为 `delivery_review-N02`／`N05` 在原有回执、来源之后追加既有 `delivery.claim` v1。profile 与完整映射的 checksum 均由服务器固定；调用方只能选择已知的精确 key／checksum 对。

新版不修改冻结的 Dataset、60 Goal 字节、请求 manifest、判定期望或历史 Run。回执与 claim 可以字节及 SHA 相同，仍须保留各自逻辑来源和 Artifact 身份。来源不按 SHA 去重。

Run 创建／启动和数据库图约束按对应 profile 验证实际 Dataset 的全部来源。持久化读取器在核对当前或历史 Run／Task／Dataset 链后，将同一 pin 传给输入构建器；消息前重验也使用该 pin，拒绝缺项、乱序及混用 profile。pin 作为私有核验元数据传递，不写入原 Goal 字节，也不单独授予外发权限。实际发送继续逐源授权并经过 Model Gateway。

迁移 0112 仅以精确旧正文检查替换原 `gridcrew_evaluation_run_graph` 函数，不更改触发器、关联约束、权限或业务行；存在新版 Run 后禁止降级。旧 pin 和缺省历史保持原含义。

前端新请求默认选择新版固定绑定；恢复已登记请求时保留原 pin 或缺省值，回读必须匹配原 key 和 checksum。checkbox 选择不自动启动评测，不代表人工批准或发布资格。

相关验证和范围限制见[修复证据](../tasks/evidence/m3_review_claim_source_repair_20261113.json)。前瞻性输入组合和临时 PostgreSQL 向量不代替真实 Task、完整三轮／720 项或最终 S7。

后续 Role6 复核上下文会明确该能力扫描完整交付 JSON 中的声明引用对。比较定位符只选择字段比较，不限制引用扫描；扫描器仍保留未知、未解析和超过 16 项的停止规则。该说明补丁随后在8094真实运行中仍返回拒绝，旧时点证据保留，见[对应证据](../tasks/evidence/m3_review_reference_scope_20261113.json)。

2026-11-13接续：V3只编码参数，仍要求模型复制完整typed能力引用。旧压缩删去引用校验值及input_schema_checksum的做法已撤回；严格响应Schema常量不代替模型上下文。恢复后的原提示词容量尚未通过，新精简不可变定义仍待实现，见[最新证据](../tasks/evidence/m3_complete_review_pins_20261113.json)。
