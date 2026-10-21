# M3 浏览器装配验收入口

入口为根目录 `playwright.m3.config.ts`，用例在 `tests/e2e-m3/assembly.spec.ts`。这是一组待真实执行的装配浏览器检查，目前只完成配置软件测试、类型／lint 和用例发现；当前前端预览仍关闭。

## 范围

三种平台岗位各一个用例：复制真实平台模板、创建岗位／员工和草稿，走完八步配置界面，保存后刷新续编，再生成并回读实际不可变候选。每个用例从真实响应取得企业对象 ID，使用新 `m3-browser-<UUID>` 业务标识，核对 tenant／组织／责任人、原版本／摘要、CSRF、幂等键和 If-Match。

文件核验员另在同一真实会话的两个页面编辑同一修订：先保存第三修订，再验证第二修订提交被拒绝、本地编辑保留、已保存内容未丢失；明确撤销本地编辑、重新读取后才构建候选。根版本引用按身份集合核对，候选来源草稿摘要独立核对。

本组脚本不提交评测或发布请求，候选保持 not_started／not_published。真实三轮、版本对比、发布、入职、正式 Task、成果与恢复链仍需后续完整浏览器检查；这组入口不能单独签署 M3-06／19／23 或整阶段通过。

## 真实输入

实际运行须已有获准启动的独立本地前后端、真实 OIDC 会话、数据库和可解析的版本化依赖。本配置不包含 webServer，不启动 Vite、后台或 Docker，也不借用旧 M0—M2 入口的自动启动行为。

只通过两个环境变量提供**私有文件路径**：

- `GRIDCREW_M3_BROWSER_PROFILE_PATH`：真实引用 profile。
- `GRIDCREW_M3_BROWSER_STORAGE_STATE_PATH`：从当前真实 OIDC 登录得到的 Playwright StorageState。该文件含会话凭据，不发到聊天、不提交、不计算摘要、不纳入普通证据归档。

读取仅接受本人所有、0600 的普通单链接文件，profile 最大 65536 字节、StorageState 最大 262144 字节。符号链接、多硬链接、宽权限、错误格式和未知 profile 字段拒绝，错误保持固定文字。配置软件测试使用明确假向量，不是可直接运行的身份或版本数据。

profile 顶层字段为 `schema_version: 1`、真实 `tenant_id`／`organization_id`／`organization_label`／`principal_id` 和 `roles`。roles 必须包含 `source_cite`、`file_verify`、`delivery_review`，每岗均包含以下数组：

`workflow`、`skills`、`tools`、`connectors`、`environments`、`knowledge`、`model_policy`、`autonomy_policy`、`memory_policy`、`data_scope_policy`、`prompt`、`permission_policies`。

每项有界面中的实际 `label` 及同一实际资产的 `reference`；Reference 使用生成契约 AssetVersionContract 的 kind／scope／object_id／version／checksum／schema_version。workflow、prompt、model_policy、autonomy_policy、memory_policy、data_scope_policy 各一项；skills、permission_policies 至少一项，其余多项可空，每字段最多 16 项。租户／组织不符、重复、非整数版本和种类不符在读取阶段拒绝，实际存在性与权限仍由服务端逐次检查。profile 不接受模型 Key、Token、密码或“已通过”声明；本次没有生成占位运行 profile。

StorageState 仅提取 `127.0.0.1`、路径 `/` 的现有 HttpOnly `gridcrew_session`，不携带 IDP Cookie 或 localStorage。入口固定本地 Web 5173／API 8000，随后由真实 `/api/v1/me` 核验主体、租户和权限；没有拼造登录、服务身份或放宽 IAM。会话必须来自兼容的实际浏览器／登录环境，过期或不匹配时先恢复正常登录。

## 检查与执行

在根目录使用仓库锁定 Node 24.18.0 与现有依赖。仅发现用例，不需要 profile／会话，也不启动浏览器或服务：

```bash
NODE_PATH="$PWD/apps/web/node_modules" node \
  apps/web/node_modules/@playwright/test/cli.js \
  test -c playwright.m3.config.ts --list
```

未来获准环境准备完成、真实引用和会话路径已就绪后，同一命令去掉 `--list` 才实际执行。缺少输入会明确失败；没有按缺环境 skip，也不自动重试。保留新建对象及其审计用于核对，环境资源清理按原自有执行包处理。

每次调用使用新的 `.tools/m3-browser-<UUID>` 输出目录，进程 umask 为 077，默认保留结果；trace／自动截图／视频关闭，避免把登录会话纳入普通浏览器附件。执行包仍需私有捕获实际命令、退出码和结果，不归档会话原件。当前未执行任何真实浏览器路径，详见[准备记录](../tasks/GridCrew_M3_S5_浏览器装配验收入口准备记录.md)。
