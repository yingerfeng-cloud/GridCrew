# M3 独立合成资料服务

该服务为 M3 验收提供实际保存的资料版本、字节和持久 HTTP 回执。仅监听 `127.0.0.1`，按受控来源凭据读取；与 GridCrew API/Worker 独立运行。SQLite 保存资料和请求记录，正式任务、审批和评测生命周期仍由 GridCrew 的 Temporal 内核管理。

## 新建与启动

使用项目锁定的 Python。将服务凭据注入当前进程的 `GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN`，只向受控连接器凭据解析器提供同一引用；不要写在命令、聊天或版本正文中。服务只读取这项来源凭据，不需要百炼或方舟 Key。

`GRIDCREW_M3_SOURCE_STORE` 指向一个**尚不存在**的目录，其父目录须已存在。新建目录权限 0700、数据库 0600。首次导入读取现有 20 个合成原件，核对 UTF-8 字节、长度和 SHA；不修改原件或填写企业 Artifact/Evidence ID。

```bash
.venv/bin/python -m gridcrew_testing.m3_documents \
  --store "$GRIDCREW_M3_SOURCE_STORE" \
  --create-from tests/fixtures/m3_parallel/synthetic_dataset.json \
  --port 18080
```

启动输出仅包含 ready、环回地址、实际端口和服务版本。凭据不进入数据库、请求日志或输出。每个验收隔离域使用独立目录、端口和凭据，在 GridCrew 的受控目标目录中绑定实际租户/组织/空间。来源服务凭据只控制本资料服务访问，企业权限仍由 Tool Gateway 逐次校验。

## 重启与读取

保留原目录，重启时省略 `--create-from`，避免创建替代来源或覆盖历史。

```bash
.venv/bin/python -m gridcrew_testing.m3_documents \
  --store "$GRIDCREW_M3_SOURCE_STORE" \
  --port 18080
```

重开只接受应用标识/版本匹配的私有数据库。未知数据库或宽权限目录拒绝，不自动修复。用 Ctrl+C 停止本进程，服务等待自有请求线程退出；手册不提供共享资源清理命令。

读取为 GET `/v1/documents/{document_key}/versions/{version}`，要求 `Authorization: Bearer <受控来源凭据>` 和稳定 `X-GridCrew-Request-Key`。正式客户端复用已有 `ReadOnlyDocumentGateway`，服务校验精确版本，Gateway 校验响应 Schema、版本、字节/长度/SHA及请求键。

相同请求键和同一资料版本返回原回执，每次请求另追加尝试日志；键改绑另一版本返回 409，缺版本 404，未认证 401，不合法请求 400，写入 POST 405。没有 latest 回退、HTTP 上传或发布接口。资料内容、回执和日志禁止 UPDATE/DELETE；同版本不同内容导入拒绝。`data_time` 为资料在本服务注册时间，正文中的业务日期保持原字节。

## 验证边界

工作区“验收资料登记”界面可从已授权空间/环境读取精确资料版本，使用服务端 Gateway 核对后通过现有成果接口上传完整字节。需要 `workspace:read`、`connector:read`、`connector:test`，登记另需 `artifact:create`、`artifact:create_version`；当前默认身份不自动获得这些权限。环境和来源的实际注册仍由现有接口及受控配置管理。

界面原始服务回执与上传 Evidence 分别显示；上传证据用于存储字节核验。当前页面内的部分创建/上传可以复用原键继续，pending_storage 保持待确认；刷新/离开后在成果列表核对已有对象，不以一次成功提示替代企业来源血缘、评测或发布门禁。新增流程及验证边界见[登记记录](../tasks/GridCrew_M3_S4_资料读取与登记界面执行记录.md)。

新增服务端来源读取记录需要迁移 `0026_m3_source_read_receipts`；本批未实际执行迁移，Docker 复验继续暂缓。迁移后，成功 POST 返回 `X-GridCrew-Source-Read-ID`，同一路径 GET 带 `environment_id` 查询当前身份最近记录，`/{read_id}` GET 查看单条摘要。读取历史逐次检查当前连接器/环境权限，记录不包含资料正文。“最近来源读取记录”面板显示该接口数据，不代表登记、评测或发布完成，详见[回执历史记录](../tasks/GridCrew_M3_S4_来源读取历史与服务端回执执行记录.md)。

已实际验证两次独立进程启动、两版本 Gateway HTTP 字节、请求键冲突、进程重启后回执复用及认证/路径/缺版/写入拒绝，详见[执行记录](../tasks/GridCrew_M3_S4_独立资料服务与持久回执执行记录.md)。正向请求中的企业身份和版本引用为明确的软件夹具，不作为 OIDC、PostgreSQL、实际 Registry 授权或受治理 SkillRun/ToolCall 证明。

新增“核对并关联来源证据”需要 `0027_m3_source_registration`，当前迁移和原生验证尚未执行。先保存可用 Artifact 版本，再由服务端读取保存字节，与已观察来源核对并原子创建来源 Evidence/Link。另需 `artifact:read`、`artifact:download`、`evidence:create`、`evidence:read`、`artifact_evidence:link`，不得把上传 Evidence 当作来源 Evidence。来源关联仍标记诊断用途，不替代正式工具运行或评测门禁；详见[关联记录](../tasks/GridCrew_M3_S4_来源证据关联执行记录.md)。

本服务没有生成 Dataset/Suite/EvaluationRun，也不证明三轮通过或正式发布。下一步须将真实来源经授权 API 登记为 Artifact/Evidence，绑定实际环境/员工/评测对象；隔离写入预览、审批、幂等写入与查询回执另行实现。Docker 复验保持用户暂缓决定。

新版登记流程在创建成果前保存不可变登记意图。迁移 `0028_m3_source_intent` 应用后，“继续资料登记”可按当前身份查询最近原参数/真实上传回执，刷新与重新登录不依赖浏览器保存正文或成功标记。已 committed 仅查询；未完成时逐次授权、重读原版本并使用原操作键；failed 不盲重试。旧批没有意图的资料从成果列表核对，不自动回填。迁移和真实恢复闭环仍未运行，见[续办记录](../tasks/GridCrew_M3_S4_资料登记续办执行记录.md)。

## 隔离发布 profile（2026-10-18 接续）

上文启动方式保持只读。当前实现还支持显式 `--enable-publications`，仅供自有隔离验收目录、端口、凭据及租户/组织/空间使用；不连接客户系统。已有自有目录重开示意：

```bash
.venv/bin/python -m gridcrew_testing.m3_documents \
  --store "$GRIDCREW_M3_SOURCE_STORE" \
  --port 18080 \
  --enable-publications
```

该模式增加实际预览、幂等 PUT 和持久回执查询。GridCrew 默认目录现已纳入发布 Tool，并与 Tool/Artifact 工厂接通；实际执行仍需准确的不可变 Tool/Connector 版本、受控发布环境与目标、当前权限、L3 真实人工批准和原生 Task 证明。目录存在不会启动服务、配置目标或授予写入。

前置文件 Tool、preview、lookup、PUT 共用每 Task 四次上限。额度耗尽后的未知效果不额外查询或重发；按[人工处理与原恢复](M3_PUBLICATION_RECOVERY.md)保留已记录/未知事实，人工处理不代表撤销外部写入。

默认工厂的原 Task 正向与拒批已在独立本地 CLI/HTTP 专项验证，SQL/IAM/Blob/外发及初始模型/任务创建等仍为明确端口；不代表实际数据库、真实模型、完整部署或阶段通过。当前 Docker/PostgreSQL、前端与预览后台仍暂停，本轮没有按上述示例启动长期服务。详情见[接续记录](../tasks/GridCrew_M3_S4_发布默认目录与进程装配执行记录.md)。
