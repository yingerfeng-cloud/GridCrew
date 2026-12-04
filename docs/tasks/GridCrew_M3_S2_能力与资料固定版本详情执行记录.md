# M3 S2 能力与资料固定版本详情执行记录

日期：2026-10-13；输入提交：`2bda2beb4fefd08291022b8d62b3cd2fcc99c776`。继续用户要求的界面实现，Docker 复验仍暂缓。源码和实际日志指纹见[证据](evidence/m3_s2_dependency_preview_20261013.json)。本批不签 S2、S3 或 M3 整体通过。

## 实现与权限

八步装配的“执行能力”“资料与工具”增加固定版本详情：流程、技能、工具、连接器的用途、职责、禁区、要求权限、风险、自治和时限；输入输出契约及实现凭证折叠展示。知识快照逐条区分 Artifact 版本与 Evidence，显示来源标识、用途、时间和 SHA。连接环境显示所选版本的受控目标摘要、连接器版本及凭据引用配置状态；不返回保护端点或凭据引用正文，连接可用性明确为未实际验证。没有新增运行或外发入口。

所有详情核对精确 ID、版本、kind、schema、SHA 和租户/组织/空间范围；四类能力还核对绑定及输入输出/实现摘要。员工装配范围外的引用在请求前拒绝。读取失败、声明的读权限撤回或操作者变化后隐藏旧缓存正文；详情与选择列表查询键包含主体和租户。能力选择缺少对应读权限就不请求该列表；已保存引用以版本标识保留，不用旧缓存名称补充。

| 路径 | 沿用权限 | 服务端检查 |
| --- | --- | --- |
| GET `/api/v1/{skills,workflow-definitions,tools,connectors}/{id}/versions/{version}` | `skill:read` / `workflow_definition:read` / `tool:read` / `connector:read` | 已有版本读取和递归依赖当前授权 |
| GET `/api/v1/knowledge-snapshots/{id}` | `knowledge_snapshot:read`，各来源另需当前 Artifact/Evidence read | 已有逐源授权；知识快照不可变，客户端仍核对锁定版本 |
| **新增** GET `/api/v1/connector-environment-bindings/{id}/versions/{version}` | `connector:read` | 当前对象及连接器逐一授权、精确历史版本、公共脱敏视图 |

环境旧版接口复用 `get_version`，没有当前版回退；对象当前版本和所选历史引用分别返回，目标来自历史快照。接口先授权当前对象再读历史正文；缺版本返回 404，存储返回错误身份/版本则拒绝。响应不含私有 snapshot、端点或凭据引用正文。此路径沿 S0 冻结权限矩阵 M3-API-073 的相同权限和范围增量增加，不改冻结源、不增加默认授权或架构内核。

修改：`apps/web/src/AssemblyDependencies.tsx`、`EmployeeAssembly.tsx`、`assemblyApi.ts`、`styles.css`；两个前端软件测试文件；环境服务与 API 路由、新增 API 软件测试；生成 OpenAPI/TS 契约；原环境集成测试扩充历史读取/授权检查。完整路径与 SHA 见证据。

## 实际验证与失败

- 前端全量 **93 passed / 9 files**，6.03 秒、退出 0；比上一批新增 **27** 项，使用 jsdom/HTTP doubles。
- 历史环境接口专项 **10 passed**，0.54 秒，使用真实授权/服务组合与结构化存储、连接器和主体 doubles，不是 PostgreSQL 或 OIDC 证明。
- 当前工作区后端软件全量 **1189 passed / 251 deselected**，20.38 秒、退出 0；排除 integration/e2e，不把这 251 项或原生门禁记为通过。包含本批环境接口和同时收口的模型预校验代码，后者见[记录](GridCrew_M3_S3_模型输入预校验组合执行记录.md)。仅运行锁定本地 Temporal 软件测试服务，未运行 Docker。
- TypeScript、ESLint、mypy、Ruff/格式、契约可重现、S0 原 20 源、严格基线、秘密扫描及 diff 检查通过。最终数量见证据。Vite 主包 **1223.63 kB / gzip 381.69 kB**；500 kB 警告及 jsdom 伪元素、TestClient 弃用提示保留。

初期 Python 定向类型检查因没有发现工作区源模块而失败，改用既有全工作区入口，未忽略类型规则；全量随后发现新 Fixture 的三个 scope 类型错误并修正。前端测试 Fixture 的可选绑定类型、参数表及空参数 mock 元组不匹配已修正；一项纯断言测试的多余 async 触发 lint 后移除。最初格式检查的长行经格式化修复。失败日志保留，最终结果不替代历史失败。

## 遗留与下一步

原环境集成测试已扩充：两次环境修订后的旧/当前/缺失版本、越组织/owner/租户拒绝无变更、第五条接口匿名拒绝；**均未运行**。真实浏览器、原生数据库、三岗位发布闭环继续待验证。历史默认 bridge 差异及审批拒绝保留；本批没有 Docker 操作、模型/外部工具调用、费用、评测、发布或激活事实。

装配界面主体功能已能查看实际对象及固定规则；继续实现受治理沙箱运行与 S3—S5 的预算、回执、执行、评测和发布。数据库及真实浏览器验证恢复后补齐累计门禁；24 项最终验收不降低，S8 另行授权。
