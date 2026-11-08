# M3 真实 History 严格回放执行记录

## 2026-11-08 当前参数校验源码：8份新增真实路径Replay通过

固定6af372b5／e1a6be28…，从当前Run `116a55c5-2af5-53be-841e-1df68d8ca189`原登记的七条已关闭Task读取完整原生History：N02第一轮，S01／S06／S03／N03／S05第三轮，S09第一轮；另沿S09原生父子引用取得唯一审批子流程。逐份核对原租户／Task、原生Workflow／Run、关闭事件、SHA和事件数后，使用锁定SDK1.30.0、原生产Workflow／DATA_CONVERTER、显式原namespace及`raise_on_replay_failure=True`离线严格回放，8通过／0失败。

本轮没有重复回放此前56份，旧结果保留各自来源；本次仅证明当前源码与这八份新History兼容。模型请求、Activity注册、业务Worker和Workflow控制命令均为0；没有修改正在执行的Run、源码、评分、权限或资金。拒绝／取消仍保持其真实终态，S01首次有效输出不冒充真实第二次修复。该局部结果不签署完整S6、S7或720正式评分；[受控证据索引](evidence/m3_shape46_actual_new_paths_strict_replay_20261108.json)保存实际manifest／结果与脚本SHA。

## 2026-11-08 编码22当前源码：56份严格Replay通过

固定提交aa20b960／源码a3510092…使用原生产Workflow、DATA_CONVERTER、显式原namespace及锁定SDK1.30.0，严格回放56份真实原生History，56通过、0失败。选择为下方原29份受控归档，加上Run `ca41b2d6-89bb-57c3-a75a-5fa23fe22894`已正常收尾的27份最终根Task History；逐份核对SHA、租户／Task／Workflow／Run、事件数及真实终态，保留S06错误补参及正常取消，不改变原失败。

本轮只读本地保存原件，未声称回放时重新在线采集；0模型／工具、0 Activity注册、0业务Worker、0控制命令。原3条SDK沙箱Pydantic Core导入警告保留。此次在新批次真实Task派发前完成，不混入其性能测量；不代表其他恢复／权限／主备／审批写入、完整S6或S7通过。[本轮证据](evidence/m3_gov22_current_strict_replay_20261108.json)链接确切manifest与实际结果。

## 2026-11-08 当前源码接续：29份严格Replay通过

当前提交f376d842／来源e88ee96b…使用锁定Temporal SDK 1.30.0离线严格回放29份原始History，29通过、0失败：原27份经原SHA复核的受控归档，加上本轮Run `c8193b63-9f8a-5df5-bc27-78e277cb67df`已完成N02、N03的两份完整History。当前两份原件来自本轮独立原生延迟核对，输入租户、Task、Workflow／Run、事件数及completed终态再次复核；旧27份没有重新声称在线读取成功。

回放仍只使用生产DigitalEmployeeTaskWorkflow、HumanApprovalWorkflow和DATA_CONVERTER，显式原namespace及raise_on_replay_failure=True，不注册Activities，不轮询业务队列，不发送模型／工具请求、业务控制或改动原运行任务。全部结果明确标为S6局部历史兼容证据，不是S6整体或M3验收通过。原正在执行的180项批次保持同一源码及HEAD继续。

本轮[脱敏证据索引](evidence/m3_schema_current_strict_replay_20261108.json)保存manifest／结果路径与SHA，原件仍在`.tools/m3-owned-business-host-20261102/s6-schema-current-replay-20261108-1/`。首次命令退出0；严格失败会报错，不过滤。命令日志保留3条SDK沙箱Pydantic Core动态导入警告，严格失败仍为0，未屏蔽警告。原M2 21项兼容测试仍只对应下方原日期结果，未写成本轮重跑。当前完整720、同员工浏览器链、真实恢复／权限／切备／审批写入及S7仍待完成，S8另行授权。

以下为2026-11-05原执行记录，保留其当时来源、模型上限授权状态及遗留项，不覆盖后续批准与当前状态。

日期：2026-11-05。状态：**兼容性局部实证完成；M3 仍在 S5，未签署 S6 或整体验收通过。** 本次没有运行新模型请求或新业务 Task。

## 结果和范围

使用当前锁定的 Temporal Python SDK **1.30.0**，针对实施提交 `2c63c0c`、来源 SHA `09480abcb47b9c7a26a11a621e99eee45482d520776cc18d17332fe7d2572d66`，完成 **27／27 严格 Replay，失败 0**。回放选择原 `DigitalEmployeeTaskWorkflow`、`HumanApprovalWorkflow` 和 `DATA_CONVERTER`，显式使用原 namespace，启用 `raise_on_replay_failure=True`；没有注册 Activity 或启动轮询业务队列的 Worker。

| 来源 | 数量与当前证据 | 回放结果 |
| --- | --- | --- |
| Run `25db99e8-37c8-58e7-b373-d5ae1cb873f4` 的已关闭任务 | 20 份当前在线 History；SDK 原生状态 3 completed／17 failed，逐份核对 namespace、物理 Run、输入中的租户／Task 和终态 | 20／20 通过 |
| 既存受控导出 | 7 份原始归档；4 份任务及 3 份审批子流程，原生终态 1 completed／6 canceled，核对原 SHA、原范围和父子关系 | 7／7 通过 |

合计为 24 份任务 History、3 份审批 History。原生 failed 的历史仍为 failed；Replay 通过不表示原业务决定正确或评测通过，也不释放任何旧未知占款。

另完成 `tests/test_m2_legacy_history_archive.py`、`tests/test_m2_history_archive.py` 的 **21 项历史兼容测试**。这些检查覆盖既存 M2 原始归档及其边界，不代替 M0—M3 必需全量回归。

## 在线与归档边界

首次读取旧组时，一份已关闭约 42.5 小时的 History 在线返回 `NOT_FOUND`，该次停止及已读取的 20 份原件均保留。只读核对原 namespace 配置，在线保留期为 **86,400 秒**，本轮未修改配置。

后续获取明确区分两种来源：当前 20 份重新以 SDK 核验完整关闭历史；旧 7 份使用已存在的原始导出及其原校验值，不写成当前在线验证成功。旧获取失败没有被覆盖，也未补造 History。

本轮模型调用 0、业务控制命令 0、IAM／资金变更 0。离线回放在默认网络受限环境执行，没有实例化模型／工具 Activity 处理器。M2 测试原日志保留了三条 SDK 沙箱 Pydantic Core 动态导入警告，没有过滤异常或把 Replay 失败当作通过。

## 受控证据

统一位置：`.tools/m3-owned-business-host-20261102/`，原始 History 不进入 Git。

| 文件 | SHA-256 |
| --- | --- |
| `replay_owned_closed_histories_20261105_v2.py` | `04b28866371dab38053da41d4f3b974aa965a0129de29ce50fa0d1ea7bc14164` |
| `s6-current-real-history-replay-20261105-2/manifest.json` | `c52545d0814eb808125ac3078e5c41319755d9c75960ab1893203eabef04c775` |
| `s6-current-real-history-replay-20261105-2/replay-1/result.json` | `076c41daae9ebf23d46caf168b27a8fca035d371e6548c561d377cf2fe42f4e6` |
| `s6-current-real-history-replay-20261105-2/namespace-readonly-metadata.json` | `397b93dd94793be4709e5a5391015c72d985408fdc1c55f925c538fe0d42cccc` |
| `s6-m2-history-compatibility-20261105-1/result.json` | `29c9cfd7a9a2a3c0daea780a36cc53d35320a18daa4f728156dd25a04e90d219` |

上述 manifest 包含每份 History 的完整物理引用、源文件 SHA、原生状态、类型、事件数和在线／归档标记；目录还保存 20 份新读取原件。旧 7 份原件及当时授权读取来源继续保留在 `cohort-file-current-history-capture-1/`。

首次停止证据在 `s6-current-real-history-replay-20261105-1/capture-error.json`，没有删除。M2 的实际命令日志与 JUnit 为 `s6-m2-history-compatibility-20261105-1/pytest.log`、`result.xml`，退出码 0。

本轮核心命令如下；执行包装器清除了模型 Key，并将 M2 输出写入新的私有目录：

```sh
.venv/bin/python .tools/m3-owned-business-host-20261102/replay_owned_closed_histories_20261105_v2.py --capture
.venv/bin/python .tools/m3-owned-business-host-20261102/replay_owned_closed_histories_20261105_v2.py --replay
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 OTEL_SDK_DISABLED=true .venv/bin/python -m pytest -q -p pytest_asyncio.plugin --tb=short --junitxml=.tools/m3-owned-business-host-20261102/s6-m2-history-compatibility-20261105-1/result.xml tests/test_m2_legacy_history_archive.py tests/test_m2_history_archive.py
```

捕获与回放退出码均为 0。原输出目录已存在，脚本拒绝覆盖；独立复验应通过同一冻结脚本的 `replay(新私有目录)` 保留新结果，并记录当时源码与原件 SHA。

## 遗留与下一步

- 本记录只补充 M3-02／M3-22 的历史兼容证据，不证明真实评测正确率、发布、Worker 重启／等待跨重启、全部 Continue-As-New 路径或隔离恢复通过。
- 完整软件运行的 55 项发布夹具错误仍未复现；之前三模块原顺序 146 项通过不能注销原失败。即时失败取证已经接入，后续全量若再现会立即保留原因。
- [单次输出容量提案](GridCrew_M3_单次输出容量调整提案_20261105.md)仍待批准，4,096 补丁未采用，模型保持关闭。获批后的真实单例、完整 720 case-run、浏览器闭环、S6／S7 和 S8 独立授权继续保留。

当前完整状态见[验收推进状态](GridCrew_M3_验收推进状态_20261104.md)。本轮没有修改 Workflow、领域契约、模型上限或架构基线。

修改文件为本文、验收推进状态、`docs/index.md`、`docs/tasks/index.md`、`docs/architecture/adr/index.md`。ADR 索引原先误写 ADR-014 为 Proposed；依据原用户批准和 ADR 正文核准为 Accepted，没有改变正文决定，4,096 提案仍未批准。
