# M3 S5 评测数据集版本管理执行记录

日期：2026-10-14；代码与软件验证始于 2026-10-13，输入提交 `6a7a08e`。按用户“暂缓 Docker 复验，继续界面实现”推进。本批没有 Docker、真实模型请求、费用、客户系统访问或正式评测结果。S0 原 20 项冻结源和外部依赖保持。

## 变更

新增独立 `evaluation_datasets`、`dataset_versions`、`dataset_fixtures`，同一数据集只追加新版本，历史正文/引用不可改写。版本元数据保存目标范围、冻结案例原件摘要及 20 项实际来源关联/ArtifactVersion/Evidence 引用，案例数量固定 60，资格固定为 `registered_sources_runtime_validation_pending`。数据集不保存或调度执行状态。

受控案例原件以原字节打包到 application 资源，保留原 `software_preparation_not_frozen_not_run` 标签，并由服务端核对 **118802 bytes / SHA-256 `3e9535e9ba90c441078b6b7a6d62dc49b28e09640938f3e624887b0cd832e54e`**。不是把原软件样本改名成运行结果。创建/追加只能提供固定 20 个 fixture 版本的真实来源关联编号，不能修改案例、答案、阈值、数量或提交 passed。案例正文不复制进 PostgreSQL；快照只存有界引用，后续 Runtime/Suite 必须按同摘要解析受控原件。

来源解析器按当前调用者逐项检查 Artifact、Evidence、连接器与历史环境读取权限，不冒用来源创建者身份。创建新版本还通过实际 `ArtifactService.download` 读取完整保存字节，与冻结原件逐字节/SHA/长度/MIME 核对；关联撤销、资料停用、跨空间或内容差异拒绝。查询版本仍重查每项来源权限和精确引用，禁止历史引用成为永久授权。

新增 `evaluation:read` / `evaluation:manage` 并纳入 M3 显式授权组，member/tenant_admin 不自动获得。创建目标空间、列表、详情、历史版本和追加分别授权；客户端生成的 completed/passed 不能成为资格依据。

API 为 GET `/evaluation-dataset-presets?workspace_id=...`，GET/POST `/evaluation-datasets`，GET `/{id}`、GET `/{id}/versions/{version}`、POST `/{id}/versions`，均在 `/api/v1` 下。写入沿用身份绑定的幂等键、事务 Audit/Outbox；追加检查原 current_version，重试复用原对象/版本。

界面支持目标空间、冻结 20 项来源选择、已有数据集与历史固定版本查看、新版本登记。来源选项来自当前身份真实登记/关联回执；不填假 UUID 或默认全部通过。登记成功仅表示版本已登记，实际运行验证保持待完成。界面选择最近 50 项登记回执，其他授权来源可经同一 API 的精确编号提交。

迁移 `0029_m3_evaluation_datasets` 包含实际范围/成员/来源/成果/Evidence 外键、快照/引用不可修改、完整 20 引用的事务提交约束，以及数据集身份/版本推进约束。有历史时拒绝降级。**仅离线 SQL 生成，未应用到实际数据库。**修改文件与核验数据见[机器记录](evidence/m3_s5_dataset_20261014.json)。

## 验证与问题修复

本批包括管理权限拒绝时零来源读取/零写入、完整 20 来源与 60 案例、当前来源撤权、未知 fixture 拒绝、不同创建者在当前授权下读取、字节篡改/撤销/跨空间拒绝、幂等复用、追加 CAS/旧快照保持、HTTP/会话/CSRF、固定版本与待运行界面检查。服务、SQL session 和 HTTP 夹具均明确为软件替身，不证明真实 PostgreSQL/S3/OIDC 链路或模型评测。

后端最终软件计数、前端、类型、格式、契约、冻结/严格基线、安全扫描与构建数值见机器记录。离线 application 的 sdist → wheel 实际构建通过，检查 wheel 内原件字节及 SHA 完全一致。OpenAPI 变化较多，但逐项比较确认**既有 schema 和路径语义均未改变**，契约可重现检查通过。既有 500 kB 包体、jsdom 伪元素和 Starlette 废弃提示保留。

初期补丁格式、长行/导入排序及前端索引可空类型问题已修复。首次挂载定位使用了错误的组件变量，修改为工作区实际授权对象后通过；没有扩大其他组件改动。新增 SQL 专项确认历史快照不被追加覆盖。日志保存在 `.tools/m3-s5-dataset-20261013/`，不入 Git。

## 遗留与下一步

新增 PostgreSQL 原生用例准备核验缺失实际来源行时不能提交完整版本，**未运行**。数据库迁移、真实 20 来源数据集登记、S3、服务身份读取、浏览器创建/追加及撤权闭环均待验证。

本批未创建实际 Dataset 数据库对象、Suite、EvaluationRun、评分结果或发布/激活事实；API 可登记版本不代表运行 Dataset/Suite 已正式冻结。继续套件中的模型/环境/预算/评分版本绑定和 Temporal 实际评测编排；三轮、四候选至少 720 case-run、24 项最终门禁与 S8 另行授权保持。
