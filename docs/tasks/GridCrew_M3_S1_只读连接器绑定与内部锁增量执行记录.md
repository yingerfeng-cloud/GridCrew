# M3 S1 只读连接器绑定与内部锁增量执行记录

日期：2026-10-13；承接 `244e23d`。环境作者端依赖实际 Connector 实现；当前目录原仅含 M2 工作流，本轮先实现只读资料连接器及真实注册绑定。完整 S1、环境管理、候选、八步界面和 S3—S7 继续实施，不签 M3 通过。

## 本轮结果

增加已批准架构第 2 节规划的内部 `tool_gateway` 包，保持模块化 API/既有 Worker 拓扑。现有 application 定义受控目标/目录、contracts 定义文档读取/回执和诊断引用；HTTP 适配器只在新基础设施包，domain/application/Workflow 禁止依赖该包的架构反例继续成立。没有新增外部包、服务、调度器或任务状态机。

实际只读处理器使用锁内 httpx 0.28.1，Gateway 诊断入口先调用服务端 authority，再核对主体、实际连接器/环境引用、请求摘要、实现与 Schema 摘要及作用域。该入口只接受 registry_diagnostic，正式/evaluation ToolCall 生命周期、SQL authority、调用账本和 Temporal 接入仍由 S4 实现；API 的 Connector 测试/发布仍明确未就绪。

首个 profile 对应独立的合成验收资料服务：只接受显式 `http://127.0.0.1:端口` 的规范化受控目标，禁止重定向、进程代理、任意路径/端点输入和隐式重试。每次只读 GET，有连接/总时限、98304 响应字节上限、65536 原文上限、有限严格 JSON/Schema；拒绝压缩及不符内容类型。读取校验实际请求键、资料标识/版本、原文大小/摘要、服务版本和非空回执，不能用只含“成功”的 JSON 冒充结果。

凭据只由受控 resolver 解析当前 profile 的专用引用；不能复用百炼/方舟或个人环境变量。缺值、非法字符/长度拒绝且零请求；目标/凭据/服务错误正文不进入有限错误码和回执。用户 `.env.m3` 及真实 Key 未读取、复制、散列或写入。

部署目录登记真实可调用的 `gridcrew.m3.synthetic.documents.connector.v1`，实现摘要覆盖实际处理器、契约、目标和校验器源字节，输入/输出 Schema 来自实际 Pydantic 契约。真实 Registry API 可以创建、解析该版本，摘要来自已安装实现，不接受客户端 executable 标志。原 M2 绑定、Workflow/Activity 注册和 accepted 标签保持。

## 内部锁增量与 S0 保护

根工作区、API 和 Tool Worker 引用这个已规划内部包，正式锁从 107 到 108 个总记录，仅新增 `gridcrew-tool-gateway==0.0.0`；全部 **91 个 registry 包的完整记录**逐字结构保持，包括版本、依赖、平台条件、sdist/wheel URL 与哈希。离线 lock/frozen sync 成功，105 个实际安装包 pip check 通过，前端锁原字节不变。

原冻结校验首次确实退出 1（`frozen source changed: uv.lock`），原因是它保护整份锁的字节，内部工作区引用同样会改变字节。已批准架构明确规划 `tool_gateway` 等新增内部模块，本轮是该模块的实施，不引入新的外部版本或架构决定；按原授权推进，没有再请求同一依赖批准。

保留原 S0 冻结 JSON 和正式原始锁字节，后者单独归档为 [S0 锁原件](evidence/m3_s0_frozen_uv_20261012.lock)，SHA 仍与原 20 源中的 uv.lock 条目完全相同。另存[实施锁增量](evidence/m3_s1_internal_lock_extension_20261013.json)。冻结验证仅对 uv.lock 接受这一精确派生：一个指定本地内部包、三个指定工作区引用，其余整个 TOML 结构和标量类型均必须相同；当前 SHA/大小也匹配独立增量回执。

不是按 `gridcrew-*` 前缀宽泛放行，也不只比较外部版本号。旧 19 个当前文件及原 uv.lock 字节继续保护；外部版本/哈希、非规划内部包、远程替换、额外引用、头信息/布尔浮点类型、原锁篡改、假回执和前端锁变化均有拒绝反例。原阶段/预算/模型/评测设计和运行未验证状态保持，没有改写原 S0 批准或原失败。

## 修改文件

- 新 `packages/py/tool_gateway` 的包声明、诊断 Gateway/HTTP 处理器和真实回环测试；application `connector_targets.py`、contracts `document_connector.py` 及其测试。
- Root/API/Tool Worker 的包声明、uv.lock；API `registry_catalog.py`；新增真实 Connector Registry 绑定测试。
- 架构导入保护；S0 冻结校验器/反例、原始锁归档与精确内部增量回执。
- 本记录、[机器证据](evidence/m3_s1_document_connector_20261013.json)、任务索引和实施计划。

没有新迁移、UI 或新 API 路径，生成契约原字节保持。原 S0 20 源记录/其余设计源、两锁中的 pnpm 锁、M2 accepted 标签和原企业执行历史保持。

## 验证、失败与界限

最终完整软件 **1078 passed、225 integration/e2e deselected、0 skip、1 原有 Starlette 弃用 warning，18.20 秒**。连接器协议/拒绝检查 **30 passed、0 skip，2.20 秒**，包含独立真实 HTTP 服务、源字节/服务请求、坏回执/超时/重定向/超限、非法 witness/credential 零请求、凭据回执隔离和代理拒绝。它的 authority 和版本引用是明确的软件 fixture，不是 SQL/IAM/正式 Task/原生 OIDC 资格证明，也不代签 S4 journal/Fixture 或业务 Gateway 全部门禁。

原生数据库/ASGI/M1/M2 回归 **79 passed、0 skip、0 warning，22.77 秒**，包括真实新 Connector 版本绑定。最终外层资源库存检查退出 **1**，差异仍仅默认 `bridge` ID；原因未证实。专属容器/网络按完整 ID/标签清理，原其他容器/卷/具名网络保持。未放宽断言、重建默认网络或反复运行已通过功能来凑库存绿色，完整资源合取仍未通过。

全仓 mypy 392 源文件、Ruff/格式、严格产品/原型/Word/归档基线、密钥扫描、接口复现与 19 项冻结保护测试通过。锁内包检查和原始完整 registry 记录比较通过；API OpenAPI/TS 没有变化，不拿未变代码重复前端业务验收。

首次软件回归漏标新增 SQL 测试为 integration，实际产生 1 skip；补标后完整集合零 skip。该原生函数正文/签名的 AST 不变，显式原生命令无 marker 筛选，已经通过的原生测试选择和行为不变；保留前后 SHA/AST 回执。后续加严布尔/整数和浮点标量保护后，最终回归 1078。中间格式/类型、误 await 构造器、一次补丁定位和默认 uv 缓存权限错误均如实保留；缓存改用项目目录后通过。

无实际模型、客户系统调用、评测、正式发布或生产部署；本轮模型费用 0。没有 Git remote，远程 CI 未运行。

## 遗留与下一步

接下来用真实 Connector 版本实现四个环境管理接口、私有目标目录、具体版本/白名单/凭据引用落库及草稿选择。继续实现真实新 Skill/Tool、候选闭包/隔离上下文、三模板和八步界面；S3—S7 按原门禁补足预算/模型/调用、真实能力/来源、三轮/发布和恢复/兼容/资源合取。24 项最终标准、CNY 500/100/30/1 元及 S8 另行授权保持。
