# M3 S1 策略版本与权限接口执行记录

日期：2026-10-12；承接 `0a7fb48`。按获批 V1.3/S0 冻结安排继续实施 S1。本轮实现策略作者侧接口，不签 S1 或 M3 整体通过，真实模型、预算账本和发布仍须 S3—S5 证据。

## 本轮结果

ModelPolicy、AutonomyPolicy、MemoryPolicy、DataScopePolicy、PromptTemplate 的 30 方法按冻结矩阵 M3-API-041—070 接入，采用既有 BFF/service bearer 认证、目标范围授权、列表裁剪/cursor、幂等和 If-Match。五类对象继续分别存入既有独立稳定表/版本表；未增加通用 asset JSON 表、任务状态机或第二套 Release。

正文是五类明确的 discriminated Schema：模型引用本次批准的 Flash/Lite 逻辑目标及固定参考价版本，限定 CNY 500/100/30/1 元和调用/Token/超时/修复上限；价格引用不表示账户实测通过。自治最多 L3，高风险审批不能关闭；记忆只允许 Task/明确会话，长期写入关闭；数据范围只允许合成非敏感来源和实际权限/空间引用；提示词有有限正文和变量。禁止端点/Key、调用开启、账户已验证、发布通过等客户端断言。普通 API 不接收私有凭据值或可导出凭据引用。

稳定对象创建与版本追加使用真实 SQL 同事务写入 Audit/Outbox；当前 revision/version 双重 CAS，重复操作返回原版本，异参冲突。读回重新解析严格正文并重算 SHA，损坏或错误身份拒绝。历史版本不变，禁用状态阻止新版本。共享的只有范围元数据和事务机制，四类 Registry 的独立语义/绑定及既有公开契约保持。

新增 `0019_m3_data_scope_references` 及 ORM，把新 typed DataScopePolicy 的权限版本和空间分别作为复合外键、不可变具体引用表。提交前验证完整清单，缺失/重复/越范围/坏摘要拒绝；原有描述性正文不改写、不冒充 typed 策略。升级回填已经存在的 typed 引用并拒绝缺失空间，带引用历史不能降级丢弃。实际保存再次锁定作用范围及目标版本，防止悬空。作者只能选持有的权限/范围，不能靠 DataScopePolicy 创建 IAM 授权。

提示词正文只留在受控不可变版本表。Audit/Outbox 保存版本/摘要，幂等重放在授权后从真实版本重新解析；审计读取或事件投递不会顺带获得 Prompt 全文。策略读/管理动作、owner 与关联来源逐一核验，未授权总数/分页不泄漏对象。

## 默认权限准入修正

审查发现原 `tenant_admin` 默认动作列表随 ACTION_CATALOG 扩张，已包含之前新增的 Registry 动作，和冻结矩阵的“新动作须显式授权”不符。本轮保持原 M1/M2 默认动作，将 16 个 Registry 与 10 个策略动作从默认授予中排除。

数据库授权读取从真实保留角色/基线 policy business_key 组合判断 automatic baseline 来源；即使历史默认正文包含 M3 动作，也不能据此获得 M3 作者权限。原 checksum/历史正文不改写，原 M1/M2 动作继续有效。用户明确配置的独立 role/policy binding 可以按实际范围授予新动作；客户端不能传来源标志。真实 SQL 反例证明旧基线 M3 manage 拒绝、Artifact read 仍允许，纯规则反例证明显式授权有效。这是落实既定规则的修复，非新的架构决定。

## 修改文件

- 契约、共同范围元数据及作者用例：`runtime_policies.py`（contracts/application）、application 的 `authoring.py`；Registry 的旧元数据导出兼容保留。
- 认证/授权：application 的 `policy.py`、`access_control.py`、`registry.py`；persistence 的 `authorization.py`。
- SQL/迁移/投递：persistence 的 `runtime_policies.py`、`registry_models.py`、`event_delivery.py`；`migrations/versions/0019_m3_data_scope_references.py`。
- API：`runtime_policy_routes.py`、`runtime.py`、`app.py`；两个旧测试 runtime 加未使用的类型成员。
- 生成契约：`packages/ts/contracts/openapi.json`、`src/generated.ts`。
- 测试：`test_m3_runtime_policies.py`、`test_m3_authoring_admission.py`、`tests/integration/test_m3_runtime_policy_api.py`，旧迁移测试承接最新 head。
- 本记录、[机器证据](evidence/m3_s1_runtime_policies_20261012.json)、任务索引/实施计划。

没有改写 0001—0018、两锁、20 份 S0 冻结源、M2 accepted 标签或 Workflow/Worker 注册。S0 仍是设计冻结，实际价格、模型能力和费用账本仍待验证。

## 验证与失败

最终完整软件 **998 passed、175 integration/e2e deselected、0 skip、1 原有弃用 warning**；真实 SQL/ASGI/M2 回归 **59 passed、0 skip、0 warning**，最终外层资源库存一致。全仓库 mypy 373 文件、Ruff/格式、严格产品/原型/Word/归档基线、安全扫描、接口复现和工作区 TypeScript typecheck 通过；TS 契约 2 测试通过。

确认仅新增 30 方法，每个旧 operation 和旧 component Schema 与 `0a7fb48` 字面一致。Native 范围包括空库/带 M2 数据升级及 metadata check，旧 Registry/M1/M2 门禁，五种策略实际创建/裁剪/版本/重放/CAS冲突/异租户/owner拒绝；独立新空间仅由 DataScope FK 阻止删除，权限缺失及未持有动作拒绝；真实旧默认角色准入、Prompt 审计隔离，全部 30 方法的 401/跨源拒绝及业务事实不变。

首轮新增 7 测试 setup error 来自夹具导入被清理，原 48 检查通过；显式保留 fixture 导入后修复。ActorType 测试导入、类型/格式中间失败已修正。第四轮每请求 cookie 弃用警告改为客户端 cookie 状态后消除。最终测试后的单处缩进格式整理以 Python AST 等价回执说明，不改变行为。

第一/三/四轮严格全局库存断言失败；差异仍仅默认 `bridge` ID，原因未证实。本轮容器/专属网络按完整 ID/标签删除，原其他容器/卷/具名网络保持，未放宽断言或重建默认网络。第二及最终第五轮库存一致；所有失败原件/名字证据分别保留，不回写失败，不签 S7 全局资源合取。

SQL/ASGI 正向主体仍是受控 fixture subject，实际授权数据来自 SQL；它不能当作新接口原生 OIDC/浏览器证明。没有真实模型/业务工具外发、评测回合、正式发布或部署；本轮模型费用 0。没有把数据 scope/Prompt 版本创建算成实际智能运行。

## 遗留和下一步

完整 S1 仍需 Connector 环境/Knowledge 来源管理、实际新能力绑定、草稿/候选管理与闭包作者解析；S2 的至少三模板、真实八步/续编/CAS/候选界面尚需实现。接下来连接策略引用与真实草稿/候选构建，补足环境和知识管理，再验证装配界面。S3—S5 按获批阶段完成 Gateway/预算/回执、真实 Skill/来源 Fixture、三轮及正式发布；S6/S7 需要完整 History/恢复/新克隆/空卷/浏览器合取，S8 另行授权。
