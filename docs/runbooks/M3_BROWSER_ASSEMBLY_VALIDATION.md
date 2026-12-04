# M3 浏览器装配验收入口

入口为根目录 `playwright.m3.config.ts`，用例在 `tests/e2e-m3/assembly.spec.ts`。**2026-11-04 三岗位真实用例全部通过，退出码0**：从平台当前模板创建、保存刷新、文件岗并发冲突和候选冻结／回读均执行。未调用模型或提交评测、发布。原专用前后端、正常OIDC及真实引用来自当前运行包；结束时用服务端最新CSRF正常注销并核对401。私有结果为 `.tools/m3-owned-business-host-20261102/approval22-real-browser-assembly-4/result.json`，不归档会话材料。

实际复验修正三项脚本问题：平台标签使用`V`，从同岗位已返回版本中选当前最高版本，非搜索下拉列表通过有界真实键盘导航呈现虚拟选项。旧误选V1产生的三份员工／草稿及422失败保留；不降低候选能力要求。三岗位通过不等于M3全部浏览器验收通过，下述评测／发布全程仍待完成。2026-10-25 的37项配置软件检查及只读浏览器检查为历史验证。

同日接续已修复快速切回页面时会话仍被5秒缓存接纳的问题：身份查询每次页面返回均刷新，未提交表单保持，服务端CSRF和IAM不变，变更请求不自动重试。完整Web的518条断言、构建／类型／lint通过。真实双页面会话专项使用明确的无界面页面返回事件，真实身份读取／鉴权与注销通过；原生标签可见性变化仍未证明，详见[实际结果与边界](../tasks/GridCrew_M3_最小方案真实验收执行记录_20261024.md#2026-10-25完整软件结果本机协议通过与页面会话修复)。

## 范围

三种平台岗位各一个用例：复制真实平台模板、创建岗位／员工和草稿，走完八步配置界面，保存后刷新续编，再生成并回读实际不可变候选。每个用例从真实响应取得企业对象 ID，使用新 `m3-browser-<UUID>` 业务标识，核对 tenant／组织／责任人、原版本／摘要、CSRF、幂等键和 If-Match。

文件核验员另在同一真实会话的两个页面编辑同一修订：先保存第三修订，再验证第二修订提交被拒绝、本地编辑保留、已保存内容未丢失；明确撤销本地编辑、重新读取后才构建候选。根版本引用按身份集合核对，候选来源草稿摘要独立核对。

切回第一页面后先观察页面自身新的`/me`响应，并核对原主体／租户，再提交旧草稿修订。无界面Chromium会保持页面visible，脚本因此明确发送`visibilitychange`页面输入；这模拟切页输入，不替换网络、会话或权限结果，不能把它描述为观察到原生标签可见性变化。

本组脚本不提交评测或发布请求，候选保持 not_started／not_published。真实三轮、版本对比、发布、入职、正式 Task、成果与恢复链仍需后续完整浏览器检查；这组入口不能单独签署 M3-06／19／23 或整阶段通过。

## 真实输入

实际运行须已有获准启动的独立本地前后端、真实 OIDC 会话、数据库和可解析的版本化依赖。本配置不包含 webServer，不启动 Vite、后台或 Docker，也不借用旧 M0—M2 入口的自动启动行为。

通过两个环境变量提供**私有文件路径**：

- `GRIDCREW_M3_BROWSER_PROFILE_PATH`：真实引用 profile。
- `GRIDCREW_M3_BROWSER_STORAGE_STATE_PATH`：从当前真实 OIDC 登录得到的 Playwright StorageState。该文件含会话凭据，不发到聊天、不提交、不计算摘要、不纳入普通证据归档。

读取仅接受本人所有、0600 的普通单链接文件，profile 最大 65536 字节、StorageState 最大 262144 字节。符号链接、多硬链接、宽权限、错误格式和未知 profile 字段拒绝，错误保持固定文字。配置软件测试使用明确假向量，不是可直接运行的身份或版本数据。

profile 顶层字段为 `schema_version: 1`、真实 `tenant_id`／`organization_id`／`organization_label`／`principal_id` 和 `roles`。roles 必须包含 `source_cite`、`file_verify`、`delivery_review`，每岗均包含以下数组：

`workflow`、`skills`、`tools`、`connectors`、`environments`、`knowledge`、`model_policy`、`autonomy_policy`、`memory_policy`、`data_scope_policy`、`prompt`、`permission_policies`。

每项有界面中的实际 `label` 及同一实际资产的 `reference`；Reference 使用生成契约 AssetVersionContract 的 kind／scope／object_id／version／checksum／schema_version。workflow、prompt、model_policy、autonomy_policy、memory_policy、data_scope_policy 各一项；skills、permission_policies 至少一项，其余多项可空，每字段最多 16 项。租户／组织不符、重复、非整数版本和种类不符在读取阶段拒绝，实际存在性与权限仍由服务端逐次检查。profile 不接受模型 Key、Token、密码或“已通过”声明；本次没有生成占位运行 profile。

StorageState 仅提取 `127.0.0.1`、路径 `/` 的现有 HttpOnly `gridcrew_session`，不携带 IDP Cookie 或 localStorage。默认 Web 5173／API 8000 保持；专用运行环境可同时设置 `GRIDCREW_M3_BROWSER_WEB_BASE_URL` 与 `GRIDCREW_M3_BROWSER_API_BASE_URL`。两者必须成对，严格为带 1024—65535 明确端口的规范 `http://127.0.0.1:<port>`，且不能相同；其他主机、凭据、路径、查询、片段、非规范写法或单边覆盖在连接前拒绝。当前专用环境为 Web `http://127.0.0.1:52219`、API `http://127.0.0.1:36556`，不能仅因端口可连接便认为归属已核验。

`session.ts` 只观察页面自身的真实 `/api/v1/me` 响应来核验主体与租户；需要切租户时观察真实选择响应。独立再 GET `/me` 会轮换 UI 刚取得的 CSRF，原脚本据此制造的失效已移除。该改动没有调整服务端认证、CSRF 或 IAM。会话必须来自兼容的真实 OIDC 登录环境，过期或不匹配时先恢复正常登录。

## 检查与执行

在根目录使用仓库锁定 Node 24.18.0 与现有依赖。仅发现用例，不需要 profile／会话，也不启动浏览器或服务：

```bash
NODE_PATH="$PWD/apps/web/node_modules" node \
  apps/web/node_modules/@playwright/test/cli.js \
  test -c playwright.m3.config.ts --list
```

已获准环境的真实引用和会话路径就绪后，同一命令去掉 `--list` 才实际执行三个创建用例。专用环境应同时提供上述两个端点变量；当前也可用相同端点仅 `--list` 检查，不读取会话或创建对象。缺少输入会明确失败；没有按缺环境 skip，也不自动重试。保留新建对象及其审计用于核对，环境资源清理按原自有执行包处理。

每次调用使用新的 `.tools/m3-browser-<UUID>` 输出目录，进程 umask 为 077，默认保留结果；trace／自动截图／视频关闭，避免把登录会话纳入普通浏览器附件。执行包仍需私有捕获实际命令、退出码和结果，不归档会话原件。早期未运行时点见[准备记录](../tasks/GridCrew_M3_S5_浏览器装配验收入口准备记录.md)，当前实际局部检查及尚未执行的完整范围见[最小方案执行记录](../tasks/GridCrew_M3_最小方案真实验收执行记录_20261024.md)。
