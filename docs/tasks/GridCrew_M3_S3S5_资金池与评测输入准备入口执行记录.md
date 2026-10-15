# M3 S3/S5 资金池与评测输入准备入口执行记录

日期：2026-10-16；输入提交 `7c463a1`。上一轮完成[评测轮次与 Task 创建代码](GridCrew_M3_S5_评测轮次与Task创建执行记录.md)，本轮补齐资金池登记、案例输入准备接口及默认后台服务组合。前端、预览后台和 Docker 复验继续暂缓。

## 修改文件与行为

新增 contracts/application/persistence 的 `model_budget_enrollment.py` 及 API `model_budget_routes.py`。固定资金池登记仅接受严格空命令，租户来自可信身份，额度和授权引用来自已批准的 M3 配置。只有 development/test 中显式获得租户根范围 `model_policy:manage` 的主体可以登记；组织/空间或默认管理员权限不能替代。服务端校验当前租户、主体及成员状态，在跨租户共用的 profile 锁下原子保存既有 ModelBudgetPool、Audit、Outbox。

登记使用原 0023 的唯一 profile，不新增资金表或执行引擎，不创建账户/预留，不清零账本、不开放模型调用。重复登记必须有原成功记录且与当前池一致；更换有权限的操作者仍返回原创建者和时间，不能领新池。若池已存在但没有对应登记历史，明确拒绝将它认作新授权。

修改 `evaluation_dataset_routes.py` 和评测输入回执契约，增加固定数据集版本的 60 案例输入登记接口，复用上一轮实际 registrar。服务先重新核对来源、权限及原件字节，经现有 Artifact 服务保存固定 goal/parameters；客户端不能传入答案、输入、身份或通过标记。版本无效、撤权或额外字段在产生上传前拒绝；已有登记按原引用复用。

`InfrastructureRuntime` 现在实际装配资金池 service/SQL adapter、案例输入 registrar，以及评测运行准入与 Task writer 的全部既有 API 侧依赖。资金池/案例登记已挂接原认证、CSRF/Origin 和错误处理；评测启动尚无公开路径，因为模型资产、Worker 工厂和运行门禁未齐。**这只完成 API 准备工厂，不是 Agent/Tool/Dispatcher 全部工厂或真实执行完成。**

两条新增准备路径及租户/组织/空间、当前权限、重试和副作用边界见[权限增量](../architecture/M3_准备接口权限增量_20261016.md)。冻结矩阵和架构基线未改写；沿用现有动作，不向默认角色增加权限。OpenAPI 和 TypeScript 从实际路由重新生成，无手写第二套类型，无前端页面改动。

共享候选 fixture 已从应用测试模块移到 `tests/fixtures/m3_candidate_history.py`、`m3_candidate_evaluation.py`，原用例复用这些文件；修复单独执行 API 专项时依赖全量收集顺序的问题，未改变语料、期望或评分。

## 验证结果

新增 **35 项软件测试**：资金池策略/SQL 逻辑 18 项、HTTP 6 项、案例输入 HTTP 7 项、既有 Cookie/CSRF 路径新增 2 项、实际 API 工厂组合 2 项。相关组合专项 96 项通过（3.66 秒），工厂另 2 项通过（0.59 秒）；完整后端软件 **2212 passed / 273 deselected**，47.56 秒，0 skip，保留 1 个 Starlette 弃用提示。

测试运行实际权限评估、登记 service/SQL adapter、输入 registrar、默认后台构造及 HTTP 处理；当前 IAM 查询、数据库事务/查询、对象存储等边界为明确替身。工厂专项使用实际 AuthorizationService 和默认服务组合，只替换 SQL/对象存储边界；证明允许/拒绝传递和同事务写入代码，不证明 PostgreSQL 原子性或 OIDC/S3 真实联通。旧候选及 M2 归档回放包含在全量软件回归中，未重录或放宽历史。

mypy **633 源文件**、Ruff、**635 文件**格式、严格基线、S0 20 源冻结、OpenAPI/TypeScript 可复现、contracts/web 类型检查通过。类型检查没有启动前端。API、application、contracts、persistence 四包离线构建成功；精确源文件打包核对见机器记录。依赖声明及 Python/前端锁不变，未新增外部依赖或迁移，唯一 head 仍为 0036。

初次专项因共享 fixture 从测试模块导入、缺少全量收集时的临时路径而在收集时失败，已抽出稳定 fixture 并独立复验。更换操作者的反例发现通用 `mutation_metadata` 将幂等键绑定操作者，导致已有单例登记返回冲突；现为固定服务端操作键，当前权限仍每次核对，回执/账本不能重置。初次类型/导入格式问题已修正，最终检查通过；没有把失败或未运行项当作通过。

未连接 PostgreSQL、启动容器、预览后台或界面；未读取、复制、摘要、输出或修改真实 `.env.m3`/Key。本轮真实提供方请求和费用均为 **0**。源码清单、SHA 和运行边界见[机器记录](evidence/m3_funding_input_entry_20261016.json)；离线包位于忽略目录 `.tools/m3-funding-20261016/dist/`。

## 遗留与下一步

资金池及案例输入入口代码已接通，但实际登记、数据库约束/并发与对象上传仍待原生复验。继续补齐 Agent/Tool/Dispatcher 的正式工厂、实际模型计数/账号/价格资产、逐次 Gateway 权限和能力/交付回执，再开放真实评测启动。补参/审批/接管/Continue-As-New、主备/修复/费用、完整三轮与版本比较、发布/入职/灰度/回滚、浏览器及 S7/S8 均未完成。

本轮不签 S3/S4/S5 或 M3 完成。原 24 项标准、500/100/30/1 元上限、前端/Docker 暂缓及 S8 另行授权保持。
