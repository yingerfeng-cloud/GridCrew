# M3 S4 来源证据关联执行记录

日期：2026-10-13。输入提交：`c1aa609`。继续执行 M3，并遵守用户“暂缓 Docker 复验，继续界面实现”。本批没有 Docker、真实模型请求、费用或客户系统访问；S0 原 20 项冻结源和依赖锁保持。

## 实现与权限

新增 `RegisterSourceRequest` 只接受实际来源读取记录 ID 与 Artifact 固定版本/摘要。客户端不能提交“verified”或替代来源回执。成功读取必须取得服务端 `X-GridCrew-Source-Read-ID`；缺少该编号时，界面不把读取结果用于登记。

`SourceRegistrationService` 重新读取当前身份有权访问的来源回执与成果，校验租户、操作者、组织/空间范围及摘要；分别检查 `evidence:create`、`evidence:read`、`artifact_evidence:link`。复用实际 `ArtifactService.download` 的现行 `artifact:download` 权限及存储完整性校验，再比较完整字节、SHA、长度与 MIME。读取成果还需要 `artifact:read`，来源仍需现行连接器/环境读取权限。默认角色没有新增授权。

SQL 适配器再次核对不可变来源记录和实际 ArtifactVersion 状态/元数据，在同一事务创建独立来源 Evidence、ArtifactEvidenceLink、来源关联事实，以及各自 Audit/Outbox。证据的 `verified` 仅表示服务端保存字节与已观察来源一致，`purpose=registry_diagnostic`；不是评测或正式任务通过。大文件/base64 不进入关联或审计。请求身份导出的稳定键和来源/成果自然唯一约束使重复请求复用原对象。旧关联已撤销时返回当前撤销状态，不恢复或重新创建。

新增迁移 `0027_m3_source_registration`：为来源读记录补复合唯一身份；关联表具有租户成员、来源、成果版本、Evidence、Link 的实际外键；触发器校验精确来源/范围/字节元数据/回执和关联端点，并禁止改写/删除；有历史时拒绝降级。**本批只生成离线 SQL，0026/0027 尚未实际应用或原生验证。**

新增 POST `/api/v1/connector-source-registrations` 和 GET `/{registration_id}`；复用现有身份、Origin/CSRF 和错误协议。查询限定相同租户/身份，并重查来源、成果和 Evidence 的读取权限。界面增加“核对并关联来源证据”，单独显示上传证据、来源证据及关联状态；权限不足不请求关联，保存字节成功不会提前显示来源关联成功。

完整修改文件与验证信息见[机器记录](evidence/m3_s4_source_association_20261013.json)。

## 实际验证

- 后端软件：**1264 passed / 256 deselected，21.71 秒**，排除 integration/e2e。
- 前端：**109 passed / 10 files，6.49 秒**，jsdom 与明确接口夹具。新增三项：来源/上传证据分离及精确请求、独立 Evidence 权限、缺失服务端读记录拒绝。
- 新增应用层 12 项、SQL 组合 10 项、API 3 项，以及会话/Origin/CSRF 增加一个路径案例。覆盖权限拒绝、跨空间/身份、保存字节差异、当前来源撤权、客户端伪造验证字段、元数据/存储状态变化、部分写入失败回滚和撤销关联重试。SQL Session/服务端口为明确软件替身，不能证明 PostgreSQL 约束、并发事务或真实 S3 运行。
- mypy **465 源文件**、Ruff/格式、TypeScript、ESLint、契约可重现、S0 原 **20 源**、严格项目基线、秘密扫描和 diff 检查通过。迁移链离线生成到 0027。
- Vite 构建通过，主包 **1237.75 kB / gzip 385.37 kB**；既有 500 kB 包体提示、jsdom 伪元素提示及 Starlette 废弃提示保留。

初轮测试发现两个目录新增同名测试模块，导致无法收集；SQL 测试已改名后全量通过。静态检查发现前端函数导入位置、测试动态字段类型及格式问题，均已修正。运行装配时按实际对象初始化顺序，将来源关联服务放在 ArtifactService 创建之后。没有修改检查规则来隐藏这些问题。

日志在 `.tools/m3-s4-source-association-20261013/`，不入 Git。

## 遗留与下一步

新增原生案例已准备，拟核验真实 SQL 权限/来源记录 → 文件实际字节 → Evidence/Link/关联事务、幂等、不可改写以及其他身份读取拒绝；**未运行**。其存储为实际文件夹具，不能替代真实 S3 上传或 OIDC 验收。数据库迁移与真实浏览器闭环仍待恢复验证。

本批未创建正式 ToolCall/SkillRun/AgentRun、Dataset/Suite/EvaluationRun，未生成模型费用、三轮评分、发布/激活事实。跨刷新/重登的部分资料登记续办尚缺；下一步补该续办界面与服务端查询，再推进真实评测对象及正式受治理运行。完整 S4、24 项验收和 S8 另行授权保持。
