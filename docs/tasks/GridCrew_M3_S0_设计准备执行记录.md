# GridCrew M3 S0 设计准备执行记录

日期：2026-10-02；状态：设计准备交付与文档验证完成；S0未正式冻结，M3未通过验收。

## 1. 授权、输入与范围

用户明确允许S0设计准备先行并要求开始执行M3任务书；后续委托国内模型/OpenAI兼容或火山模型规划。已按仓库顺序读取根AGENTS、docs/相关索引、M3任务书/阶段标准、架构/相关ADR、M2设计/独立验收、必要产品原Word与V3.1说明，再核对现有代码。

输入HEAD `0895be60943ec3435a8d15bc82a586033eaba6ae`，初始工作区干净、无remote。M2候选peel为`f760b29495c85ced3139e5da41c81c38d8ba1738`，tree为`7ecba391d9878e6c61de931a25b52877fa3f0289`，没有移动标签。初始HEAD对候选的实现/测试/迁移/脚本/部署/锁文件差异为空；它仅是参考输入，不是已正式验收基线。

## 2. 修改文件与交付

- 新增 [M3实施计划](GridCrew_M3_实施计划.md)和本记录；阶段/24门禁/独立交接/当前停点均可跨会话追踪。
- 新增架构目录的 [架构](../architecture/M3_ARCHITECTURE_DESIGN.md)、[数据](../architecture/M3_DATA_MODEL.md)、[API权限](../architecture/M3_API_PERMISSION_MATRIX.md)、[运行契约](../architecture/M3_RUNTIME_CONTRACTS.md)、[国内模型/费用](../architecture/M3_MODEL_POLICY_PLAN.md)、[评测](../architecture/M3_EVALUATION_DESIGN.md)和[60案例规格](../architecture/M3_EVALUATION_CASE_PLAN.json)。字段和路径是提案，不是已实现API或业务结果。
- 更新M3两份任务书至V1.1，保留V1.0编制历史，明确仅设计准备进入时点前移；24正式门禁、M2独立状态和S8另行授权不变。
- 同步README、PROJECT_STATUS、docs/任务/架构/证据索引、OPEN_QUESTIONS与SOURCE_MANIFEST状态/任务书版本及SHA，源产品/原型和Accepted ADR不修改。

## 3. 实际核对、失败与验证

锁定解释器实测Python3.13.14；uv0.12.16、Node24.18.0；读取uv.lock确认httpx0.28.1/Pydantic2.13.5/Temporal1.30.0/SQLAlchemy2.0.54/FastAPI0.140.13，LangGraph不在现有锁中。未修改两锁文件。

首次元数据小探针用了系统`python3`，因该解释器无tomllib产生ModuleNotFoundError；不算锁文件核对通过。随后改用已有`.venv/bin/python`（3.13.14）成功核对。首次组合读取命令后续读取仍成功，不能用整体shell退出0掩盖该Python子探针失败；本记录保留其真实原因。没有安装新依赖或执行收费请求。

官方资料核对：LangGraph1.2.12为候选，仅Python版本要求/MIT/直接依赖/包SHA元数据，不是传递依赖解算或运行通过；百炼主/低成本候选、兼容端点和价格已读取；火山兼容端点及Seed2.1Pro服务可用文档已核对，模型列表/价格全文读取返回JavaScript页面，一次旧入口超时。完整价格/实际接入点未确认，保持pending，没有借第三方报价冻结。

最终有效检查已完成，退出0；失败尝试另行保留；最终回执和每条命令/UTC起止时间/log SHA见[S0机器引用](evidence/m3_s0_preparation_references.json)。这些是文档/现有架构回归证据，不是M3运行门禁。

| 验证                                                                                                     | 实际结果                                                                                                | 范围                                                                                                     |
| -------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------- |
| `scripts/verify_project_baseline.py --strict --check-git --check-docx --check-prototype --check-archive` | 通过                                                                                                    | 源清单SHA、任务权威/语义/链接/命名/敏感文件/需求追踪/Word/原型/归档                                      |
| `scripts/security_scan.py`                                                                               | 初次564源文件通过；新增机器引用后565源文件通过                                                          | 受版本控制及候选文档，无密钥                                                                             |
| `pytest tests/architecture -q`                                                                           | 28 passed，0skip，0unexpected                                                                           | 现有导入/工作区/Compose/CI/前端边界；没有新增业务测试                                                    |
| 临时S0结构/不变量检查                                                                                    | 60唯一案例，3×20、各10正常/10强制切片；110唯一新增方法/路径，四Registry各10；24正式验收行与V1.0完全一致 | 全部案例not_run且无实际Fixture/评分；产品/实现/原锁/M2报告/候选tag/tree不变                              |
| 锁定Prettier显式检查本轮文档/JSON，`git diff --check`                                                    | 通过；最终收口命令/日志已登记                                                                           | docs 通常被默认 ignore，本轮显式覆盖检查；SOURCE_MANIFEST 保留原机器可读路径格式，单独由严格资料基线验证 |

首次临时结构检查虽通过，Python对正则字符串的\d发出SyntaxWarning；已改为raw string，保留首次日志并以单独final日志复核，不覆盖原记录。没有把告警记作失败或声称首次无告警。

原日志/检查脚本保存在仓库外私有目录`/private/tmp/gridcrew-m3-s0-prep-20261002-rlb367v6`，SHA用于复核，不是安装环境/备份介质。日志引用与最终文档SHA清单登记在机器引用中；未来修改设计需更新对应验证，不沿用本轮结果给业务代码签名。

第二次严格资料基线检查（baseline-final）退出1：显式Prettier格式化SOURCE_MANIFEST把裸文件路径中的下划线转成Markdown强调/转义，共23条路径被识别为不存在。真实源文件未修改。已从输入HEAD恢复原清单路径与非M3行，再仅更新获授权M3段落/两行V1.1与字节SHA；不修改验证器。SOURCE_MANIFEST不再交由Prettier改写，按其原有机器可读格式由严格基线单独验证；本次失败日志保留，并以baseline-repair单独记录修复后结果。

## 4. 遗留问题与下一步

M2-13/20仍未通过，M2未收口；D01凭据/实际双目标/外发/费用批准与火山完整价格尚缺；D02传递锁/许可证/兼容探针未跑；D04真实Fixture/Dataset/Suite与性能/费用未冻结。D03按任务书准备最小上下文/禁跨任务长期写入，不替客户决定保留或向量架构。

本轮无业务代码、迁移、运行配置、对象创建、模型调用或测试服务变更，无新运行环境/收费/容器清理；没有派发实施/独立代理，不重试原受限M2验收。远程CI未运行，无remote。所有60案例not_run，不以规格/LLM文本冒充真实Agent、Skill、Connector或发布完成。

下一步补齐M2正式收口与D条件，以真实最终提交重新核对本设计并签署S0冻结，之后按实施计划进入S1。先行准备交付结束即停在此门禁，不自动进入S1、S8、M4、生产部署或客户系统操作。
