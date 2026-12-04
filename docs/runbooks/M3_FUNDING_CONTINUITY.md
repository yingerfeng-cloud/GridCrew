# M3 原资金来源与登记接续

本入口接续现有固定预算 API，不增加资金池类型、额度或结算逻辑。默认离线，真实登记尚未执行；模型、校准、Worker、前端和资金登记仍关闭。具体准备、验证及原件见[执行记录](../tasks/GridCrew_M3_S3_原资金来源与登记接续准备执行记录.md)。

## 离线准备与只读检查

先按[原应用／执行意图准备](M3_EXECUTOR_PREPARATION.md)生成当前源码的私有计划；它引用原七项基础资源和实际采集／关联资产，不要求执行身份已经登记：

```sh
.venv/bin/python -m scripts.m3_funding_continuity \
  --intent-plan '<当前只读意图 plan.json>' \
  --output '<新的私有资金准备目录>'

.venv/bin/python -m scripts.m3_funding_continuity \
  --plan '<资金 plan.json>'

.venv/bin/python -m scripts.m3_funding_continuity \
  --plan '<资金 plan.json>' --inspect
```

前两步不联系服务，也不创建资金来源标记、锁或登记记录。显式 inspect 先只读核对原七项资源、迁移头与初始化事实，再开启强制 `READ ONLY`／`REPEATABLE READ` 事务读取原数据库身份及预算池、账户、预留、Task 绑定、原登记 Outbox／Audit；查询行数有上限。真实人类 OIDC／PKCE 登录核对固定登记 GET，最后注销并验证 me 为 401。

没有 Pool 时，API 必须为 404 且其余资金事实全部为空；孤立账目或历史不一致都停止，不走 POST。存在 Pool 时，必须同租户、同 profile，API 回执与唯一原 Outbox／成功 Audit、创建者、请求摘要、固定上限和关联信息一致；其他租户已占 profile、403／422／503 均停止。200 不作为剩余额度、提供方余额或模型运行资格。

## 明确登记范围获准后

```sh
.venv/bin/python -m scripts.m3_funding_continuity \
  --plan '<同一资金 plan.json>' --enroll
```

该命令要求另外明确的资金登记范围，不能由五项执行身份许可、离线文件或 inspect 成功推出。它使用原 API `POST /api/v1/model-budget-pools/m3-acceptance-v1/enrollments`，正文固定 `{}`，沿用服务端 `m3-funding-pool:enroll:v1` 和 2026-10-09 的原授权引用；调用者不能选择新 profile、tenant、额度、重置或批准布尔值。

接续入口把原基础计划／容器／卷、数据库名／OID、API 来源及 tenant 固定到本人所有的 `.tools/m3-funding/m3-acceptance-v1.source.json`（目录 0700、文件 0600），并持有同目录内核锁。已有来源不符即拒绝；不能因换库查无登记而再次选择一份 500 元。标记不含数据库 URL、密码、模型密钥或余额，也不授予任何运行权限。

不存在原 Pool 时，在发送前追加原键、摘要、空正文和来源标记，再至多发送一次。已存在且来源完整时只回读，不重发。登记后再次 GET／SQL 核验原结果与 Audit／Outbox，前后账户、预留和 Task 绑定必须完全保持；不为登记分配账户或释放任何占款。原有资金事实有变化即保留实际结果并停止。

## 响应丢失与恢复

```sh
.venv/bin/python -m scripts.m3_funding_continuity \
  --plan '<原资金 plan.json>' --recover
```

发送或回执未知时，保留原标记与来源，普通 enroll 不自动续发。显式 recover 先从原源读取：若原登记已存在，直接核对；若原源仍无登记，只允许原服务端键和同一空正文的幂等恢复。不得新建键／换库、补写余额或用新的时间／操作者重建原回执。

每次 inspect／enroll／recover 各自保存独立私有结果；失败只保留安全错误代码／类型，原失败不覆盖。秘密、完整连接串、Cookie、CSRF 和 Token 不写入结果或内容摘要；不读取 `.env.m3` 或模型凭据。文件／来源／范围／上限变化、链接、并发或原件矛盾均拒绝。

当前只是准备和只读核对。即使未来登记成功，仍保持 `model_run_ready=false`，须继续实际独立执行身份、具体校准包、当前 IAM／对象存储、真实计量／账单和运行授权。原 500／100／30／1 元、校准 2 Task／8 请求／2 元及 S8 边界保持。
