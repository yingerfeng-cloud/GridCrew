# GridCrew M3 S0-D02 两项许可证准入记录

日期：2026-10-06（Asia/Shanghai）。性质：获批许可证表达式准入与门禁验证，不是正式依赖采用、客户分发验收或 M3 阶段通过。

## 1. 用户批准与范围

用户在只读审查后明确批准：

> 同意上述准入条件，允许修改这两项许可证门禁并验证；暂不修改正式依赖锁，不启动 M3 业务实现。

评估对象为既有隔离候选中的 ormsgpack 1.12.2 与 orjson 3.12.0。`scripts/license_gate.py` 只新增两个完整表达式；其余白名单、精确匹配、元数据优先级和报告格式保持不变。不引入 SPDX 解析器，不以字符串包含或单一许可家族放行其他组合。

批准不等于安装或采用上述依赖；未来其他包/版本仍须按[依赖更新流程](../development/DEPENDENCY_MANAGEMENT.md)独立核对。不修改 `uv.lock`、`pnpm-lock.yaml`、包声明、项目安装集合或业务代码，不启动模型/工具/Temporal/Worker、正式评测、员工发布或 Docker 资源操作。

## 2. 获批表达式及条件

- **ormsgpack 1.12.2：`Apache-2.0 OR MIT`。** 与既有 `MIT OR Apache-2.0` 的 OR 排列语义等价；采用 MIT 路径，交付保留版权和许可证声明。保留随包原始许可材料，不修改元数据。依据：[精确版本声明](https://raw.githubusercontent.com/ormsgpack/ormsgpack/1.12.2/pyproject.toml)、[SPDX 表达式规则](https://spdx.github.io/spdx-spec/v2.3/SPDX-license-expressions/)、[MIT 条款](https://opensource.org/license/mit)。
- **orjson 3.12.0：`MPL-2.0 AND (Apache-2.0 OR MIT)`。** MPL 条件不可省略；Apache/MIT 分支采用 MIT，不把整个表达式改记成 MIT。该版本自身源码含 MPL 标记，不只是分类字段。依据：[精确版本声明](https://raw.githubusercontent.com/ijl/orjson/3.12.0/pyproject.toml)、[源码标记](https://raw.githubusercontent.com/ijl/orjson/3.12.0/src/lib.rs)。

orjson 的有条件准入要求：

1. 保留原始许可证、版权和相关声明；优先使用未修改、精确锁定的发行包。
2. 向客户或其他外部主体交付镜像、安装包、wheel 或离线软件时，提供与交付版本对应的 MPL 覆盖源码（含修改）及获取说明，明确源码受 MPL 管辖；离线交付应附带可访问的源码材料，不能只留下不可达地址。
3. 修改 MPL 覆盖文件或将其代码复制入新文件时，重新核对覆盖范围，按 MPL 保留源码和许可权利；不得用客户协议限制接收者的这些权利。
4. 内部使用/纯服务端 SaaS 与向客户交付软件副本分别判断；不能因为客户部署是私有环境就按内部使用免除分发义务。独立、不含 MPL 代码的 GridCrew 文件不会仅因调用该库而自动变成 MPL 文件。

上述依据为 [MPL 2.0 条款](https://www.mozilla.org/en-US/MPL/2.0/)第 1、3 节及 [Mozilla FAQ](https://www.mozilla.org/en-US/MPL/2.0/FAQ/)第 5—11、17 问。这是工程合规记录，不替代具体客户交付前的法律确认。

## 3. 门禁与客户分发的区别

许可证门禁只检查安装集合的声明是否落在获批表达式集合中，**不会证明**许可证材料已打包、对应源码已提供、修改覆盖范围已核对或客户协议已合规。本轮未增加自动分发合规验证，也没有制作正式客户交付包；客户分发前必须逐项核对上述条件及其他随包组件声明。

既有[隔离验证记录](../tasks/GridCrew_M3_S0-D02_单项依赖隔离验证记录.md)和[失败原件](../tasks/evidence/m3_d02_ws1611_license_report.json)保持原始结果，旧门禁 exit 1 不回写为通过。本轮复验另存新产物和结果。

## 4. 本轮验证

输入 HEAD：`c0ff1cdbadaa91af55efcdc3eae4ad6ed8d8a23c`；分支 `codex/m3-limited-parallel-20261004`，开始时工作区干净。仅使用已有 Python 3.13.14、项目工具及此前隔离环境，不安装、更新或构建依赖。

| 验证 | 实际结果与范围 |
| --- | --- |
| 新增许可证测试及既有安全/工作空间定向回归 | 39 passed，exit 0，0 skip；其中新增许可证用例 33 项，原用例 6 项 |
| Ruff lint/format | exit 0；本次两个 Python 文件通过 |
| mypy strict | 最终 exit 0；本次两个 Python 文件通过 |
| 项目现有安装环境许可证门禁 | exit 0；380 Node / 69 Python；新报告 `artifacts/licenses/m3-s0-d02-current-license-approved.json` |
| 既有隔离候选环境许可证门禁 | exit 0；380 Node / 91 Python；新报告 `artifacts/licenses/m3-s0-d02-isolated-license-approved.json` |
| 隔离清单/许可表达式原样核对 | 新报告与旧失败报告字节相同，91 包及两项真实版本/完整表达式未改；只改变批准判定，不改报告事实 |
| 密钥扫描与严格资料基线 | exit 0；605 个源文件扫描；源资料哈希、权威、语义、链接、命名及追踪通过 |
| 受保护边界与差异检查 | 两锁/包声明/业务源码/旧证据/任务书/源清单/架构基线/Accepted ADR 相对输入无差异；`git diff --check` 通过 |

测试命令：

```bash
env PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 \
  .venv/bin/python -m pytest -p pytest_asyncio.plugin -p no:cacheprovider \
  tests/security/test_license_gate.py tests/security/test_security_scan.py \
  tests/architecture/test_python_workspace.py -q --tb=short
```

新测试覆盖：原白名单仅增加两个字符串；声明优先于较宽松的 License/Classifier 回退；AND/OR 原样入报告；Node/Python 两类清单的正向与拒绝；GPL/AGPL、未知声明、含额外未批准项和不同组合均拒绝；已批准包与未知包混合时整批门禁仍失败。测试夹具不是安装清单或正式依赖采用证据。

两个真实门禁分别使用 `.venv/bin/python` 与 `/private/tmp/gridcrew-m3-d02-ws16-yNNvYd/.venv/bin/python` 执行 `scripts/license_gate.py --output <上述新报告路径>`；以 `env -i PATH=/usr/bin:/bin PYTHONDONTWRITEBYTECODE=1` 清空继承环境。仅枚举安装元数据及现有 `node_modules/.pnpm`，不导入候选库运行、不联网或启动服务。报告为忽略的构建产物，不提交；以下摘要可核对：

- 项目环境报告 SHA-256：`c8b2f06f50414fdba507206073f9e3379ecd00620bc4c35332feeb4887cfe5e6`。
- 隔离环境报告 SHA-256：`02f1f623978a84013c312c871650220520fde0935558d82bb0421ac3e3b8e2db`，与历史失败原件一致。
- 门禁脚本 SHA-256：`54a0c1b5b1146491bb4b95a60d4c854a1233a8ea46f7977ea4d4024d36388284`。
- 新测试 SHA-256：`690df42c6f60835cd4c87b84d3212a650a15908c07f0313b89c9c40b175eca10`。

真实失败保留：首轮 39 项测试已通过、两环境门禁 exit 0，但新测试的 mypy exit 1，有 3 处错误（PackageMetadata 协议不支持删除字段、两处空清单缺注解）。已在可变 Message 上构造分类字段并给清单显式类型；重新运行同一 39 项测试、Ruff 与 mypy 全部通过。没有产品运行失败或降低门禁。

正式 `uv.lock` SHA-256 保持 `f7540288cf2460b78d6a8291f7af149c6e4a661aa1e73df3aa08b990f49e3752`；`pnpm-lock.yaml` 保持 `dfcafc0290ac21dfa93225504fa72b5924ef97b219066556c01efd8144ce1663`。项目环境仍为 WebSocket 17.1、未安装 LangGraph；M2 标签对象、候选 commit/tree 与 main 均保持原值。不重跑历史 98 项软件测试、隔离图/传输、Linux 运行、业务集成、浏览器、恢复或远程 CI，不把其历史结果记成本轮结果；本轮不合并、推送或移动候选标签。

## 5. 停点

两项许可证准入只解除这两个表达式的拦截。D02 的正式采用、Linux 实际安装/运行及受影响工程/集成验证尚未完成；M2 正式收口、M3 D01 模型/费用与 D04 正式评测条件及 S0 冻结要求不变，不进入 M3 业务实现。
