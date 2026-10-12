# GridCrew M3 正式依赖采用基线

2026-10-12正式设计冻结：用户已批准[阶段门禁澄清](../tasks/GridCrew_M3_S0_设计冻结与运行门禁澄清提案.md)，本文当前设计及参数纳入[S0冻结清单](../tasks/evidence/m3_s0_design_freeze_20261012.json)。设计允许进入S1—S2；实际鉴权/账本在S3、来源Fixture在S4、运行Dataset/Suite及完整三轮在S5验证。未验证能力保持未就绪，历史日期说明按原时点解释。无新增架构偏离或Accepted ADR变更。

日期：2026-10-09。状态：**用户明确批准正式采用；精确声明、正式哈希锁和 frozen 安装已落实**。完整回归的实际结论见[采用记录](../tasks/GridCrew_M3_S0_正式依赖采用与模型配置记录.md)；模型条件尚缺，S0 未冻结。

本文件承接[M0 技术栈基线](TECH_STACK_BASELINE.md)与既有[M3 运行契约](M3_RUNTIME_CONTRACTS.md)，不改架构/Accepted ADR。M3 执行仍为模块化 API 与原三类 Worker；LangGraph 只服务有界 Activity，不引入 LangGraph Server、checkpointer 生命周期或第二企业任务内核。

| 组件                                 | 正式精确版本                                   | 用途与依据                                                           |
| ------------------------------------ | ---------------------------------------------- | -------------------------------------------------------------------- |
| Python / Temporal / Pydantic / httpx | 3.13.14 / 1.30.0 / 2.13.5 / 0.28.1             | 原版本保持；不为引入图升级已有执行或契约框架                         |
| LangGraph                            | 1.2.12                                         | 由 Agent Worker 声明；后续有界认知模块使用，当前无业务图接入         |
| LangGraph SDK                        | 0.4.5                                          | 约束依赖，保持此前已审查版本；不创建远程 SDK 客户端或 LangGraph 服务 |
| WebSocket                            | 16.1.1                                         | 唯一原包调整17.1→16.1.1，满足 SDK `<17` 且已有传输实证               |
| 新增传递包                           | 共20个新增包，含上述图/SDK                     | 精确清单沿用隔离机器引用；根约束防止正式解析静默换成未审查版本       |
| 前端/工具                            | 原 Node24.18.0、pnpm11.17.0、uv0.12.16及前端锁 | 本次不修改                                                           |

[LangGraph 精确元数据](https://pypi.org/pypi/langgraph/1.2.12/json)、[SDK 精确元数据](https://pypi.org/pypi/langgraph-sdk/0.4.5/json)及[官方授权公告](https://github.com/langchain-ai/langgraph/security/advisories/GHSA-fvww-7h3r-vfhp)于本轮重新读取；保留既有精确候选，不选旧 SDK0.3.15。官方元数据/公告核对不等于无漏洞或 GridCrew 可达性审计。

许可证表达式与 orjson3.12.0/ormsgpack1.12.2 的条件按[既有获批准入](../compliance/M3_S0_D02_LICENSE_ADMISSION.md)执行，不移除 MPL 条件、不扩大其他表达式。客户分发前仍核对对应源码和许可材料，门禁通过不是分发验收。

本次明确批准之前的 Linux 实际安装/有界图/传输/162项软件与许可证证据见[执行记录](../tasks/GridCrew_M3_正式执行接续记录.md)。该轮属于依赖准备，当时尚无正式锁/frozen工程/真实业务完整集成结论。候选完全沿用[91包隔离清单](../tasks/evidence/m3_d02_ws1611_resolution_ISOLATED_NOT_ADOPTED.txt)，未篡改此前失败或将其改记为通过。

本次明确批准之前，[采用补丁](../tasks/evidence/m3_d02_formal_adoption_proposal_20261009.patch)仅包含 Agent Worker 声明和根精确约束，未应用、未生成新正式锁。自动审批拒绝联网正式改锁，要求明确批准；获得批准后再执行官方 PyPI 解析、逐项70版本不变检查、完整哈希锁、frozen安装、受影响工程与执行验证，并据实际结果更新本文件。不得把该补丁当作已安装或已通过的运行能力。

## 2026-10-09 正式采用接续

用户明确批准原提案写入正式锁，原自动审批拒绝已解除，上文候选调查/未采用描述仅保留原时点。Agent Worker 正式声明 `langgraph==1.2.12`，根约束锁定 SDK 0.4.5、WebSocket 16.1.1 及其余已审查新增版本。官方 PyPI 解析和完整 SHA-256 锁核对成功：共 91 个 registry 版本，新增 20 个、其余 70 原版本保持。`pnpm-lock.yaml` 原字节不变。

配置包新增直接声明 `python-dotenv==1.2.3`，因为本次显式私有文件加载器使用其公开解析 API；该版本已在原锁内，没有新增 registry 版本或升级原依赖。正式锁 SHA-256：`099788ac3b5746282edcdc84c92d5d87b4313eaba663bd0504dbcf48a168905f`。

macOS ARM64 frozen 安装选择 89 个 registry 包；另外两个为 Windows 的 colorama 和 Emscripten 的 httpx2-jsfetch 条件分支，不能把锁的 91 项写成 91 项本机安装。`uv pip check` 核对全部 104 个实际安装包（含自有包）无冲突。新克隆工程检查通过 858 Python / 19 前端，原获批许可证门禁核对 89 Python / 380 Node。完整真实回归另见实际回执，不把隔离或软件结果冒称业务执行通过。

正式许可证增量报告见[核对记录](../compliance/M3_FORMAL_DEPENDENCY_LICENSE_REPORT.md)。旧许可证拒绝、首次网络失败和正式采用之前的未通过结论均保留。正式采用不启动远程 LangGraph 服务或托管 tracing，不改变 Accepted ADR、Temporal/Worker 拓扑或任务状态权威。
