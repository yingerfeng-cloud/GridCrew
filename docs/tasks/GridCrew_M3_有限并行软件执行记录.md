# GridCrew M3 有限并行软件执行记录

授权日期：2026-10-04；交付日期：2026-10-05。性质：已批准的局部软件实现与验证，不是 M2/M3 独立验收报告。

## 1. 结论与授权边界

用户对[推进单有限并行方案](GridCrew_M2_收口推进单.md#项目有限并行方案已批准)明确回复“同意”。三类软件已依次交付：纯装配契约、Gateway 接口/结构化校验、合成评测准备/评分。M3 正式任务书与阶段标准 V1.2、实施计划 V0.2 已同步具体例外；20/24 项最终标准未改变。

分支 `codex/m3-limited-parallel-20261004`，起点 `b7688ca66e45bab30940a2e53b13479adc6487a6`；交付提交为引入本记录及下列软件的提交，可用 `git log --oneline -- docs/tasks/GridCrew_M3_有限并行软件执行记录.md` 定位。未合入 main、未推送或创建 PR。起点已有推进单/任务索引改动来自本会话，保留纳入本次交付。

本次没有新增 HTTP 路由/CRUD、迁移/持久化、IAM/Schedule 变更、Worker 注册、真实模型/外部工具调用、运行评测、员工发布/激活或生产部署。没有新包/新依赖，没有实现第二套 Release 或执行状态机。原产品源、架构基线及 Accepted ADR 不改；这次例外只调整开发进入时点，不是架构变更。

## 2. 实际软件与修改文件

| 交付 | 文件与实际行为 | 未实现/不作的保证 |
| --- | --- | --- |
| 纯装配 | `gridcrew_domain/assembly.py`：不可变范围/版本/依赖与草稿修订、严格版本/CAS、确定性摘要；`gridcrew_contracts/assembly.py`：Pydantic 同边界和 Schema 描述/摘要；`gridcrew_application/assembly.py`：契约到纯领域转换 | 只检查描述与形状，不证明 UUID 存在、范围授权、完整闭包合法；不保存/发布或替换 EmployeeRelease |
| Gateway | `gridcrew_contracts/gateways.py`：固定引用的模型/工具请求、结果/失败/unknown、Token 用量和 actual/estimated/unknown 费用、取消迟到事实；`gridcrew_application/gateways.py`：ModelGateway/ToolGateway Protocol 与结构化响应校验；`gridcrew_contracts/json_values.py`：有界 JSON 解码 | 不解析真实身份/审批/策略，不发请求，不实现预算账本、重试、语义决策或 Task 生命周期；描述性审批引用不等于授权 |
| 合成评测 | `gridcrew_contracts/evaluation.py`：材料、来源字节/事实/引用/60例覆盖一致性；`gridcrew_application/evaluation_preparation.py`：可重复编译；`gridcrew_application/evaluation.py`：确定性评分；[合成数据](../../tests/fixtures/m3_parallel/synthetic_dataset.json) | 本地软件准备，不是运行 DatasetVersion、真实 HTTP/模型回执或评测通过结果 |

源码位于既有 `packages/py/{domain,contracts,application}/src/`。domain 仅标准库，contracts 不依赖 domain，application 使用其已声明依赖。公开 API 的 OpenAPI/TypeScript 不新增第二套类型。

测试文件：

- `packages/py/domain/tests/test_m3_assembly.py`
- `packages/py/contracts/tests/test_m3_gateway_contracts.py`
- `packages/py/application/tests/test_m3_assembly_contracts.py`
- `packages/py/application/tests/test_m3_structured_output.py`
- `packages/py/application/tests/test_m3_evaluation_preparation.py`

治理文件：README、PROJECT_STATUS、docs/index、tasks/index、architecture/index、M2 推进单、M3 任务书/阶段标准/实施计划/本记录、R1 总纲、M3 架构/运行契约/评测准备说明及 SOURCE_MANIFEST。M3 两份任务书的当前字节大小/SHA 更新，不改历史批准范围或任何 M2 验收材料。

## 3. 确定性与反例

装配：保留 tenant/组织/空间语义、版本/摘要/Schema、Registry binding 与实现摘要；拒绝 nil UUID、无组织的空间、布尔/字符串版本、重复依赖、租户描述冲突、半组 Schema 摘要及过期草稿修订。摘要对依赖排序稳定；草稿正文与版本修改使摘要改变。

Gateway：明确未知不是零；使用有限非负 Decimal，不用浮点估算伪称实际费用。完成回执要求真实描述字段、有效响应引用/结构化校验和时间顺序；未知结果不能形成已验证决策。工具写请求必须描述审批引用和摘要，但仍需要未来服务端真实再授权。

结构化校验：拒绝重复 JSON key、NaN/无限数、非法 Unicode、超字节/深度/节点、非对象根、额外字段和类型强转；固定 Pydantic 契约的 Schema 摘要与响应原始字节 SHA 可核对。错误只暴露原因码，不输出供应商正文。当前仅格式/类型校验，不把它冒充完整 AgentDecision 语义/权限校验。

评测材料：原 `M3_EVALUATION_CASE_PLAN.json` 字节不改，60 ID/目标/切片/动作/断言均保留。20 份本地合成原件使用实际 UTF-8 字节计算长度/SHA；事实由固定解析定位和真实数组计数计算，版本引用必须解析至对应原件。单记录、Unicode、空白差异、4096 字节准备上限、固定历史 v1、合法空集合分别有断言；4096 不是批准的运行上限。审批样本摘要由合成 subject 原件计算，明确 `synthetic_not_an_authorization`。

材料状态 `software_preparation_not_frozen_not_run`；真实 fixture 与 EvaluationRun 引用为空，所有案例 `not_run`。评分软件的 oracle 输入明确标为 `software_test_sample`，报告为 `software_test_scoring_not_live_acceptance`。每岗位正常路由 9/10 可满足准备阈值，8/10 不满足；事实/引用/契约/边界/硬切片一例失败即失败，不能平均掉。拒绝篡改原件/SHA/事实、错版本、布尔代数字、重复或漏案例/观察值、伪运行状态等。

## 4. 实际验证与失败记录

全部命令使用仓库现有 Python 3.13.14；前端使用本机已安装的锁定 Node 24.18.0/pnpm 11.17.0，不下载/升级依赖。默认 PATH 的 Node 24.19.0/pnpm 11.19.0 仅查询版本，没有用于前端验证。

| 验证 | 实际结果 |
| --- | --- |
| 上述五文件 pytest | 98 passed，exit 0（0.31s）；无模型/工具/服务调用 |
| 明确排除运行用例的软件回归 | 718 passed、119 deselected、1 上游弃用警告，exit 0（11.89s） |
| 全仓 Ruff lint / format | exit 0；432 文件格式一致 |
| 全仓 mypy | exit 0；330 source files |
| 密钥扫描 | exit 0；初次581、交付记录加入后582 source files |
| 许可证检查 | exit 0；380 Node / 69 Python packages |
| 锁定工具下 `pnpm check` | exit 0；生成 OpenAPI/TS 无漂移，格式/lint/typecheck、19项TS/前端测试及构建通过 |
| 严格资料基线（不含 main-only Git 检查） | `--strict --check-docx --check-prototype --check-archive` exit 0；源哈希/权威/语义/链接/命名/追踪通过 |
| `git diff --check` | exit 0；分支/候选/独立介质和受保护文件差异另行只读核对 |

材料当前字节 SHA-256：`synthetic_dataset.json` 为 `3e9535e9ba90c441078b6b7a6d62dc49b28e09640938f3e624887b0cd832e54e`；原规格仍为 `80bd92d40ae0525cb466efca3d50269a7b9a1d92475ca6712b28389aa4b4313d`。格式化后重新编译/读取的31项评测软件测试通过（0.23s），保存材料与编译器一致。

软件回归命令：

```bash
.venv/bin/python -m pytest -m 'not integration and not e2e' \
  --ignore=packages/py/temporal_workflows/tests/test_approval_workflow.py \
  --ignore=packages/py/temporal_workflows/tests/test_m2_sdk_capabilities.py \
  --ignore=packages/py/temporal_workflows/tests/test_smoke_workflow.py -q --tb=short
```

三份忽略文件共有 4 项用例，本次不启动其 Temporal SDK 时间跳跃测试服务。119 项 integration/e2e 按标记排除。本机回环测试以明确权限升级运行，只启动既有软件测试的本机服务/测试替身，不运行 Docker/M2 独立权限验收。不能称完整工程 `gridcrew.py check` 或真实全流程通过。

如实保留的失败/修正：

1. 新增严格版本反例发现 `Literal[1]` 接受 `true`；首轮该组 1 failed / 19 passed。已用 strict int 且上下界为 1，最终 98 项包含该回归。
2. 初次新增文件 Ruff 的导入/常量赋值/行长和全角标点检查失败，经机械格式/导入修正及代码调整后全仓通过。mypy 曾拒绝 JSON union 的数组展开与 `len`，改为显式局部列表与类型缩窄后通过。
3. 发布合成材料前逐例对照原目标，修正文件 N06—N10 的单记录/上限/历史版本/差异/空集合选择；原规格未改，保存数据和编译器相等测试通过。
4. 首次宽泛非集成 pytest 未预先排除 SDK 服务测试，结果 19 failed / 703 passed / 119 deselected（15.78s）：16 项受默认沙箱回环绑定拒绝，3 项 SDK 服务准备/启动受环境限制。未成功完成这些 SDK 执行，也未将失败记为通过。随后明确排除上述三文件，并仅为本机回环软件验证获准升级权限，所得 718 项结果不覆盖被排除用例。
5. 严格基线加 `--check-git` 的原命令 exit 1，唯一错误为旧 M-1C 脚本强制 branch=main。当前用户批准隔离分支，因此保持分支/原脚本不动；单独资料基线通过，但没有把原带 Git 门禁的失败命令改记为通过。未合并 main 凑绿色。

集成、Playwright、真实双模型、费用结算、M2 独立补证、新克隆/空卷、运行恢复、发布、远程 CI 均未运行；没有 Git remote。既有上游 `BlockingPortal` 弃用警告和前端948.76kB拆包建议仍在，不为本次修改扩大依赖升级。

## 5. 基线保护、遗留和下一步

冻结标签对象 `6076b24ff7107c355eba0ee7f6875d02c1e8dcaa`，候选 commit `f760b29495c85ced3139e5da41c81c38d8ba1738`，tree `7ecba391d9878e6c61de931a25b52877fa3f0289` 均只读复核不变。原独立 checkout `/private/tmp/gridcrew-m2-s8-20261001-4ylZs9/candidate` 工作区干净。main 仍为起点，旧 apps/workers/migrations/infra/scripts、两锁、各包 pyproject、生成 TS、原案例规格、架构基线/ADR 相对起点无差异。

本次没有创建/清理 Docker 资源，也未盘点当前 Docker 全局资源，不能将历史资源不变记录冒充本次实时证明。未重试历史受平台安全限制的权限审查，未换模型/代理或发布支持消息。

M2 仍缺 M2-13 逐路径证据及 M2-20 独立终局判断；计划创建范围疑点仍非证实漏洞。M3 的 M2 收口、S0 正式冻结、D01 实际模型/外发/费用、D02 依赖实证、D04 正式评测条件未补齐。有限范围至此交付，不继续接入或发布。

下一步先补齐原正式条件；接入前对照实际 M2 收口版本核对这些纯契约，再在正式阶段落实持久化/授权、真实适配器与评测/发布。不用 98/718 项软件通过替代 S1/S3/S5 整阶段或 M3-01—24。
