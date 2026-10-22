# M3 S3 单 API 真实登录与受保护资产核对执行记录

日期：2026-10-22。输入提交 `d7d655a0ece730edcdb8156cc27b2ab6de42fed1`，分支 `codex/m3-limited-parallel-20261004`。本轮按用户“允许单 API 用于登录和资产准备”执行上一轮具体应用方案，模型、校准、应用 Worker 和前端保持关闭。

## 已执行与真实结果

原应用计划 SHA `2d426fe0e00f2008834688e59d006903352a5e26f4d2b918b40de84efed9e2fe`，执行源码指纹 `95ad452e6235c9940c2cd1af98a0d686cc955bb4bb9a8dfa48be856833381cee`。入口在重新核对原七项基础资源、真实只读 schema／初始化和实际内核锁后，前台 `exec` 为单 API；实际自有终端会话为 `28356`，该会话启动日志的 PID 为 `24259`。地址 `http://127.0.0.1:36556`。不依据端口猜 PID，不重建、迁移或重新初始化原库。

| 范围 | 实际结果 |
| --- | --- |
| API 存活 | `GET /health/live` 返回 200 |
| 基础依赖／完整就绪 | PostgreSQL、Temporal、S3 均为 `ok`；三类 Worker 均为 `unavailable`。现有聚合契约返回 HTTP 200、body `degraded`，完整系统未就绪 |
| 人类登录 | 原 Keycloak 真实表单／Authorization Code／PKCE S256／API callback 完成；真实 `/api/v1/me` 回读原管理员及原租户，未人工创建 Session 或 Token |
| 当前权限／资产 | 真实会话读取当前权限、服务、角色、策略、分配和 Release 清单；Release 数为 0 |
| 会话撤销 | 真实 CSRF／Web Origin 退出返回 200，随后 `/api/v1/me` 为 401；未跟随最终前端跳转 |
| 固定私有桶 | 启动逻辑创建／确认原固定桶；带原凭据 `HeadBucket` 为 200，匿名列举为 403。探针未写入／删除业务对象 |
| 原服务认证 | 实际 client-credentials 令牌经 API 验证，已映射服务读取当前范围为 200；原未映射服务为 403，未修改该负向夹具 |
| 采集引用 | 私有清单按 model／capability／delivery 明确引用同一个原 ServiceIdentity、版本 1；通过真实 PostgreSQL 原解析器及绑定复核。未新建身份或外部主体 |
| 当前采集权限 | 原服务具备 Evidence 读写，仍缺 `execution:read`、`employee_release:read`、`task:read`、`workspace:read`；模型外发、策略管理、角色管理仍无权，不宣称采集运行准备完成 |
| 原资金 | 原管理员 GET 原登记为 404，服务身份同一 GET 为 403。原库只读核对 Pool／Account／Reservation／Settlement、模型调用及校准事实均为 0；仅是该库现状，不能证明唯一原资金来源、提供方费用或可用余额 |

原真实登录使用受控开发凭据，Cookie／Code／State／CSRF／Token 只在内存中，不进入原件、报告或工具输出。IdP Secure-cookie 的环回兼容仅转发确切 IdP 域和路径的原 Cookie；不跨来源转发。用户 `.env.m3`、两家推理 Key 均未读取、复制或更改。OTLP 导出保持关闭，健康页的 exporter 配置项不能作为采集器可用证明。

## 失败与自动审批拒绝

首个探针错误地预期缺 Worker 时一定是 503，在完成 live 检查后断言失败；原脚本与 failed 回执保留。随后独立读取真实 ready 返回并核对 `_aggregate_status`：只有 PostgreSQL／Temporal／S3 不可用才是 unavailable／503，缺 Worker 是 degraded／200。修正第二份探针后完整登录、读资产、退出及私有桶核验通过，没有修改产品健康语义或重启 API。本轮手册纠正原“缺 Worker 返回 503”的说明。

后续拟通过现有受保护 API 登记三项采集 IAM 对象及四项 M2 校准关联对象，自动审批在启动该登记脚本前拒绝。理由是：“用户批准了单 API 资产准备，但未明确授权这些具体 IAM 变更和持久化对象创建。”因此七项登记均未执行，没有新增赋权或 Release；未重试、换路径或以 SQL 绕过。其后更安全的只读替代已经通过：真实服务认证、现有采集引用解析、当前 IAM 及 19 张表计数。拟登记前缀对应的 Outbox 和 Audit 均为 0。

七项具体对象、四项动作、组织范围、稳定幂等键和验证／停止方式已形成[可审阅方案](GridCrew_M3_S3_受保护采集与校准关联资产登记方案.md)。新增权限会扩大原服务的组织内查询范围，新增关联对象会持久保存，所以依自动审批要求另请用户明确批准。API、原基础数据和先前获准工作继续保留。

## 本轮文件、验证与下一步

新增本记录、具体登记方案及[机器证据](evidence/m3_s3_api_login_and_asset_observation_20261022.json)，更新当前状态、实施计划、索引和应用／身份／Worker 健康说明。没有修改产品 Python、迁移、依赖或锁，执行源码指纹前后一致；未重复运行上一轮 203 项软件、147 项数据库或旧 6113 项完整软件，它们保留各自原来源。

当前真实验证覆盖单 API、OIDC、固定桶、现有采集引用与权限／资金读取；没有以 Mock 充数。严格资料／Word／原型／归档／链接、秘密扫描、S0 冻结和历史原件／锁摘要检查以本轮机器证据的实际回执为准。API 原前台会话保持运行，只能正常中断该自有会话并确认终止；未停止基础服务或删除数据。

下一步获准后执行七项明确资产登记并回读 Audit／Outbox；另继续核对唯一原预算来源和独立执行服务身份。M2 校准关联 Release 不签发 M3 员工发布、执行或评测资格。完整计量、真实主备／账单、720 case-run、业务浏览器、S6—S7 和 S8 均未完成；校准与模型运行仍需单独准备并获准，S8 另行授权。
