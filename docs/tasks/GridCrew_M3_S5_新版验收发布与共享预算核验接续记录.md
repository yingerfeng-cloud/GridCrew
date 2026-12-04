# M3 S5 新版验收发布与共享预算核验接续记录

日期：2026-10-24。承接提交：`2cb2290d124225b6e2ed76a6e674038ccd086e88`。本轮完成新版验收口径的发布准备，**正式配置未选择新口径，不代表真实员工发布或 M3 验收通过**。

## 实现与边界

沿[最小执行方案](GridCrew_M3_真实验收最小执行方案.md)及仍为 Proposed 的 [ADR-014](../architecture/adr/ADR-014-m3-usage-based-acceptance.md)，复用原发布权威、唯一资金池、原生命令、锁、原子事实、Audit／Outbox 和完成回执恢复。没有新建发布内核或财务平台。

旧规则仍要求原完整账单与判定。新版结果须显式选择；普通岗位案例必须有模型发送，完整 180 案例、三轮、岗位切片、16 项断言、路由／事实／权限／隐私／延迟及预算条件继续核验。发布前重算逐例占用和原岗位／轮次上限，不接受缺少维度的自洽 `passed`。未知结果记录阻断事实，不能生成发布记录；升级仍需对比原已发布版本，不自动改绑或激活空间。

新版共享预算观察按原账本重新计算保留与结算，允许在关联、汇总与上限均有效时表达“有保留预留的预算控制已核验”。它不表示所有账单已取得，不释放预留、不将费用记零；缺来源、关联或汇总不符、超授权／超限、正向实际账单差异继续未知或失败。视图只增加核验口径与“有／无保留预留”，不返回其他 Task 的余额、身份、金额或精确数量。

读取口径进入来源校验值，并随原发布 proof 保存；在原资金池锁内再次核对同一口径、原来源与当前规则。评测、共享预算与最后事务的口径不符即拒绝。已完成的旧回执依原身份恢复，不重复发布。

准备的 `PreparedReferencePublicationComposition` 与标准组合共用配置和服务，入口默认拒绝；正式 API／Worker 仍使用原标准组合。界面独立说明保留预算与账单状态，并拒绝不一致的口径元数据。规则／运行许可仍使用原待确认事项，不重复提问。

## 修改文件

共 16 个实现、测试和生成文件：

- `packages/py/contracts/src/gridcrew_contracts/publication_funding.py`、`employee_publications.py`：可选的核验口径、保留标志及评测／资金口径一致性。
- `packages/py/application/src/gridcrew_application/publication_funding.py`、`employee_publications.py`：原账本观察、新版完整发布条件和原当前权限／来源核对。
- `packages/py/persistence/src/gridcrew_persistence/publication_funding.py`、`employee_publications.py`、`employee_publication_factory.py`：来源口径、原资金池锁内复核和未注册的默认关闭组合。
- `apps/web/src/PublicationFundingCheck.tsx`、`publicationFundingApi.ts` 及对应两份测试：保留预算说明和不一致来源拒绝。
- `tests/test_m3_usage_publication.py`、`tests/fixtures/m3_employee_publications.py`、`m3_evaluation_comparisons.py`：新旧口径的明确软件向量、原提交／恢复／比较及预算边界验证。
- `packages/ts/contracts/openapi.json`、`packages/ts/contracts/src/generated.ts`：同步可选字段；无新依赖、表或迁移。

## 验证

Python／运行期来源：`e06893a530cb34035f3ad1e177578988e43818b132b05cdb4a0c51a48716f19d`。16 个改动文件含 TS／TSX／OpenAPI 在最终检查前另行固定哈希，检查后核对；终态原件与哈希见[机器记录](evidence/m3_s5_usage_publication_20261024.json)。

- 132 项唯一后端／临时原生用例通过，含新增 18 项和原生／Replay 4 项；0 failed、0 skip、0 unexpected。原生 4 项已包含在 132 内。
- 35 项前端断言通过，含新增 5 项；无失败、待执行或跳过。Python 类型（1524 文件）、Ruff／格式（1959 文件）、接口契约复现、S0 冻结 20 项、秘密扫描、TS 类型、Web lint／格式／构建通过。
- 严格基线／Word／原型／归档检查通过；13 组终态检查及检查前后固定的 16 个文件哈希均已核对。

早期失败保留：新发布检查一度将候选岗位字段误用于原 Dataset 切片，正常向量被拒绝；已按固定 Dataset 的原案例岗位核对，未降低 20 案例／岗位要求。保留预算夹具一度用既有结算额代替原预留额，已修正为保留原完整预留；类型与错误文案匹配问题也已修正。首次完整命令的 128 项软件用例通过，4 项原生测试在启动前被沙箱以 `Operation not permitted` 阻止；之后经有界工具审批，在同一源码以缓存临时服务完整复验 132 项通过。早期次数不重复相加，失败日志保留。

正向发布结果、SQL／锁／IAM／部署／HTTP 为明确的软件端口；原生使用自动关闭的临时 Temporal 测试服务，不连接原 PostgreSQL、Docker、模型或浏览器。保留原组件弃用、jsdom 和构建体积警告，不以本轮扩建界面。软件向量与临时 Replay 不是实际模型、真实账单、既有 M2 历史或完整灾备验收证据。

## 遗留与下一步

实施仍在 S5。下一步接通默认关闭的正式启动配置及完整独立来源组合，再按原待确认方案修复存储并推进真实主备、员工任务、三轮／720 case-run、浏览器和恢复；S3—S7 的真实门禁尚未闭合。

本轮未改原环境和资金，旧 2 元占款保留、0054 未应用，没有真实模型发送、Docker／数据库复验、持久 API／应用 Worker 或前端服务器启动。新口径未获正式采用，S8 独立验收另行授权，M3 未验收。
