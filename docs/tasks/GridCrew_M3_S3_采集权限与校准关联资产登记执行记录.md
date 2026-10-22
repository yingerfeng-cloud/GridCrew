# M3 S3 采集权限与校准关联资产登记执行记录

日期：2026-10-22。输入 `b961a78051fce8eff79926d78445e3a2f555d5db`，分支 `codex/m3-limited-parallel-20261004`。用户明确答复“允许本次七项资产登记（推荐）”，本轮执行[原具体方案](GridCrew_M3_S3_受保护采集与校准关联资产登记方案.md)。上一轮自动审批拒绝已由该明确许可解决；其历史回执保持，不再重复请求这七项许可。

## 实际登记

使用原 `127.0.0.1:36556` 单 API、原管理员真实 OIDC 会话、CSRF／Web Origin 和服务端 IAM，七次原请求均返回 **201**。原服务身份、版本、IdP 客户端及初始化权限没有重建。七项 ID 全来自实际响应，版本均为 1：

| 对象 | 实际 ID | 用途／范围 |
| --- | --- | --- |
| PermissionPolicy | `b3a2216d-7162-4a26-9126-cf4f125236ba` | `m3-collector-read-v1`；四项读取，条件限定 service／当前 tenant |
| AccessRole | `76a27383-187e-4719-bf9c-8fb8fe70d216` | 仅绑定上述策略 v1 |
| RoleAssignment | `fe2e654b-bc55-4802-a829-1614f93581be` | 原服务 Principal；原组织 `3cda1f79-2a22-5f46-902c-74ce970cab06` |
| PositionTemplate | `49524181-f874-4bca-a44a-7f2d53060e91` | `m3-calibration-carrier-v1`，M2 校准关联载体 |
| Position | `c2f7ef3b-8787-4cec-a38c-ccd2d2cdf206` | 上述模板 v1、原组织 |
| DigitalEmployee | `af24b26a-7eb4-4afd-8400-c655f3c8c771` | 原管理员所有，绑定上述岗位 |
| EmployeeRelease | `4ab2bf3f-7650-47de-ad36-30c617a33cd4` | `acceptance_import`／`executable`，M2 固定 Workflow；关联原 member-baseline v1 |

新 Release 通过原受控 M2 验收导入接口登记并真实回读，仅为后续校准提供关联。它没有 M3 三轮评测、员工发布或空间激活资格，也没有创建 Task／Schedule 或启动执行。

## 真实验证与原件

- **逐请求原键和事实**：按原租户、管理员、Action、原 HTTP 幂等键计算服务端绑定键，从只读 PostgreSQL 回读七份 Outbox 和七份成功 Audit。逐一核对实际对象／版本、操作者／类型、事件类型、原结果及 API 响应一致；原请求未重发。
- **实际服务认证与范围**：原服务真实令牌可读取新 Release（200）；租户资金读取仍为 403；原未映射服务仍为 403。原负向客户端没有登记为新身份。
- **当前 IAM 独立核对**：原组织和空间内 `employee_release:read`、`execution:read`、`task:read`、`workspace:read` 均允许；这四项的租户范围请求均拒绝。模型外发、策略管理、角色管理、执行操作及员工发布均拒绝，原 Evidence 读写保留。
- **实际采集引用**：现有三用途清单通过真实 SQL 解析及绑定复核，仍引用原 ServiceIdentity `73007709-baa4-590f-9687-b37da9b591d2` v1、Principal `c7f3a4dd-3712-5705-8112-795990e385e2`；不同于人类请求者，不填占位执行身份。
- **原环境和零运行事实**：后续正式只读观察通过，原七项基础资源／初始权限和唯一迁移头保持。实际服务数仍为 1；策略／角色／分配为 6／6／5，关联模板／岗位／员工／Release 各 1。原库资金池／账户／占款／结算、模型调用／尝试、校准、Task 均为 0；仅证明本库现状，不据此认定唯一原预算来源或实际费用为零。

原受控运行目录 `.tools/m3-api-assets-20261022/` 保留全部请求／响应、原失败、独立只读核对及真实引用。`calibration-prerequisites.json` 只固定真实 requester／collector、关联 Release、原计划和当前来源；不是可运行 CalibrationPlan，没有伪造执行主体、Task、期限或模型 binding。用户推理 Key／`.env.m3` 没有读取、复制或更改，凭据、Cookie、Code、CSRF、Token 没有归档。

## 保留的失败与修正

七项登记、Release 回读、服务权限及退出都已完成，但原脚本最终断言失败：它使用明文请求键前缀查询 Outbox，得到 0；M1 `mutation_metadata` 实际保存 `sha256(tenant:principal:action:original_header_key)`。七份 Audit 当时已存在，不能将包装器失败解释成登记没有发生。

原 `result.json` 仍为 failed，脚本和回执保持原字节。随后只读脚本按七个确切绑定键核对全部事实，结果 passed；没有重发 POST、换键、删除对象、改产品幂等语义或覆盖旧失败。也没有把原脚本重新标成整体通过。审批时方案原字节另存，并核对 `b961a78` 的原 SHA。

## 修改、检查与下一步

本轮新增本记录和[机器证据](evidence/m3_s3_collector_and_calibration_assets_execution_20261022.json)，更新方案执行状态、项目状态、实施计划、索引与应用／采集／校准／原资金手册。没有修改产品 Python、迁移、依赖或锁，源码指纹保持 `95ad452e6235c9940c2cd1af98a0d686cc955bb4bb9a8dfa48be856833381cee`，原单 API 计划仍有效。

本轮验证为真实 API／OIDC／PostgreSQL 和原资源只读观察；没有新增或重跑全量软件／数据库测试。此前 203 项软件、147 项数据库及旧 6113 项全量分别保持原来源。严格文档／链接／Word／原型／归档、秘密扫描、S0 冻结、13 份历史原件和两份锁的摘要核对以机器证据实际回执为准。

接下来继续准备独立的真实执行服务身份、唯一原预算来源及具体校准运行包。现有三不同 Principal 约束、Gateway／Temporal、原 500／100／30／1 元、2 Task／8 请求／2 元有界校准约束保持；本次没有资金登记、调用或启用校准。完整计量、账户／账单、真实主备、720 case-run、业务浏览器及 S6—S7 未完成，S8 仍另行授权。单 API 和原基础服务保留，模型、校准、应用 Worker、前端保持关闭。
