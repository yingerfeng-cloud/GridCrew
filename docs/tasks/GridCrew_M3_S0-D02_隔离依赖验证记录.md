# GridCrew M3 S0-D02 隔离依赖验证记录

日期：2026-10-05（Asia/Shanghai）。状态：依赖解析失败，原候选未采纳；不是 S0 冻结或业务运行验收。

## 1. 当前结论

接续用户“请继续”，在已批准 S0 准备范围内执行[运行契约第 8 节](../architecture/M3_RUNTIME_CONTRACTS.md#8-d02-精确依赖候选与待验证)计划的隔离依赖解析。LangGraph 1.2.12 目前无法在保留项目所有已锁定共享依赖的条件下安装：`langgraph-sdk` 的 WebSocket 上界与 `websockets==17.1` 冲突。

这是本次获得的真实依赖冲突，不是 M2 产品缺陷，也不是最初 DNS 限制的替代表述。上一轮纯契约/Gateway/评分软件没有引入 LangGraph，因此其交付 `82f3e04` 不受该新发现否定。M2 未正式收口及 M3 24 项最终门禁保持不变。

## 2. 输入、步骤和官方依据

输入 HEAD：`82f3e04c7f88526c81a17a38df71519969ff03a8`，工作区初始干净，分支 `codex/m3-limited-parallel-20261004`。使用既有 Python 3.13.14 / uv 0.12.16；新建 `/private/tmp/gridcrew-m3-d02-0JFwr8`，不使用项目 `.venv` 安装新包，不升级任何依赖。

从 `uv.lock` 提取全部 71 条 registry 精确版本约束，作为共享版本保护；输入为 `langgraph==1.2.12` 加既有 `temporalio==1.30.0`、`pydantic==2.13.5`、`httpx==0.28.1`。这是核心候选依赖解析，不是安装或验证全部平台依赖。解析只用官方 PyPI，设置 timeout=20s、retries=0、only-binary、禁止 Python 下载，并请求完整传递哈希。

| 来源 | 已核对的精确要求 | 与现有锁的关系 |
| --- | --- | --- |
| [LangGraph 1.2.12 元数据](https://pypi.org/pypi/langgraph/1.2.12/json) | `langgraph-sdk>=0.4.2,<0.5.0`，Python≥3.10，MIT、非yanked；原准备稿 wheel SHA 一致 | Python下限/许可证可查，不等于兼容验证通过 |
| [SDK 0.4.2 元数据](https://pypi.org/pypi/langgraph-sdk/0.4.2/json) | `websockets>=14,<16` | 不能接受17.1 |
| [SDK 0.4.3 元数据](https://pypi.org/pypi/langgraph-sdk/0.4.3/json) | `websockets>=14,<17` | 仍不能接受17.1 |
| 当前 `uv.lock` | `websockets==17.1`；属于已有 uvicorn standard 依赖链 | 本轮必须保留，不擅自降级凑安装 |

解析器按本次可用版本得出无解。即使本期不使用 LangGraph API Server/WebSocket 客户端，SDK 仍是该版本声明的必需依赖，不能通过 `--no-deps`、篡改 metadata 或忽略依赖约束称安装合规。

## 3. 实际结果与可复核材料

1. 默认沙箱解析 exit 2：无法通过 DNS 访问 PyPI，未得到版本兼容结论。
2. 为公开依赖解析获准联网后，同一候选与约束解析 exit 1：`No solution found when resolving dependencies`。使用最小环境，不继承用户 API 凭据；没有上传项目源码或业务数据。
3. 按原方案“冲突先报告、不改基线”停止后续安装。没有完整传递锁、安装、图调用/取消/上限探针或新依赖许可证/静态外发检查通过结果；没有 Linux/Temporal 集成证据。

材料与准确命令：

- [精确基线约束](evidence/m3_d02_baseline_constraints.txt)
- [候选输入](evidence/m3_d02_requirements.in)
- [实际解析失败输出](evidence/m3_d02_resolution_failure.txt)
- [机器引用、命令、退出码和 SHA](evidence/m3_d02_probe_references.json)

机器引用中的 `output_lock=null`、安装/探针未运行状态均不得改成通过；失败临时目录保留，仓库已保存公开输入和失败材料。没有创建/清理 Docker 资源，没有代跑 M2 权限审查。

## 4. 保护、待决与下一步

项目两锁 SHA 未变：

- `uv.lock`：`f7540288cf2460b78d6a8291f7af149c6e4a661aa1e73df3aa08b990f49e3752`
- `pnpm-lock.yaml`：`dfcafc0290ac21dfa93225504fa72b5924ef97b219066556c01efd8144ce1663`

产品代码、包声明、已接受 ADR 和冻结 M2 候选没有变化；本轮只新增证据/记录并同步准备状态，不修改正式任务书或源资料清单。资料基线/密钥扫描结果由本轮最终验证记录，不把资料检查当作依赖安装成功。

D02 由“候选待验证”更新为“原候选在保留基线时冲突，需决策”。先选择兼容方向，再做有边界的隔离复验：

- 优先调查能保留现有依赖的 LangGraph/SDK 精确候选；尚无已验证替代版本，不凭推测替换。
- 如没有合适候选，再申请单项 `websockets` 调整方案与隔离验证；本轮没有批准新版本，没有改锁。正式采纳仍须说明版本/许可证、兼容范围和相应回归，不把降级当成无风险。
- 独立依赖环境/额外进程是运行拓扑选择，不默认实施；若改变既有边界，须先获得明确授权及必要 ADR。

任何方案都不能豁免 M2 收口、S0 其他条件、真实模型/费用、权限、可靠性或完整里程碑验收。当前停止依赖安装，等待方向决定，不签 S0 冻结。

## 5. 本轮证据与资料验证

- 证据完整性：通过；71 条约束逐项等于原锁，输入/失败回执 3 个 SHA 和项目两锁 SHA 一致；17.1 均不满足两条 SDK 上界。
- 严格资料基线：`--strict --check-docx --check-prototype --check-archive` exit 0，权威源哈希、语义、链接、命名与追踪通过。本轮未运行 `--check-git`；其既有 main-only 要求不适用于当前隔离分支，不改脚本或合并 main 凑通过。
- 密钥扫描：exit 0，587 个源文件通过。`git diff --check`、项目状态格式与机器引用 JSON 格式检查均 exit 0；JSON 检查显式取消 docs 忽略规则，确实检查该文件。
- 产品/执行代码、依赖声明和锁文件与输入提交无差异；main、M2 标签对象/提交/tree 未变，既有独立验收克隆仍干净。本轮只修改 11 个资料/证据文件，无新增产品测试结果，不重复宣称此前软件回归为本轮运行证据。

证据核验命令曾因内联字符串转义发生 SyntaxError，修正后又发现核验器按拼接字符串排序，而提取器按包名/版本元组排序，导致一次 AssertionError。已修正核验器并通过；保存的约束与 SHA 未改。这两次核验器错误与真实依赖无解分别记录，不作为产品缺陷或隐去依赖失败的理由。

## 6. 后续调查引用

用户随后批准保持现有依赖的[兼容候选调查](GridCrew_M3_S0-D02_兼容候选调查记录.md)：旧1.2.2/SDK0.3.15解析成功但有已知高危公告版本命中；新缓存对已修复SDK0.4.5仍复核冲突。该后续结果不改写本记录的原输入、实际失败输出或未运行事实，没有安装/采纳；单项调整验证待另行批准。
