# M3-S5 历史计量接线与下载最终授权执行记录

日期：2026-10-22。状态：两项源码增量与定向软件检查完成；运行环境尚未加载，不构成阶段验收。

## 结论与来源边界

本轮补齐历史计量资产在实际 API／Agent 装配路径中的传递，并为 Artifact 下载增加对象读取后的最终授权与版本复核。最终源码指纹为 `4dd158b527146b06b3d63ff5e495f0505804091306c996af13abe40b8465a665`；它是既有 M3 来源快照指纹，不是 Git 提交号。修改前 HEAD 为 `1e23c0240e0cf9de76e79ab1820ba8b0d77dd0d8`，本记录不宣称当前工作树无修改。

最终 383 项定向软件用例全部通过，1328 个文件的 mypy 检查和生成契约核验通过。新增用例为 82 项：历史计量装配 10 项、下载服务 52 项、下载 HTTP 路由 20 项；其余 301 项为相关回归。没有把软件端口或合成输入写成真实模型、真实数据库或完整集成验收。

此前 [6499 项完整软件复验](GridCrew_M3_S7_存储修复基线完整软件复验记录.md) 只属于 `1e23c02`／`241db7b32065de0ff99824d67688ad9131c7249eec83c3b5d082c8507404c845`。本轮增量发生在该全量终态之后，尚未进行包含本轮增量的新全量复验。

## 实现与文件

历史计量接线将同一个可选 `HistoricalChatCounters` 传入 API 历史评测读取、Agent 评测以及员工发布三条实际工厂路径。缺少资产或 profile／model 不匹配时保持 `unknown`，不生成计量结果，不增添发送权限；API 同时收到 `runtime_override` 与历史计量资产时明确拒绝含混装配。

下载流程在对象字节读取和原有完整性校验之后、返回内容之前，重新读取 Artifact 与指定版本，核对租户、组织、空间、版本标识、对象键、摘要、大小、媒体类型、创建者、存储可用性与扫描状态，并再次执行当前下载权限检查。读取期间发生撤权、成员移除、对象失效或版本变化时拒绝交付；普通标题或当前版本更新不会替换用户请求的原版本。既有 `not_scanned` 策略保持原状，本轮没有引入新的扫描通过结论。该检查覆盖对象 I/O 期间的变化，不承诺多次异步读取和整个响应发送之间具有原子快照。

| 文件                                                              | 修改目的                           |
| ----------------------------------------------------------------- | ---------------------------------- |
| `apps/api/src/gridcrew_api/app.py`                                | API 生命周期接收资产并处理互斥配置 |
| `apps/api/src/gridcrew_api/runtime.py`                            | 传入实际历史评测读取工厂           |
| `workers/agent/src/gridcrew_worker_agent/main.py`                 | 将同一资产传给两条 Agent 工厂路径  |
| `workers/agent/src/gridcrew_worker_agent/employee_publication.py` | 转交给发布所用历史评测读取器       |
| `packages/py/application/src/gridcrew_application/artifacts.py`   | 读取对象之后执行最终版本和权限复核 |
| `tests/test_m2_worker_startup_cleanup.py`                         | 既有工厂替身兼容新增关键字参数     |
| `tests/test_m3_budget_observation.py`                             | 既有工厂替身兼容新增关键字参数     |
| `tests/test_m3_historical_counter_composition.py`                 | 新增 10 项真实工厂装配的软件用例   |
| `tests/fixtures/artifact_download_race.py`                        | 可控制读取期间状态变化的合成端口   |
| `tests/test_artifact_download_fence.py`                           | 新增 52 项服务层下载用例           |
| `apps/api/tests/test_artifact_download_fence_http.py`             | 新增 20 项实际 ASGI 路由用例       |

每个文件的实际字节数与 SHA-256 见 [机器证据索引](evidence/m3_s5_historical_counter_and_download_fence_20261022.json)。对象读取竞态测试使用真实应用服务和权限服务配合合成端口；HTTP 测试使用实际 ASGI 路由，无真实 HTTP 服务或外部存储调用。

## 实际验证

原件目录：`.tools/m3-full-software-post-calibration-20261022/increment-checks/`。各检查保留 `start.json`、`process.json`、`result.json` 和 `stdout.log`；两次定向测试另保留原始 JSON 与 JUnit。最终来源均回读为上述 `4dd158…`、`source_unchanged=true`、无终止信号。

| 检查                       | 实际结果                                                                     | 原件目录                   |
| -------------------------- | ---------------------------------------------------------------------------- | -------------------------- |
| 最终定向回归               | 19 个文件、383 passed、0 failed／skipped／unexpected；进程退出 0，51.684 秒  | `targeted-final/`          |
| 最终类型检查               | 1328 个源文件通过，退出 0                                                    | `mypy-final/`              |
| OpenAPI 与 TypeScript 契约 | 可复现且与当前契约一致，退出 0                                               | `contracts/`               |
| Ruff 静态检查              | 本轮 11 个源码／测试文件通过，退出 0                                         | `ruff-check/`              |
| Ruff 格式检查              | 同上 11 个文件通过，退出 0                                                   | `ruff-format/`             |
| S0 设计冻结核验            | 20 份来源通过；运行门禁仍未验证                                              | `s0-freeze/`               |
| 后续运行包离线刷新         | 来源更新且保留原请求和限制，退出 0                                           | `offline-package-refresh/` |
| 后续运行包默认 review      | `prepared_offline_requires_new_user_authorization`，模型或存储操作 0，退出 0 | `offline-package-review/`  |

静态回读核对最终 JSON 的 383 项唯一收集身份与 383 项 passed 结果一致；JUnit 有 383 个 testcase，failure／error／skipped 均为 0。此处没有声称本轮具备全量复验的逐事件审计。报告、进程回执及每文件计数均以未裁剪原件索引保留。

控制器工具终态引用由根执行代理提供：定向测试 session `61500`／chunk `372109`；mypy session `12222`／chunk `393829`；契约 session `86536`／chunk `3bdd3e`；均退出 0。机器记录区分这些工具引用与实际磁盘回执，不将工具标识冒充报告内字段。

补充收口检查：严格产品基线（含 Word、原型和归档）通过；2258 份候选源文件密钥扫描通过；11 份文档的 687 个本地链接及三份证据索引中的 104 个原件摘要核对通过。首个私有文档读取脚本假定所有证据都使用顶层 `artifacts` 数组而失败，按两种已有索引结构修正后通过；原失败输出保留，不属于产品或证据原件故障。

## 先前失败保留

初次 `targeted-v1` 在来源 `58099d36e25f66c76c1ad6cfa9f112a73f9f0b77b9e7b2e118cd762909dde75b` 下退出 0；同一来源的 `mypy-v1` 退出 1，保留全部日志。其 3 条错误均来自 `tests/fixtures/artifact_download_race.py` 的动态 `replace` 关键字字典，静态检查无法证明参数与 `ArtifactRecord` 各字段的类型兼容。

夹具改为对 id、tenant、organization、workspace 使用明确的带类型分支后，最终 mypy 和 383 项定向回归均通过。这是测试夹具的类型表达问题，不归因为生产行为缺陷；初次结果未被删除或覆盖。

## 离线后续包与未完成事项

后续离线包位于 `.tools/m3-calibration-package-20261022/storage-fix-continuation-verified/`，保留原请求 `c4f121cd-0c2f-4b8f-9c52-d427cef7c13a`、探针与身份范围，原占款 2 元加下一次最多 2 元，合计上限 4 元。更新后的校准计划摘要为 `274f851955a73bc7e27f7428af6d00fc89144396457b9138cb12867cc911c165`。离线刷新和默认 review 没有执行存储探针或模型请求，不扩大运行授权。

完整隐私结论仍为 `unknown`；正式 token 计量资产与受控 loader 尚缺。原运行 API 未重启，没有加载本轮源码。本轮软件增量与离线包准备未调用模型、Docker、真实数据库或真实对象存储。

下一步按 [完整取证实施设计](../architecture/M3_隐私与范围完整取证实施设计_20261022.md) 继续补齐资产和证据；具体存储探针与后续校准仍须等待其既有明确执行方案的授权。此记录不签署 S5、S7、完整集成、真实校准或 M3 最终验收。
