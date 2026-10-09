# GridCrew M3 依赖候选采用基线

日期：2026-10-09。状态：可审阅提案；**未批准正式采用，正式锁与项目安装集合不变**。

本文件承接[M0 技术栈基线](TECH_STACK_BASELINE.md)与既有[M3 运行契约](M3_RUNTIME_CONTRACTS.md)，不改架构/Accepted ADR。M3 执行仍为模块化 API 与原三类 Worker；LangGraph 只服务有界 Activity，不引入 LangGraph Server、checkpointer 生命周期或第二企业任务内核。

| 组件                                 | 精确候选                                       | 用途与依据                                                           |
| ------------------------------------ | ---------------------------------------------- | -------------------------------------------------------------------- |
| Python / Temporal / Pydantic / httpx | 3.13.14 / 1.30.0 / 2.13.5 / 0.28.1             | 原版本保持；不为引入图升级已有执行或契约框架                         |
| LangGraph                            | 1.2.12                                         | 由 Agent Worker 声明；后续有界认知模块使用，当前无业务图接入         |
| LangGraph SDK                        | 0.4.5                                          | 约束依赖，保持此前已审查版本；不创建远程 SDK 客户端或 LangGraph 服务 |
| WebSocket                            | 16.1.1                                         | 唯一原包调整17.1→16.1.1，满足 SDK `<17` 且已有传输实证               |
| 新增传递包                           | 共20个新增包，含上述图/SDK                     | 精确清单沿用隔离机器引用；根约束防止正式解析静默换成未审查版本       |
| 前端/工具                            | 原 Node24.18.0、pnpm11.17.0、uv0.12.16及前端锁 | 本提案不修改                                                         |

[LangGraph 精确元数据](https://pypi.org/pypi/langgraph/1.2.12/json)、[SDK 精确元数据](https://pypi.org/pypi/langgraph-sdk/0.4.5/json)及[官方授权公告](https://github.com/langchain-ai/langgraph/security/advisories/GHSA-fvww-7h3r-vfhp)于本轮重新读取；保留既有精确候选，不选旧 SDK0.3.15。官方元数据/公告核对不等于无漏洞或 GridCrew 可达性审计。

许可证表达式与 orjson3.12.0/ormsgpack1.12.2 的条件按[既有获批准入](../compliance/M3_S0_D02_LICENSE_ADMISSION.md)执行，不移除 MPL 条件、不扩大其他表达式。客户分发前仍核对对应源码和许可材料，门禁通过不是分发验收。

本轮新增 Linux 实际安装/有界图/传输/162项软件与许可证证据见[执行记录](../tasks/GridCrew_M3_正式执行接续记录.md)。这是依赖准备，尚无正式锁/frozen工程/真实业务完整集成结论。候选完全沿用[91包隔离清单](../tasks/evidence/m3_d02_ws1611_resolution_ISOLATED_NOT_ADOPTED.txt)，未篡改此前失败或将其改记为通过。

[采用补丁](../tasks/evidence/m3_d02_formal_adoption_proposal_20261009.patch)仅包含 Agent Worker 声明和根精确约束，未应用、未生成新正式锁。自动审批拒绝联网正式改锁，要求明确批准；获得批准后再执行官方 PyPI 解析、逐项70版本不变检查、完整哈希锁、frozen安装、受影响工程与执行验证，并据实际结果更新本文件。不得把该补丁当作已安装或已通过的运行能力。
