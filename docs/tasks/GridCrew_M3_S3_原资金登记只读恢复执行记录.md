# M3 S3 原资金登记只读恢复执行记录

日期：2026-10-22。输入 `071123bc857f7ebee00e355373f94d30b3f68c80`，分支 `codex/m3-limited-parallel-20261004`。本轮接续运行包准备：身份创建可复用既有受保护服务接口，原资金池已有登记命令，缺少不调用命令的原回执读取入口。现补齐该入口；没有实际启动服务、赋权、登记资金池或请求模型。

## 修改文件及行为

- `packages/py/contracts/.../model_budget_enrollment.py`：提取原固定 aggregate ID／请求摘要函数，原值和回执结构不变。
- `packages/py/application/.../model_budget_enrollment.py`：读取前后核对当前显式 `model_policy:read`，以固定对象 ID 查权限，组织／空间的集合预检不能代替租户权限；只返回当前租户的原回执。数据库不可用有独立 503 类型，不解释成可重新登记。
- `packages/py/persistence/.../model_budget_enrollment.py`：只读核对原 Pool／Outbox、事件归属／版本、固定摘要与严格结果。原创建者可以已失权，当前读取主体仍须有权；正常投递状态不影响历史。无新账户、占款、结算或成功变更记录。
- `apps/api/.../model_budget_routes.py` 及 OpenAPI／TypeScript 生成契约：新增私有 GET，正常响应禁止缓存，明确 403／404／422／503。原 POST 和固定幂等键继续沿用，读取不重建回执。
- 新增 `tests/test_m3_funding_enrollment_read.py`、扩展 API 测试；新增 `tests/integration/test_m3_model_budget_enrollment_read.py` 的 5 项真实 PostgreSQL 用例，并进入数据库必需清单及离线准备。
- 权限补充、[运行手册](../runbooks/M3_FUNDING_ENROLLMENT_READ.md)、状态、实施计划和索引：区分原登记／真实余额、单库来源／唯一原预算数据库，明确缺失或不可用时不能自动新建资金。

该查询不是第二套账本或运行准入，不证明完整计量、实际余额或可发送。Model Gateway、原预留／结算事实、500／100／30／1 元和 S8 边界保持。

## 实际验证

源码指纹 `56a2f3fba9520a72cff7ee404a565a6f44b3ec8bf1069c9acc366af8ad656d7b`。最终 184 项相关软件检查全部通过，零 failed／skip／unexpected，实际 JSON／JUnit 和命令回执保留；存储及认证端口明确是软件替身，不冒充真实数据库／OIDC。补充不可用语义前的 182 项结果另行保留，不覆盖为最终结果。原 Starlette／anyio 弃用提示保留；初稿的导入及行宽提示已修正。

mypy 1295 源文件、9 文件 Ruff／格式、生成契约重现、契约包及前端 TypeScript 类型检查、S0 原 20 份冻结来源通过。13 份历史原件和两份锁保持；无新增依赖、迁移或实际环境文件读取。资料基线、链接、密钥扫描和格式以最终回执为准，不使用历史 main 专用 `--check-git`。

当前数据库范围为 21 模块／142 项实际发现，执行数为零。新增 5 项准备核验真实原回执、空库读不登记、停用／组织范围拒绝、独立当前读取者恢复原创建者回执。测试使用已证明归属的独立合成库，重建 `public` schema，不能指向原运行资金库。新私有计划仅离线核对；此前 0051 的 129 项通过和上一轮 137 项准备不替代当前执行。

未重跑完整 Python 范围，旧 `0d65f9f` 的 6113 项全量保持原提交归属。未运行远程 CI、模型、Docker、真实数据库或前端预览。

## 遗留与下一步

继续补齐独立环境启动／停止的受控运行包、实际执行和独立采集身份、已有 Release、原持久资金和私有对象存储，完成对应真实验证后才能请求模型运行。读取原登记不能代替原账目的核对，也不能证明新克隆／空卷已恢复完整资金来源。

0052／142 项数据库、固定模型聊天计量、账户／账单、真实主备、720 case-run、业务浏览器和 S6—S7 尚未完成。用户两家 Key 仍在原位置，本轮未读取或复制；校准与正常模型调用保持关闭。机器证据见[本轮索引](evidence/m3_s3_funding_enrollment_read_20261022.json)。
