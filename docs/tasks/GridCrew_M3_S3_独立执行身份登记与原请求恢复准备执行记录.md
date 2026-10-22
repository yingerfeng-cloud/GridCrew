# M3 S3 独立执行身份登记与原请求恢复准备执行记录

最新结果：[五项真实登记与权限核验](GridCrew_M3_S3_独立执行身份真实登记与权限核验执行记录.md)已按用户“允许本次五项登记”完成。首次客户端默认项检查失败保留，修正后沿原客户端／计划／键恢复，四份 Audit／Outbox 和实际权限通过。下方“待许可／未执行”及 SHA 均为准备时点；不再询问同一五项许可，资金与运行仍关闭。

2026-10-22 接续：后续[原资金接续准备](GridCrew_M3_S3_原资金来源与登记接续准备执行记录.md)新增脚本改变源码指纹；原计划／失败原件保持，五项代码及业务范围未变，原请求和 API 键前缀已在新私有计划中离线接续。确认仍待回复，没有执行五项或资金登记，也不重复询问。下文源码／计划为 `0ba325b` 准备时点；实际执行应使用接续记录中的当前计划。

日期：2026-10-22。输入 `aa2d2f0476b38db8dfe21dbadae98de22deb6612`，分支 `codex/m3-limited-parallel-20261004`。接续[独立执行身份只读准备](GridCrew_M3_S3_独立执行身份与原资金只读准备执行记录.md)，本轮实现五项固定对象的默认关闭登记／原请求恢复，并核对原持久资金事实。**五项真实登记尚未执行，须本次具体许可；此前获准七项采集／关联资产已经完成，不重复登记。** 模型、校准、应用 Worker、前端及资金登记保持关闭。

## 修改文件

| 文件 | 用途 |
| --- | --- |
| `scripts/m3_executor_provisioning.py` | 离线准备／默认审阅及显式 apply／recover；真实 IdP／API 身份、四项 IAM 原键登记、逐对象回读与实际服务权限验证；资金仅 GET |
| `scripts/m3_executor_provisioning_support.py` | 当前源码／原意图绑定、固定五项计划、0700／0600 文件、内核锁、追加式发送标记／结果和凭据受控保存／一致性核对 |
| `scripts/m3_executor_sessions.py` | 从原观察器提取本机认证会话；真实 OIDC／PKCE、响应上限、四个 API 创建路径、唯一 IdP 创建路径、注销及原失败原因保留 |
| `scripts/m3_executor_observation.py` | 复用会话，保持默认离线／显式只读和原资金未就绪语义 |
| `tests/test_m3_executor_provisioning.py` | 44 项新软件检查：实际返回 ID 传递、响应丢失与同键恢复、不明客户端／范围／凭据变化拒绝、锁／链接／源变化及秘密不进回执 |
| [登记手册](../runbooks/M3_EXECUTOR_PROVISIONING.md)、只读手册、状态／实施计划／索引、[机器证据](evidence/m3_s3_executor_provisioning_preparation_20261022.json) | 保存具体范围、原件及软件／真实只读／未执行写入的分别结论 |

无新依赖、迁移或模型配置；不改 API、共享业务／持久化、Gateway 或 Temporal。配置操作回执只用于本机登记恢复，不承接正式 Task 生命周期。

## 软件结果与原失败

源码指纹 `bf0405d1a3c74cb9c471e14b5331668e6291b3abcb4f7ea205c3d8333940dc12`。**114 项软件全部通过，0 failed／skip／unexpected**：新增 44 项、原只读准备 32 项、原应用准备 38 项。JSON／JUnit 与逐文件计数独立核对，测试前后源码相同；mypy **1315** 源及七文件 Ruff／格式通过。软件 HTTP／Docker／SQL 端口不作为真实登记或验收证据。

首轮 109 项为 108 通过、1 项准备错误：测试期间修改类型实现，原计划正确拒绝源码变化。保留首轮报告，固定源码后完整重跑 114 项。mypy 初次三处、接续剩余一处 Any／模型类型问题已用明确类型修正；初稿导入／行宽等 lint 已修正，没有新增忽略。真实只读驱动首次缺 `PYTHONPATH`，在导入阶段退出、未联系服务；补齐项目路径后成功，原失败保留。

不重跑原 147 项数据库或旧 6113 项全量软件，其原件与来源保持。S0 冻结、严格资料／Word／原型／归档／链接、秘密扫描与 13 份历史原件／两锁的核对，以机器证据内实际回执为准。本轮结果不签 S3／S7／M3 整体通过。

## 本次具体范围（待许可）

请求 `8affedfe-c4c9-4c81-b505-3d3ef629ac87`。私有计划 `.tools/m3-executor-provisioning-20261022/resources/plan.json`，SHA `42f9e60887ee96423ad5ddae59378721fbf98a9363713f541e6b0768079e7b8b`。当前应用预检、只读意图及登记计划均已离线生成／审阅；精确引用和 SHA 见机器证据。五项对象：

1. 本机 IdP client `gridcrew-m3-calibration-executor`：私有 client-credentials，关闭浏览器／密码直授和完整角色范围，固定 `gridcrew-api` audience，附原请求／计划归属。
2. 原租户 ServiceIdentity，业务键 `m3-calibration-executor-v1`：只用真实 IdP service-account `sub`，实际新 Principal 区别人类与采集服务。secret 只写本次登记目录 0600 文件，平台只保存引用。
3. 同 tenant／service 的 PermissionPolicy v1：只含 `employee_release:read`、`execution:operate`、`model_policy:read`、`task:read`。
4. 只绑定该策略 v1 的 AccessRole v1。
5. 只授予新 Principal、原组织范围的 RoleAssignment v1。既有组织授权包含原空间；实际动作／组织／空间／策略版本不符即停。

尚未创建的身份字段不填假 ID。执行只完成上述配置和回读，不创建 Task／CalibrationPlan，不启动模型、Worker、前端或资金登记。命令及核验细节见[手册](../runbooks/M3_EXECUTOR_PROVISIONING.md)。

发送前保存原标记；IdP 响应丢失后只读查询确切归属，查无结果继续未知、不再次 POST。四项 IAM 沿用原键／正文及原响应 ID，已知结果只读回查。普通 apply 拒绝自动续发，恢复必须显式指定；不接管客户端、不轮换 secret、不覆盖原回执或删除配置。

本次确认原因：先前自动审批将 IAM／关联资产视为具体变更，随后用户批准并完成的是原七项；其中没有新 IdP 客户端与独立执行身份。本轮提出另外五项明确配置，不重问旧七项许可；没有尝试执行本轮写入，也没有新的自动审批拒绝。

## 真实只读事实

正式只读入口退出 0，结果 `observed_prerequisites_incomplete`。原四项长期服务健康、三项一次性任务退出 0；原网络／卷／容器、迁移头和初始化事实保持。实际 API 契约匹配，原人类 OIDC／PKCE、采集服务 v1 及关联 M2 Release 的 ID／版本／checksum／来源／状态核对通过。注销后 me 为 401，IdP 管理会话已退出；拟建客户端仍不存在，未读取或生成执行 secret。

原资金 GET 为 404。额外对**原持久数据库**使用 `READ ONLY`／`REPEATABLE READ`：迁移头 `0052_m3_model_calibration`；全库预算池、账户、预留、任务绑定和资金登记 Outbox 均为 **0**。当前原库尚未登记预算或产生账目；没有新建／重置额度，也不据此宣称其他历史测试库为全局原资金来源。

原 API 前台会话 `28356` 沿 `95ad452e…` 来源保持，本轮未重启。当前应用计划只用于客户端来源预检，不冒充已经运行的 API；资金缺失／空账目不授予模型资格。

## 遗留与下一步

本次五项获准后，按同一计划实际登记和核对；继续唯一原预算来源／登记方案与有界校准运行包。资金登记仍关闭，执行身份就绪也不启动模型；500／100／30／1 元及校准 2 Task／8 请求／2 元保持。真实模型／计量／账单、主备、720 case-run、业务浏览器和完整 S6—S7 待完成，S8 另行授权。已有七项资产、M2 接续和所有失败原件保留。
