# M3 S5 账号回执取证与同进程接续

日期：2026-10-24。起点 `aeb9a6c8f76c4d2e2d393264416dcc702dda1bcb`；分支 `codex/m3-limited-parallel-20261004`。承接[最小执行方案](GridCrew_M3_真实验收最小执行方案.md)及[上一笔收尾](GridCrew_M3_S5_任务结束核算收尾接续记录.md)。ADR-014 仍 Proposed；本轮为默认关闭的软件准备，未获得或执行新的真实运行许可。

## 改动

补齐账号访问证据的生产方。它只读原校准首个已持久发送／回执、完整输入和输出原件，以原编码／解码器重新核对固定目标、当前凭据快照、Task／预算来源及当前权限，然后在同一事务写入新的账号访问 Evidence、Audit 和 Outbox。原始 input／output、失败状态、未知费用及占款不改变。只核验账号访问，不签发完整计量、账户报价或账单证明。

来源必须对应首个固定探针，响应具有真实目标、请求标识及合规 usage。原校准的 `framing_unverified` 仅允许取得账号可达事实，不能被改写为校准成功；失败或未知首回执不能用迟到成功响应替换。原件路径／字节／摘要／时间／范围或权限不符时不产生证明；重复操作复用原 Evidence，不重复写入审计。观察有效期固定为 24 小时；每次实际调用仍需当前权限、预算及有效凭据。

准备的 Agent 入口可接收已经加载的绑定。校准运行保留同一 Inventory 实例，取证入口要求对象身份一致，后续 Worker 直接复用该实例，不重新加载文件或复制旧绑定 ID。普通 CLI／默认启动选择保持；这不是新执行内核或额外模型调用入口。

改动文件：

- `packages/py/persistence/src/gridcrew_persistence/model_calibration_access.py`
- `workers/agent/src/gridcrew_worker_agent/model_calibration.py`
- `workers/agent/src/gridcrew_worker_agent/reference_main.py`
- `tests/test_m3_calibration_account_access.py`

运行说明见[Worker 资产手册](../runbooks/M3_WORKER_ASSET_LOADING.md)，源码及验证摘要见[机器记录](evidence/m3_s5_calibration_account_access_20261024.json)。没有修改依赖、公开 API、数据结构、迁移或原冻结文件。

## 验证

最终来源 `e4721e85845eac0df9f6f062fff1a8a7f8d7e137a7def5196ba154bd3bbd93ae` 的 **247 项唯一相关软件用例通过，含新增 25 项；0 failed／0 skipped／0 unexpected**。覆盖两目标、原证据原样保留、相同来源重复读取、原账号证明消费者、过期、失败／未知、篡改／丢失、撤权及同一 Inventory 接续。测试明确使用合成响应、临时对象和 SQL／IAM 端口，没有真实模型或 PostgreSQL。

早期两次各 1 项夹具失败：先缺服务主体，后缺显式 Connector 端口；补齐原构造契约后通过。首次类型检查遗漏目标参数，后一次报告 9 处新增夹具类型问题，均已修正；早期原件保留，不与最终结果累加。最终 mypy 1543 源文件、Ruff、1982 文件格式、OpenAPI／TypeScript 重现、原 20 份 S0 冻结、密钥扫描及严格资料／原型／归档基线通过。

本轮未读取或修改实际 `.env.m3`，未启动实际 API、Worker、前端、Docker 或 PostgreSQL，0 真实模型发送；0054 未应用，原预算及占款未动。

## 下一步与停点

账号证明的生产和消费现已具备软件接线。下一步只准备具体运行包：原资源盘点／存储核验、两家各一项首轮取证及同进程 Worker，然后真实员工任务、三轮评测、浏览器／发布回滚和恢复。原校准遇封装未核验会停止整组，因此后续取证用两个单目标清单、合计最多 2 Task／2 次请求／2 元预留，并计入原 500／100／30／1 元额度；不能借此重复旧未知发送或解除旧占款。

这只是待确认最小方案下的运行包准备方向，没有启用上述清单。M3 仍在 S5 实施，真实 S3—S7 未通过；原最小方案仍待确认，不重复提出，S8 另行授权。
