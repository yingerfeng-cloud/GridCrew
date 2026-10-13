# M3 S4 资料读取与登记界面执行记录

日期：2026-10-13；输入提交 `1bcac16e5dd7591b9ba1a839b4c609e7393a7e81`。继续用户授权的界面和运行来源建设，保持 Docker 暂缓。源码和日志见[证据](evidence/m3_s4_source_registration_20261013.json)。本批不签 S3/S4/S5 或 M3 整体通过。

## 读取与登记

新增 POST `/api/v1/connector-document-reads`，请求采用现有精确 connector/environment 引用、资料版本及期望 SHA。API 通过 `ReadOnlyDocumentGateway` 和既有 `RegistryDiagnosticAuthority`：当前对象、版本、实现、环境、受控目标及 `connector:test` 逐次检查；不接受 URL/凭据字段，未配置或不合格目标明确拒绝。凭据解析器仅读取已准入的 `env:GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN`，不使用模型 Key。错误只输出有限原因码，未知 Gateway 错误不回显私有正文。

请求沿现有 `_platform_subject` 认证、Origin/CSRF 规则；没有新默认授予。读取是管理员诊断入口，不赋予候选正式 Task、SkillRun/ToolCall 或评测资格。请求/追踪和独立来源服务 journal 保留读取事实；企业 ToolCall journal 与原始 HTTP 回执的 Evidence 关联继续待实现。

新增“验收资料登记”界面：选择有读取权限的空间和受控环境，输入资料标识/版本/SHA，核对完整响应字节及 UTF-8后预览前 2000 字符，再复用现有成果创建与版本上传接口保存完整字节。没有密钥输入框或客户端直连来源服务。范围错误、版本/响应/字节/SHA不符均不进入上传。引用状态、空间或读权限失效时隐藏相应预览/选项。

创建与上传各使用稳定键。当前页面内，创建成功但上传响应丢失时保留已有 Artifact 和上传键，重试不创建替代对象；pending_storage 显示待确认，不报登记成功。完成提示要求 committed、available 及上传 Evidence verified，并核对 Artifact/Evidence 的租户、组织、空间、实际摘要/字节/MIME。界面分别显示原始服务回执、Artifact+版本、上传 Evidence 和操作ID。

**上传 Evidence 证明字节/存储；不能据此前端提示认定来源血缘、岗位评测或发布通过。** 原始 HTTP 回执当前由独立服务持久保存，在 GridCrew 界面展示响应；本批未把它写成受治理 ToolCall/Evidence。刷新/离开页面不持久保存客户端操作键，部分登记可在成果列表核对；跨重登的登记续办仍待补齐，原草稿服务的保存/续编语义不变。

修改：API 路由/Runtime 组合、两个既有 API 软件 Fixture 和新增路由测试；`SourceRegistration.tsx`、`sourceRegistrationApi.ts`、工作区挂载、现有 API 幂等键可选参数、样式与前端测试；生成 OpenAPI/TS、一个待运行原生用例、手册/索引/证据。没有新依赖、改锁、迁移、源文件/价格/模型开关或默认 IAM 变更。

## 实际验证与失败

- 前端全量 **104 passed / 10 files**，5.81 秒、退出 0；本批新增 **11** 项，采用 jsdom/HTTP doubles，覆盖读取/登记权限、摘要拒绝、回执范围、待确认/响应丢失恢复和撤权隐藏。
- API/会话专项 **46 passed**，11.16 秒；新增 6 路由/凭据用例及 1 Cookie/Origin/CSRF/匿名用例。软件主体/网关 doubles 不作实际 OIDC、PG或源服务联合证明。
- 后端全量软件 **1225 passed / 255 deselected**，24.17 秒；integration/e2e 排除，TestClient 弃用提示保留。
- TypeScript、ESLint、mypy **451 源文件**、Ruff/格式、契约可重现、S0 原 20 源、严格基线、秘密扫描、diff 及 Vite 构建通过。主包 **1233.23 kB / gzip 384.28 kB**，500 kB 警告保留；jsdom 伪元素提示保留。

早期 mypy 发现既有 CSRF Runtime Fixture 缺新增 Gateway 字段，按实际协议补齐；前端 Fixture 多填了 Workspace 不存在的 owner 字段，删除后通过。新增待运行原生测试漏导入 facts，静态检查发现后补齐。纯断言多余 async、中文全角括号和初始长行均已修正，日志保留。测试没有用忽略规则降低门槛。

## 遗留与下一步

新增原生用例准备验证 SQL 诊断权限 → API → HTTP及缺少 test 动作时零来源请求/无业务写入；**未运行**。实际资料登记到 PG/S3、浏览器和真实 Source→Artifact/Evidence 血缘仍缺实证。本批没有再次运行上一批独立 HTTP 专项，没有 Docker 操作、模型调用/费用、评测、发布或激活事实。

继续来源证据关联和跨重登续办、真实 Dataset/Suite/轮次与预算写入、正式受治理运行；数据库验证恢复后执行累计原生及浏览器闭环。24 项验收、完整三轮和 S8 另行授权保持。
