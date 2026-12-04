# M3 独立执行身份登记与原请求恢复

本入口已实现。2026-10-22 用户已明确批准本次五项登记；实际首次发送及接续见[真实登记记录](../tasks/GridCrew_M3_S3_独立执行身份真实登记与权限核验执行记录.md)。先前七项采集／关联资产已经完成。模型、校准、应用 Worker、前端和资金登记保持关闭。[准备记录](../tasks/GridCrew_M3_S3_独立执行身份登记与原请求恢复准备执行记录.md)保留原准备时点的来源与结果。

## 固定范围

| 对象 | 登记内容与边界 |
| --- | --- |
| 本地 IdP 客户端 | `gridcrew-m3-calibration-executor`，私有 client-credentials；关闭浏览器与密码直授，`fullScopeAllowed=false`，只声明 `gridcrew-api` audience；附本次计划／请求的归属属性 |
| ServiceIdentity | 使用 IdP 返回的真实 service-account `sub`；新 Principal 必须区别于原人类和采集服务，凭据只登记本地受控引用 |
| PermissionPolicy v1 | 只含 `employee_release:read`、`execution:operate`、`model_policy:read`、`task:read`，条件固定同 tenant／service |
| AccessRole v1 | 只绑定上述确切策略 v1 |
| RoleAssignment v1 | 只向新 Principal 绑定原组织内上述角色，不作 tenant 级赋权 |

组织授权按既有 M1 规则包含其空间；本次回读要求组织、空间、四项动作和策略版本均与计划一致，范围变化即停止。执行服务没有 IAM、资金登记或员工发布权限。新客户端的服务账户属于该客户端的实际 IdP 身份，不使用随机生成的 `sub`、原人类或原负向测试客户端替代。

## 离线准备与默认审阅

先按[只读准备手册](M3_EXECUTOR_PREPARATION.md)生成当前源码的应用／意图计划，保持原持久环境、API 历史启动来源和实际前置引用。再生成独立的登记目录：

```sh
.venv/bin/python -m scripts.m3_executor_provisioning \
  --intent-plan '<本次只读意图 plan.json>' \
  --output '<新的私有登记目录>'

.venv/bin/python -m scripts.m3_executor_provisioning \
  --plan '<登记 plan.json>'
```

以上操作不联系服务，不创建凭据、操作锁或业务对象。登记计划固定五项范围、原请求键前缀、预期组织／空间、当前源码与原引用摘要；与只读意图目录分开，不能把凭据写进只读意图目录。本人所有的目录为 0700、文件为 0600；拒绝链接、重复 JSON 字段、来源与字段／类型变化。准备文件不是执行授权。

## 明确获准后的执行

```sh
.venv/bin/python -m scripts.m3_executor_provisioning \
  --plan '<同一登记 plan.json>' --apply
```

先用原生只读入口核对七项基础资源／初始事实与迁移头，再通过真实 OIDC／PKCE 和原 API 契约核对原身份、采集服务与关联 Release。保持原单 API，不重启或迁移数据库。随后只向固定原 IdP／API 发送一个客户端创建和四个 IAM 创建请求；四个 API 请求均使用原会话 CSRF、服务端权限和稳定幂等键。

最后逐对象回读当前版本／绑定；新客户端取得实际令牌，只读取当前授权范围及原关联 Release，并核对 tenant 级资金读取被拒绝。真实人类会话退出后必须为 401，管理会话不保留刷新能力。不创建 Task／CalibrationPlan，不触发 Temporal 或模型执行，不启动进程或服务。

真实客户端 secret 只保存于登记目录的 `executor-client.json`，0600／仅本人可读；API 只保存其字段引用。密码、Token、Cookie、CSRF 和 secret 不进入计划、操作回执、结果或内容摘要。不会读取 `.env.m3` 或模型提供方凭据。`executor-reference.json` 仅在全部核对通过后保存真实身份／版本引用；独立的新观察不覆盖原引用。

## 中断与明确恢复

```sh
.venv/bin/python -m scripts.m3_executor_provisioning \
  --plan '<原登记 plan.json>' --recover
```

执行前取得同目录内核锁，操作意图、发送前标记、原结果和每次执行结论追加保存。响应丢失时停止为结果未知；普通 `--apply` 不会自动续发。有原请求、原归属和原版本，才允许用显式恢复：

- IdP 创建没有幂等回放能力；恢复只查询确切 clientId。必须与本次发送标记、客户端归属和完整配置相同；查无结果时继续未知，不再次 POST。未知既有客户端、不同计划归属或身份变化均不接管。
- 四项 IAM 使用原请求键和原内容恢复；已知结果只作当前 GET 核对，未知结果由原 API 幂等回执恢复，不生成新键或替换 ID。
- 原结果矛盾、当前版本／角色／范围变化或凭据变化均停止；不轮换 secret、不删除对象、不回滚他人的资源。失败后保留已提交事实与原失败回执，不把部分成功报成完整登记。

Keycloak 创建 audience mapper 时可能额外保存 `userinfo.token.claim="false"`。回读只兼容这个确切关闭项；`true`、布尔值、其他未知 config、不同 audience 或归属仍拒绝，不修改已提交请求或放宽客户端配置。

修正代码后，原计划的源码摘要仍保留。先生成同一原环境／原范围的当前应用与只读意图，再明确接续：

```sh
.venv/bin/python -m scripts.m3_executor_provisioning \
  --plan '<原登记 plan.json>' --recover \
  --recovery-intent-plan '<当前来源、同范围的只读意图 plan.json>'
```

此模式要求已有原发送标记，逐层核对原应用／意图摘要、原环境与当前配置，仅接续源码和本地预检引用。原计划、客户端归属摘要、客户端 ID、凭据位置、请求正文及 API 键均保持；发送前再次验证。不允许普通 apply 使用历史计划，不将新源码写入旧计划或覆盖失败回执。

资金始终只有 `GET /api/v1/model-budget-pools/m3-acceptance-v1/enrollment`，403／404／422／503 不触发登记；200 也不证明唯一原账本或余额。登记成功仍为 `model_run_ready=false`，原 500／100／30／1 元和校准 2 Task／8 请求／2 元保持，实际运行须继续完成原资金及具体运行包。
