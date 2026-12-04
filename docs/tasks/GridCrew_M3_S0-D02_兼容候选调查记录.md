# GridCrew M3 S0-D02 兼容候选调查记录

日期：2026-10-05（Asia/Shanghai）。状态：调查完成，旧候选可解析但有已知安全风险；未采纳、未安装，D02 未正式通过。

后续：用户已批准单项WebSocket隔离调整验证，见[新记录](GridCrew_M3_S0-D02_单项依赖隔离验证记录.md)。以下“待批准/未安装”是本次兼容调查结束时的历史状态，不覆盖后续实际回执，也不改变旧SDK不采纳结论。

## 1. 授权、范围与结论

用户对“调查保持现有依赖不变的兼容候选”明确回复“是，请继续”。输入提交 `ff8c04ebd263f84f29ea82cbc78ad7f24f112f8d`，初始工作区干净，继续使用 `codex/m3-limited-parallel-20261004`。本轮仅官方公开元数据、有限候选解析与资料同步，不调整项目依赖、安装/运行新库或进入业务实现。此前真实无解记录及失败材料保持原样，见[首轮记录](GridCrew_M3_S0-D02_隔离依赖验证记录.md)。

本轮找到 **LangGraph 1.2.2 / SDK 0.3.15**：在全部 71 条原版本约束下实际解析成功，共 91 个包，20 个新增传递/候选包，仅保存为未采纳的解析回执。SDK 0.3.15 落在官方高危授权缺陷的影响版本范围；不把依赖解析成功签成安全准入、运行验证或 D02 通过。

最新稳定元数据为 LangGraph 1.2.12 / SDK 0.4.5。SDK 0.4.5 已超过该授权缺陷的修复下限，但仍要求 `websockets>=14,<17`；与原 17.1 的新缓存精确复核仍 exit 1 无解。在本轮已调查范围内，没有直接推荐采纳且保留原共享依赖的候选。此结论不是所有历史/未来版本的穷尽证明，也不是 M2 缺陷判定。

## 2. 官方元数据与候选筛选

使用既有 Python 3.13.14 / uv 0.12.16，新建 `/private/tmp/gridcrew-m3-d02-compat-mRsW4G`。官方 PyPI 读取两份发布索引及 27 个唯一精确版本元数据：LangGraph 1.0.10、1.1.10、1.2.0—1.2.12；SDK 0.1.74、0.2.14/15、0.3.0/14/15、0.4.0—0.4.5。分两批有界请求，不查询预发布、第三方镜像或任意业务端点。

| 版本组 | 已核对结果 | 处理 |
| --- | --- | --- |
| LangGraph 1.2.0—1.2.2 | SDK `>=0.3.0,<0.4.0` | 选最近的非 yanked 1.2.2 与 0.3.15，验证解析；不向更老候选盲退 |
| LangGraph 1.2.3—1.2.12 | SDK `>=0.4.2,<0.5.0` | 1.2.3 已 yanked，排除；其余在当前 SDK 上界下不能接受 WebSocket 17.1 |
| SDK 0.3.15 | 没有直接 WebSocket 依赖，MIT、非 yanked | 只说明少一条直接约束；完整兼容由后续真实解析证明 |
| SDK 0.4.0—0.4.2 / 0.4.3—0.4.5 | WebSocket 上界分别 `<16` / `<17` | 原 17.1 均不满足，0.4.5 精确复核失败 |

边界元数据原件摘要及来源/wheel SHA 见[12 版本机器材料](evidence/m3_d02_compat_boundary_metadata.json)，其余已核对版本、来源及精确复核见[机器引用](evidence/m3_d02_compat_references.json)。[官方发布政策](https://docs.langchain.com/oss/python/release-policy)描述 1.x 的稳定/LTS 策略，但不能解释为每个旧补丁仍收到全部修复；同属 1.x 不等于无维护差距。

## 3. 实际隔离解析与保存材料

解析同时输入候选文件与原 71 条精确版本文件，后者也作为 constraints：既验证完整第三方基线共存，又防止只把不在新依赖链中的版本留在约束表。使用官方 PyPI、20s timeout、0 网络重试、only-binary、完整哈希、禁止 Python 下载；只解析，不执行安装或构建。临时目录和独立缓存保留。

| 精确输入 | 实际退出 | 结果 |
| --- | --- | --- |
| 1.2.2 / SDK 0.3.15 + 71 原精确版本 | 0 | 91 个包，解析器报告 1m23s；71 个原版本逐项保留，每个解析项有 SHA 哈希 |
| 1.2.12 / SDK 0.4.5 + 71 原精确版本 | 1 | WebSocket 17.1 与 SDK `<17` 冲突，无输出锁 |

证据文件：[旧候选输入](evidence/m3_d02_compat_candidate.in)、[新候选复核输入](evidence/m3_d02_compat_current.in)、[新候选实际失败输出](evidence/m3_d02_compat_current_failure.txt)、[完整未采纳解析回执](evidence/m3_d02_compat_resolution_ONLY_NOT_ADOPTED.txt)。后者不是项目 `uv.lock`，不得作为已批准安装清单使用；SHA 为 `a159383d1daf0983c9e4e74398929522c9ff572fea895f48320031748740c9a4`。

新增解析集合包括 LangChain Core 1.6.6、Checkpoint 4.2.0、Prebuilt 1.1.0、LangSmith 0.14.4 等，完整 20 包列表见机器引用。没有安装/启动 LangSmith 或执行遥测；仍须后续验证自动外发关闭、完整许可证及运行边界，不能以本期不使用远程图为由忽略传递依赖。

## 4. 安全与维护判定

[官方 GHSA-fvww-7h3r-vfhp](https://github.com/langchain-ai/langgraph/security/advisories/GHSA-fvww-7h3r-vfhp)将 SDK `>=0.1.45,<=0.4.3` 列为受影响，严重级别 High，修复版本 0.4.4。触发条件是 Python 部署使用受影响的资源授权装饰器 `actions=`。旧候选 0.3.15 在版本范围内；本期原设计不用 SDK 授权服务，**这并不证明该缺陷在 GridCrew 可达或已经发生**。本轮没有安装、没有攻击验证，也不替用户批准风险例外或新增授权服务。默认不推荐直接引入该旧 SDK。

[URL 路径公告](https://github.com/langchain-ai/langgraph/security/advisories/GHSA-w39p-vh2g-g8g5)的修复下限是 SDK 0.3.15，它确实修复另一项问题，不能因此推断全部风险已修复。[Checkpoint JSON 公告](https://github.com/langchain-ai/langgraph/security/advisories/GHSA-fjqc-hq36-qh5p)修复下限 4.1.1、[BaseCache 公告](https://github.com/langchain-ai/langgraph/security/advisories/GHSA-mhr3-j7m5-c7c9)修复下限 4.0.0；此次解析出的 4.2.0 高于两者。只核对这些公开公告，不宣称完成全传递漏洞/许可证审计。

[1.2.2 发布记录](https://github.com/langchain-ai/langgraph/releases/tag/1.2.2)与[1.2.12 发布记录](https://github.com/langchain-ai/langgraph/releases/tag/1.2.12)均已查阅，但未逐补丁审阅完整差异。版本回退存在修复/行为差距，不能靠 SemVer 或有限元数据自动保证未来业务兼容。

## 5. 停点与待批准下一步

保持项目两锁、包声明、业务代码、已接受 ADR、main、M2 标签/候选及独立验收介质不变。没有安装、StateGraph/取消/步骤上限探针、Linux 安装/运行、真实模型/工具调用、Temporal/Worker 注册或运行；没有付费、M2 权限补证、S0 冻结或阶段整体签署。

建议另行批准：**仅在隔离副本验证单项 WebSocket 调整**，优先保留 LangGraph 1.2.12 / 已修复 SDK 0.4.5，其余 70 个共享版本不变。先选精确 WebSocket 候选、核对许可证/公告，再做解析与必要的隔离安装/有界图探针及现有 uvicorn 兼容验证；不能直接改正式锁。具体版本和运行验证范围待批准，当前没有“WebSocket 调整已通过”结果。若需独立环境/额外进程或接受旧 SDK 风险，必须单独评估并获得相应授权，不默认改拓扑或绕过漏洞修复。

## 6. 本轮资料验证

证据完整性 exit 0：91 个精确包、71 个原版本逐项保持、每项哈希存在，保存回执与临时原件 SHA 相同；5 份证据 SHA、两锁 SHA、27 个元数据身份和公告/依赖版本关系均核对通过。

- 严格资料基线 `--strict --check-docx --check-prototype --check-archive` exit 0；权威源哈希、语义、链接、命名与追踪通过。未运行旧 main-only `--check-git`，不改脚本/合并 main。
- 密钥扫描 exit 0，594 个源文件通过；项目状态格式、两份新 JSON 格式检查、差异空白检查均 exit 0。JSON 检查显式取消 docs 忽略规则。
- 产品/执行代码、依赖声明和两锁与输入提交无差异；main/M2 标签对象、候选提交和 tree 未变；既有独立验收克隆仍干净。
- 本轮只更新 14 个资料/证据文件，不修改正式任务书、源资料清单或已接受 ADR。没有新增产品测试结果或远程 CI 结果；不把此前软件回归重新记为本轮实跑。

以上检查不能将安全待决或未运行探针改成通过；D02 不签署准入，M2 未正式收口，M3 S0 未冻结。

观察解析进度时一次只读进程查询被沙箱拒绝（`ps: operation not permitted`）；没有扩大权限重查，直接使用已有执行回执获取最终 exit 0。该辅助查询限制与依赖解析/安全判定分别记录。
