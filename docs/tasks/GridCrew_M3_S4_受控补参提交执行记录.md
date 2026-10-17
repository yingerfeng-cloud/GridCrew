# GridCrew M3 S4 受控补参提交执行记录

日期：2026-10-17。输入提交 `f47188a7ee3e3aab1d99531a09bce4dd83f46522`；分支 `codex/m3-limited-parallel-20261004`。上一轮已提交实际缺参引用，属于进展；本轮目标为原补参命令/修订链路承接受检参数值，M3 目标保持活动。

## 修改与结果

- 增加有界参数值和服务器请求描述、真实请求/Task/Release 来源 DAO，以及当前 Registry/Artifact/字段类型校验；来源 I/O 前后和提交后重新验证权限及对象固定关系。
- 原 Task 输入 POST/GET 接受/读取两类值，保持 M2 复核正文和版本 1 摘要；新参数值采用版本 2 摘要及请求 Schema SHA。查询和提交成功响应禁止缓存，OpenAPI/TypeScript 来自实际 Python 生成。
- 原 `provide_input` 命令、Update 派发和接受 Activity 沿用，追加原 InputRevision/InputRevisionArtifact、回执、审计和 Outbox；不改 Task 原始输入或 Task 生命周期。默认 API/受控 Tool Worker 工厂已装配实际类。

实现及权限见[架构增量](../architecture/M3_受控补参提交增量_20261017.md)。机器记录将列出实际源文件、日志与 wheel 模块 SHA。本轮没有修改迁移、锁、冻结源、M2 标签/历史或独立工作树。

## 实际验证与失败

定向契约/字段/来源/命令/修订/HTTP、旧 M2 命令和 Worker 组合共 **203 项通过 / 14.16s**。增加真实 Release 元数据与员工身份核对后，**71 项受影响检查再次通过 / 1.56s**。最后将校验预算从 15 秒收紧到 10 秒，为原输入 Activity 的 15 秒时限保留事务余量，新增预算兼容检查及受影响共 **57 项通过 / 1.72s**。前端全工作区类型检查通过，构建通过并保留既有大 bundle 提示；没有启动开发服务器或预览。

| 验证 | 最终结果与边界 |
| --- | --- |
| 完整软件 | **3291 passed / 369 deselected / 0 skip，330.69s**；1 条既有 Starlette 弃用警告。排除真实 integration/e2e，不是完整 M3 验收。 |
| 原 Task/History | 软件范围包含既有 22 个原生 SDK Task 案例、旧 M2 与 2 份旧 M3 固定历史严格 Replay；本轮没有增加 Workflow 命令或宣称原生补参等待已通过。 |
| 静态/生成契约 | mypy **781** 源文件；Ruff / **992** 文件格式通过；实际 OpenAPI/TypeScript 再生成逐字节一致，全工作区 TypeScript 检查及静态构建通过。 |
| 离线打包 | 5 个 wheel 中 12 个修改生产模块逐字节匹配源码，新增模块实际进入包。 |
| 基线/依赖 | 20 份 S0 冻结源、离线锁、严格文档/DOCX/原型/归档检查通过；M2 accepted 标签仍指向原收口提交。 |

修改清单、SHA、日志及最终凭据扫描见[机器记录](evidence/m3_s4_input_values_20261017.json)。本地日志位于 `.tools/m3-task-input-values-20261017/`。

首次新检查 **69 passed / 2 failed**：一个断言漏算了准备夹具已有的 Registry 读取，另一个将 M2 既有“首次响应包含 revision_id、复用回执摘要仅含 round”的摘要差异误判为修订不幂等。现按本轮实际增量读取数及原 phase/result_code/input_revision、事实数量校验，未改旧回执正文。之后 HTTP **6 passed / 1 failed** 暴露输入路径未设置 no-store，已补齐 GET/POST 并以 **7 passed** 验证。测试类型标注、导入及长行错误均保留原日志并修复。

原 `pnpm contracts:generate` 因 PATH 没有 uv 失败；未安装或改锁，改用现有 `.venv` 生成 OpenAPI，再由固定 Node/pnpm 生成及格式化 TypeScript。原失败不删除或写成成功。

预算测试首次插入时错误包含了前一测试的 telemetry 断言，定向为 **203 passed / 1 failed**。已修复测试位置，并停止已收集旧测试代码的本轮专用 pytest；中断日志为 **2132 passed / 1 failed / exit 2**，不计为完整通过。原 15 秒版本的 **3290 passed / 301.41s** 保留在 `software-before-budget.log`；最终 10 秒版本另跑完整回归。

## 遗留与下一步

新 Schema 的 Task 原生开单/等待生产者、提交后的新模型输入/决策、累计预算和跨代际续办尚未接入。当前 Agent 缺参仍安全结束，不能称为完整人工补参闭环。下一步接入这些原 Task 行为，保留原 Task/Release/命令身份及旧 History 兼容；审批、接管、真实主备/用量账单、三轮评测、发布和完整浏览器继续待完成。

测试的 SQL、IAM、Blob 及供应商 HTTP 替身均已明示，不代替真实 PostgreSQL/对象存储/模型验收。没有读取凭据或发送真实模型/目录请求；Docker/PostgreSQL 复验、前端/预览后台仍暂缓，S8 另行授权。
