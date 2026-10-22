# M3 S3 受保护采集与校准关联资产登记方案

状态：2026-10-22 用户已明确答复“允许本次七项资产登记（推荐）”，七项登记均返回 201，七份 Audit／七份主体绑定 Outbox 独立只读核对通过，见[实际执行记录](GridCrew_M3_S3_采集权限与校准关联资产登记执行记录.md)。先前自动审批拒绝和审批时完整方案保留在提交 `b961a78` 及原证据；以下固定登记内容未扩大。本文件仍不能代替产品运行时 IAM 或模型／校准运行许可。

## 环境和确切对象

仅使用原 `127.0.0.1:36556` API、原真实管理员会话、CSRF、精确 Web Origin 和现有服务端权限。应用计划 SHA `2d426fe0e00f2008834688e59d006903352a5e26f4d2b918b40de84efed9e2fe`，输入提交 `d7d655a`，源码指纹 `95ad452e6235c9940c2cd1af98a0d686cc955bb4bb9a8dfa48be856833381cee`。

| 原对象 | 真实引用 |
| --- | --- |
| 租户 | `ad104a6e-62b5-5382-b8d9-68acd5bf958c` |
| 组织 | `3cda1f79-2a22-5f46-902c-74ce970cab06` |
| 空间 | `d7699eac-b217-5fec-aa0a-df4ea6dd789e` |
| 人类操作者／后续关联员工所有者 | `6c9c884b-a46a-5f69-b290-c8a293b48b86` |
| 原服务身份／版本 | `73007709-baa4-590f-9687-b37da9b591d2`／1 |
| 原服务 Principal | `c7f3a4dd-3712-5705-8112-795990e385e2` |
| 原 `member-baseline` 策略／版本 | `7cd9a884-850c-59dd-a8f4-3c1cf16841a9`／1，执行前重新读取 |

原服务已经通过真实 IdP 令牌及 API 映射验证，三个采集用途可按现有契约明确共用它。新的身份／外部主体／IdP 客户端／凭据均不在本次登记范围。后续校准还要求请求者、执行服务、采集服务三个不同 Principal，本次只有原请求者和采集引用，不伪造缺失执行身份。

## 七项受保护登记

所有请求的 `reason` 为“M3 单 API 登录与受保护资产准备；模型、校准、Worker、前端保持关闭”。幂等键统一前缀 `m3-api-assets-20261022:`，表中的后缀后接 `:v1`。依赖 ID 只能取前一步真实响应，不能填占位 UUID。

| 顺序／幂等后缀 | POST 路径 | 固定内容 |
| --- | --- | --- |
| 1 `collector-policy` | `/api/v1/permission-policies` | business_key `m3-collector-read-v1`；allow；四项动作 `employee_release:read`、`execution:read`、`task:read`、`workspace:read`；条件 tenant=actor、actor_type=[service]；schema_version=1 |
| 2 `collector-role` | `/api/v1/access-roles` | business_key `m3-collector-read-v1`，名称“M3 当前组织采集读取”；仅绑定步骤 1 的确切策略／版本 |
| 3 `collector-assignment` | `/api/v1/role-assignments` | 将步骤 2 角色分给上述原服务 Principal；scope_type=organization，organization_id 为原组织，workspace_id=null |
| 4 `calibration-template` | `/api/v1/position-templates` | business_key `m3-calibration-carrier-v1`；名称“M3 校准关联载体（M2 验收）”；职责为“仅为后续受控校准 Task 提供真实既有员工版本关联；不签发 M3 评测或发布资格”；schema_version=1 |
| 5 `calibration-position` | `/api/v1/positions` | 原组织、步骤 4 模板及确切版本；business_key `m3-calibration-carrier-v1` |
| 6 `calibration-employee` | `/api/v1/digital-employees` | business_key `m3-calibration-carrier-v1`；同上显示名称；原人类操作者为所有者，使用步骤 5 的真实岗位 |
| 7 `calibration-release` | `/api/v1/employee-releases/acceptance-imports` | 步骤 6 的真实员工，release_version=1，仅引用重新核对的原 member-baseline 版本；使用原 M2 受控验收导入契约 |

四项新增查询权限只分配在原组织范围；服务已有 Evidence／Artifact 基线保持。没有模型外发、资金登记、IAM 管理、发布、审批或执行操作授权。服务端继续检查授权子集及禁止自授／非委托动作，失败即停。

步骤 7 的 `source_kind=acceptance_import`，采用已批准 M2 的固定 Workflow／输入输出契约，作为后续独立校准的真实关联。它不是经三轮评测发布的 M3 版本，不激活到空间，不创建 Task／Schedule，不排队执行。不改变 M3 的完整发布门禁。

## 验证、停止和资金边界

原拟执行脚本位于受控私有目录 `.tools/m3-api-assets-20261022/prepare_and_verify.py`，SHA 及七项确切意图由[审批时证据](evidence/m3_s3_api_login_and_asset_observation_20261022.json)固定。现已按明确许可执行七次登记；原脚本最终明文幂等键查询断言失败仍保留，其后独立只读脚本核对真实绑定键通过，未重发。实际结果和原方案 SHA 见[执行证据](evidence/m3_s3_collector_and_calibration_assets_execution_20261022.json)。不是新的产品启动器或工作流内核；所有变更仅通过上述现有 API，不直接 INSERT 或修改迁移。

每项保存真实请求的无凭据主体、稳定幂等键、状态及响应，并读取新 Release 原件。随后验证实际服务可读该 Release，仍不能读取租户资金；原未映射服务仍为 403；现有解析器从真实 SQL 回读三种采集引用和确切版本。按七项原键核对成功 Audit／Outbox 的操作者、对象及数量，确认没有模型／校准／Task／预算事实。

任一失败保存原回执并停止，不盲重试、换键重建或重跑首次初始化。部分成功时先按原 ID／原键回读；后续处理保留原事实，不以删除原库、重建卷或清账回滚。若要撤销新增查询资格，使用该实际 RoleAssignment 的当前版本按原 API 停用；原 Audit／Outbox 和关联资产保留。

当前原资金 GET 为 404，原库对应账目为空；本次不调用资金 POST，不登记新的 500 元。唯一原资金数据库、既有占款及费用来源仍需核对。500／100／30／1 元原批准上限与后续校准 2 Task／8 请求／2 元约束保持，本批准也不启动校准或模型。

模型、校准、应用 Worker、前端、新 Docker 资源、迁移／初始化、资金登记和 S8 均不包含在本方案。API 按已批准的原单进程范围继续运行。
