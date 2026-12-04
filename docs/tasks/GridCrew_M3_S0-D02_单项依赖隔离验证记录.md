# GridCrew M3 S0-D02 单项依赖隔离验证记录

日期：2026-10-05（Asia/Shanghai）。性质：获批的隔离依赖准备，不是业务执行或独立验收报告。

结果：隔离解析、安装和有限运行兼容验证通过；**许可证门禁失败，正式准入暂停**。未修改正式锁或业务代码。

## 1. 授权、范围与当前结果

用户对“仅在隔离副本验证 WebSocket 单项调整，保留其余 70 个版本、不改正式锁”明确回复“允许”。输入提交 `d377b2263553dd0f7e267d519a023c3be66a7135`，初始工作区干净，沿用 `codex/m3-limited-parallel-20261004`。此次包括公开元数据、完整哈希解析、临时安装、许可证、有界合成图与现有 uvicorn 传输兼容验证；不包含正式依赖采用或业务实现。

主候选：**LangGraph 1.2.12 / SDK 0.4.5 / WebSocket 16.1.1**。macOS ARM64 与 Linux ARM64 的 Python 3.13.14 完整解析均 exit 0，共 91 包；原 71 条 registry 基线中仅 WebSocket 17.1 → 16.1.1，其余 70 个精确版本逐项保持。两平台回执字节相同，不将跨平台解析解释为 Linux 安装/运行成功。

安装与运行结果见第3节，命令/实际exit及最终输出见[机器引用](evidence/m3_d02_ws1611_references.json)。现有许可证门禁拒绝两个新表达式，不能把兼容通过写成完整准入通过。正式 `uv.lock`、前端锁、包声明和执行代码未改；D02 不签正式准入、S0 不签冻结，M2 仍未正式验收。

## 2. 精确选择、元数据与公开公告

[SDK 0.4.5 官方元数据](https://pypi.org/pypi/langgraph-sdk/0.4.5/json)要求 `websockets>=14,<17`。先按 16.0 做探索解析，exit 0，仅保留临时原件，不安装或采用；读完[官方当前变更记录](https://websockets.readthedocs.io/en/stable/project/changelog.html)后，将验证对象细化为 16.1.1：16.1 增加跨源重定向剥离认证/Cookie 等加固，16.1.1修正16.1的非ASCII兼容回退。官方发布索引确认16.1.1为未撤回的最新稳定16.x；这不是“全局最新”，索引最新为17.2。

[WebSocket 16.1.1 元数据](https://pypi.org/pypi/websockets/16.1.1/json)：Python≥3.10、BSD-3-Clause、无直接依赖、非yanked；cp313 macOS ARM64 wheel SHA `cd2ca96a082a36964aca83e992f72abeb61b7306c1a6cba4c7d06a7b93750cac`。LangGraph1.2.12和SDK0.4.5为MIT、非yanked。完整来源、原始元数据SHA与wheel摘要见[候选元数据](evidence/m3_d02_ws1611_candidate_metadata.json)。

另核对18个新增传递包的精确PyPI元数据，见[传递元数据](evidence/m3_d02_ws1611_transitive_metadata.json)。三个候选和18个传递版本的PyPI `vulnerabilities` 字段均为空，不能据此宣称无漏洞或完成全量漏洞审计。

已复核四条官方公告：SDK授权[GHSA-fvww-7h3r-vfhp](https://github.com/langchain-ai/langgraph/security/advisories/GHSA-fvww-7h3r-vfhp)修复下限0.4.4，SDK路径[GHSA-w39p-vh2g-g8g5](https://github.com/langchain-ai/langgraph/security/advisories/GHSA-w39p-vh2g-g8g5)修复下限0.3.15；Checkpoint JSON[GHSA-fjqc-hq36-qh5p](https://github.com/langchain-ai/langgraph/security/advisories/GHSA-fjqc-hq36-qh5p)修复下限4.1.1，BaseCache[GHSA-mhr3-j7m5-c7c9](https://github.com/langchain-ai/langgraph/security/advisories/GHSA-mhr3-j7m5-c7c9)修复下限4.0.0。此次SDK0.4.5/Checkpoint4.2.0高于相应修复下限；没有攻击测试或GridCrew漏洞可达性判定，旧SDK0.3.15仍不采纳。版本选择不改变Gateway/Temporal架构边界。

## 3. 隔离安装与运行验证

临时目录 `/private/tmp/gridcrew-m3-d02-ws16-yNNvYd`、独立缓存与新venv；使用既有Python3.13.14/uv0.12.16，不下载Python。解析同时将全部71精确版本作为输入和constraints；仅官方PyPI、20s网络timeout、0网络重试、only-binary、完整哈希。安装使用 `pip sync --require-hashes --only-binary :all:`，不执行sdist构建，不使用项目环境或修改其安装集合。

第一次冷缓存安装下载偏慢、未完成，主动中断实际exit130，不记成功或测试失败。将仓库已有官方wheel缓存和本次独立缓存复制到临时warm-cache（两次复制exit0），继续同一venv/输入/完整哈希安装；不修改原缓存或项目venv。此次允许warm-cache的准备验证不是新克隆冷启动或正式可重建验收，不能作相应门禁证据。

精确输入见[候选文件](evidence/m3_d02_ws1611_candidate.in)与[调整后71约束](evidence/m3_d02_ws1611_constraints.txt)；原约束材料保留不改。两平台完整回执统一保存为[隔离解析清单](evidence/m3_d02_ws1611_resolution_ISOLATED_NOT_ADOPTED.txt)，SHA `004243abd99aa14c30f4cf6ac956037b196595b9aa88f0b5c22890e24451c650`。它不是项目正式锁，不授权自动安装到正式环境。

| 实际验证 | 结果与边界 |
| --- | --- |
| warm-cache隔离安装 | exit0，解析器报告2m10s、安装127ms；实际安装91包，逐项与完整解析清单相等，其余70原版本保持 |
| uv pip check | exit0，91包依赖一致性通过；不执行企业业务 |
| 原许可证脚本 | **exit1**；检查380 Node / 91 Python，仅orjson3.12.0、ormsgpack1.12.2表达式未列入白名单 |
| StateGraph（asyncio/uvloop） | 两次exit0；线性1节点、循环实际4步后GraphRecursionError、取消传递至等待节点且后继执行0；tracing false，无持久checkpointer |
| uvicorn传输（两种循环×两种协议） | 4个合成协议组合通过，两次exit0；HTTP200、文本/二进制回显、ping/pong/正常关闭，自建服务器已关闭 |
| 既有M3纯软件五文件 | exit0，98 passed（0.32s）；无skip；禁用自动pytest插件，仅显式asyncio插件，无集成/真实评测 |

许可证报告[完整原件](evidence/m3_d02_ws1611_license_report.json)保留：orjson为 `MPL-2.0 AND (Apache-2.0 OR MIT)`，ormsgpack为 `Apache-2.0 OR MIT`。官方精确元数据与安装METADATA一致，wheel分别包含MPL/Apache/MIT及Apache/MIT许可原件。现有门禁按表达式精确匹配；虽然其中单一许可家族或另一书写次序已有条目，不能替用户批准这两个组合、忽略MPL条件或静默扩白名单。此失败是准入待决，不等于产品漏洞或许可证必然不可接受；没有开展法律结论/分发影响审查，也不回退其他新包版本绕过门禁。

[有界探针源码](evidence/m3_d02_ws1611_runtime_probe.py)只是依赖实验：StateGraph无checkpointer、无模型/工具、LangSmith tracing关闭；线性节点、自循环4步上限、取消到达节点且不执行后继。传输仅127.0.0.1临时端口的合成ASGI echo，不是GridCrew API/IAM验证；检查HTTP、文本/二进制、ping/pong与关闭，使用既有uvicorn0.35.0的auto及sansio协议。分别用asyncio/uvloop验证，每次总窗30s、局部等待5s。进程不继承凭据/代理；Python socket和审计钩子拒绝非回环连接，不能冒充OS级网络隔离保证。

asyncio传输观察到4条回环连接；uvloop底层I/O未进入Python钩子，计数0不能解释成没有网络I/O。图的Python观察为0且tracing断言false，只说明本探针边界，不保证未来任意库/业务都不能外发。传输捕获三条上游弃用警告：legacy、WebSocketServerProtocol及ws_handler第二参数；不扩大范围升级uvicorn。

软件测试仅读取既有domain/contracts/application源码与合成fixture，未安装项目workspace包；精确命令见机器引用。未重跑718项软件回归或完整工程门禁，不将历史通过记成本轮结果。

## 4. 失败与辅助限制

此前DNS/无解及旧SDK风险材料不覆盖，见[首轮记录](GridCrew_M3_S0-D02_隔离依赖验证记录.md)和[兼容调查](GridCrew_M3_S0-D02_兼容候选调查记录.md)。

本轮一次传递元数据查询实际exit0，但工具截断了过大的wheel输出，使JSON读取失败；不据截断输出签核。缩减为cp313相关/通用wheel后重新只读查询同一组，exit0，18条精确材料完整保存。临时探针首次Ruff检查exit1，导入/长行等格式问题经机械格式及导入调整后复核，不修改产品代码。

首次默认沙箱传输探针实际exit1，停在127.0.0.1端口bind（Operation not permitted），尚未创建服务。经工具明确批准仅合成回环进程后，两循环传输通过；该审批不是M2权限审查绕过。冷缓存exit130与许可证exit1均保留，不改记成功。另一次只读进程查询受到沙箱拒绝，没有提升权限重查，后续直接获取原安装执行回执。

只读搜索曾因不存在的conftest/文档猜测路径exit1/2，随后用文件清单定位纠正；资料同步有一次局部文本匹配失败，改为精确全行定位后完成。它们是辅助处理失败，不是产品体检结果。不以静态检查或后续合成成功覆盖上述原失败。

## 5. 保护状态、遗留和下一步

main仍为 `b7688ca66e45bab30940a2e53b13479adc6487a6`；M2标签对象 `6076b24ff7107c355eba0ee7f6875d02c1e8dcaa`、候选 `f760b29495c85ced3139e5da41c81c38d8ba1738`、tree `7ecba391d9878e6c61de931a25b52877fa3f0289` 不变。既有独立checkout只读核对干净；两锁SHA与原记录一致。没有修改正式任务书、源资料哈希清单、架构基线或Accepted ADR。

没有Temporal/Worker启动或注册、真实模型/工具请求、付费、业务迁移/API/发布/评测、Docker生命周期操作或M2权限补证；未盘点当前全局Docker资源，不将历史资源审计当本轮证明。没有换模型/代理或权限工具绕过M2限制，没有push/merge/PR；远程CI未运行。

下一步先获准开展两个许可证表达式的分发影响/准入审查，审查结论获批准后再决定是否调整门禁；**本轮不擅自修改白名单或正式锁**。若最终不能准入，再另行调查新包兼容候选，不使用已有风险的SDK0.3.15或盲降版本。正式采用仍需单独授权与依赖更新流程，核对Linux实际安装/运行、受影响工程/集成和执行兼容性，不能拿合成探针代替企业任务门禁。M2-13/20、M3 D01真实双目标/凭据/外发/费用、D04真实评测条件和S0正式冻结仍缺；当前不进入业务实现或发布。

## 6. 资料验证

证据联合校验exit0：91包解析/安装一致、71原约束仅一项变化、每个解析项都有完整SHA、7份材料SHA吻合；21个精确元数据身份、完整许可证报告及所有通过/失败回执相互一致。原项目venv仍WebSocket17.1且未安装LangGraph；没有用临时安装替换它。

- 严格资料基线 `--strict --check-docx --check-prototype --check-archive` exit0，权威源哈希、语义、链接、命名与追踪通过；不运行旧main-only Git门禁、不合并main凑通过。
- 密钥扫描exit0，603个源文件通过；四份新JSON及PROJECT_STATUS格式、探针Ruff lint/format、差异空白检查通过，JSON检查显式取消docs忽略规则。
- 产品/执行/测试/脚本/部署/声明/两锁、原案例、正式任务书、源清单和Accepted ADR相对输入提交无差异；main/M2对象/候选/tree不变，独立checkout干净。
- 只更新16份资料/证据：本报告、机器引用/输入/约束/哈希/元数据/许可证/探针，与项目状态、索引、实施计划及运行契约；兼容调查报告仅增后续交接说明，不重写其历史结果。

准备交付提交可用 `git log --oneline -- docs/tasks/GridCrew_M3_S0-D02_单项依赖隔离验证记录.md` 定位；提交不表示D02准入或S0冻结。温缓存/临时环境保留便于复核，所有本轮命令已终态、合成服务关闭，未清理或改变用户既有环境。不能用资料检查通过覆盖许可证门禁exit1。
