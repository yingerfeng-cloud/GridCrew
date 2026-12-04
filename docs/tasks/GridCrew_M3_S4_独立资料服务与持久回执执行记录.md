# M3 S4 独立资料服务与持久回执执行记录

日期：2026-10-13；输入提交 `d26dde6033a57b7cc1d8938ac1d862385bf034ce`。真实评测轮次依赖版本化来源，因此先补齐独立资料服务；不以隔离空间或预算账户冒充 EvaluationRun。源码和日志指纹见[证据](evidence/m3_s4_source_service_20261013.json)，操作见[运行手册](../runbooks/M3_SYNTHETIC_DOCUMENT_SERVICE.md)。不签 S3/S4/S5 或 M3 整体通过。

## 修改

新增 `gridcrew_testing.m3_documents`：独立可启动的环回 HTTP 来源服务，实际持久保存 20 个获批合成原件及版本、SHA/字节、注册时间。逐请求从存储读字节，不内联返回预写成功响应。SQLite 仅存该验收服务的 documents/receipts/journal，附属库不保存企业 Task、审批或评测状态，不改变 PG/Temporal 架构。

来源需要受控测试凭据，输出和日志不包含凭据值。相同请求键/版本保留原回执，不同版本同键拒绝；缺版本不回退。每次接受或拒绝追加服务日志；未认证等拒绝日志只记有限状态和时间。私有目录/文件及应用标识核对、不可更新/删除的资料/回执/日志、字节再校验和同版本异内容拒绝已实现。服务默认无上传/发布接口，写入协议仍待实现。

新增 13 项实际存储软件用例和 2 项独立进程 HTTP 用例。HTTP 正向经已有只读 Tool Gateway 校验，但企业身份/授权/Registry 引用仍是软件 doubles；未登记真实 Artifact/Evidence，未生成真实 Dataset/Suite/轮次，也没有 Agent 或正式 Task 执行。

修改文件：`packages/py/testing/src/gridcrew_testing/m3_documents.py`、`packages/py/testing/tests/test_m3_document_store.py`、`tests/integration/test_m3_persistent_document_service.py`，运行手册及索引、本记录与证据。仅标准库实现，没有新增依赖、改锁、迁移、生产 API、IAM 默认授权或 S0 冻结源。

## 验证与失败

- 资料存储专项 **13 passed**，0.06 秒：实际 SQLite/字节验证、多版本、重开和幂等、不可覆盖/修改/删除、损坏字节、未知/宽权限存储及导入原子性。软件造故障仅修改本用例创建的存储。
- 独立进程 HTTP **2 passed**，0.29 秒：实际 Python 来源子进程、两个版本、Gateway 字节校验、冲突 409、正常退出和同库重启回执复用，另核对 401/404/400/405 和服务端 journal。只向子进程传 PATH 和软件来源凭据，不传提供方 Key。确切子进程自然退出 0，未停止其他服务。
- 后端软件全量 **1218 passed / 254 deselected**，20.31 秒、退出 0；上述 HTTP 两项作为专项另跑，其余 integration/e2e 未运行。锁定 Temporal 软件测试服务实际运行，TestClient 弃用提示保留。
- mypy **449 源文件**、Ruff/格式、S0 原 20 源、严格项目基线、秘密扫描和 diff 检查通过，最终数量见证据。无前端/生产契约改动，不重复上一批前端或契约生成回归。

首个 HTTP 专项请求因**自动审批审核服务用量限制**未执行，无进程句柄；拒绝说明明确不是“不安全”判断。原错误保留。随后用量查询 ordinaryUsageAllowed=true、已用 1%，通过原 require_escalated 审核流程重试并实际通过，未转默认权限绕过审核。该恢复只用于独立 HTTP 服务测试和软件回归，Docker 仍暂缓。

初始静态检查发现 Iterator 导入、SQL 长行和响应字典类型；已修正。测试跨目录导入原 test 模块导致 mypy 重复模块名，改为本文件明确的协议 authority double。异步测试同步 HTTP 调用改为 AsyncClient，固定自有子进程启动限定依据留在注释。两个补丁因格式化后上下文不匹配未应用，读取当前文件后修正，未当作产品成功。最终测试无失败；早期静态/审核失败均保留。

## 遗留与下一步

本批独立 HTTP 与资料存储真实运行；Docker、GridCrew 原生 PG/OIDC/S3、真实 Registry/Artifact/Evidence 登记、受治理 SkillRun/ToolCall、主备模型和三轮评测仍未运行。模型调用/费用为 0，沒有发布或激活事实。继续来源登记与 Dataset/Suite、实际轮次及预算写入、运行证明和隔离写入门禁；数据库验证恢复后补齐累计原生及浏览器证据。24 项最终标准与 S8 另行授权保持。
