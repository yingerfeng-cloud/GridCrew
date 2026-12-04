# M3 S5 本机监控接收与运行包修复

日期：2026-10-24；起点 `e78d6f918c2cf4b2d7892f9685278ae85012ad16`，分支 `codex/m3-limited-parallel-20261004`。承接[原专用运行包](GridCrew_M3_S5_原专用运行包与启动接续记录.md)。本轮修复真实启动接线，未增加费用功能；[原最小执行方案](GridCrew_M3_真实验收最小执行方案.md)及 ADR-014 仍待确认。

## 问题和修改文件

上一轮运行包仍沿用默认 OTLP 4317、指标查询 8889 端口，而原七项基础服务中没有对应接收服务；角色服务名也不在现有脱敏允许值内。直接运行会造成采集失败或错误读取其他本机服务。此次更正这部分已准备的启动行为。

- `scripts/m3_local_otlp.py`、`packages/py/observability/src/gridcrew_observability/export_binding.py`：默认关闭、明确角色内的独立本机接收进程与受控绑定；保留实际收到的 OTLP protobuf 原字节及校验值。
- `packages/py/observability/src/gridcrew_observability/runtime.py`：沿真实 SDK 及原 Trace／指标脱敏导出器，使用自有接收端、私有 nonce 和禁用代理的 gRPC 通道；在配置时启用完整采样。
- `packages/py/config/src/gridcrew_config/settings.py`、`packages/py/observability/src/gridcrew_observability/prometheus.py`：允许指标查询源为空；此时诊断返回不可用，连接前停止。
- `scripts/m3_reference_runtime_package.py`、`scripts/run_m3_reference_runtime.py`：固定接收配置、恢复原服务名、在原角色运行前绑定并在退出后记录实际接收进程结果。
- `tests/test_m3_local_otlp.py`、`tests/test_m3_reference_runtime_package.py`：13 项新增用例及原角色配置断言。

更新[运行手册](../runbooks/M3_MINIMUM_RUNTIME_PACKAGE.md)、索引及[机器证据](evidence/m3_s5_local_otlp_runtime_20261024.json)。未新增依赖，`uv.lock` 与起点逐字节一致。

## 接收和退出边界

接收端仅绑定 `127.0.0.1` 的系统分配端口，通过实际子进程句柄、父子 PID 和实例回执确认归属。nonce 仅经私有管道传入，不进入参数、环境或输出；子进程环境不继承模型和业务凭据。采用原 SDK 与原脱敏导出器，不通过关闭 SDK 或丢弃指标制造成功。

原件目录为 0700，接收字节和索引为 0600。单批 4 MiB、总计 512 MiB／4096 批；超过限制明确失败，已接收原件保留。终端停止时，接收子进程处于独立进程组，业务导出器先退出，父上下文随后停止并等待自己创建的实际子进程，不信任旧 PID 文件。

原环境尚未登记 Prometheus 查询来源，因此新准备配置不查询默认 8889；实际 API 方法返回 `503 GC-OBSERVABILITY-UNAVAILABLE`。原始 OTLP 指标仍接收保存。这不免除最终指标查询、完整进程输出及 S6 可观测性／隐私验收。

## 验证

最终源码 `310b4e64de721a8d5866ad429f1133f59e673c290bd5affc1787864324a18ab0` 的 **235 项唯一相关用例通过，含新增 13 项；0 failed／0 skipped／0 unexpected**：17 项实际 SDK／临时本机协议与组合检查、158 项配置／脱敏回归、60 项运行包／Worker 检查。最后一组排除的一个组合用例由第一组明确执行，三组没有重复或漏计。

四个临时自有接收进程真实启动、验证并退出；另外两个配额用例在测试进程内执行。覆盖实际 protobuf 解码、原字节 SHA、脱敏、服务／Task 关联、代理及环境头干扰、未授权 RPC 拒绝、SDK 禁用拒绝、异常清理及默认关闭。组合检查使用真实角色驱动／接收端／SDK，基础环境观察和业务 Worker 为明确测试替身，不是原服务运行证明。

首次测试为 12 通过／3 失败，原因是沙箱拒绝本机 gRPC 端口绑定；失败原件保留。按临时合成接收端范围通过工具审批后执行；首次类型检查发现两处测试夹具类型错误并修复。早期通过及后续进程组修正前结果分别保留，不加入最终 235 项。

同源类型检查 1549 源文件、Ruff、1991 文件格式、OpenAPI／TypeScript 重现、2567 源文件密钥扫描、20 份 S0 冻结源及严格资料／原型／归档基线通过。首次资料核验在机器证据生成前扫描，因新增证据链接尚不存在而失败；生成证据后复验，首轮失败保留。完整来源和各实际结束回执见机器证据。

## 具体包与剩余验收

新包为 `.tools/m3-local-otlp-20261024/prepared-final/runtime/plan.json`，SHA `df33ac380692f88bfb1f7c9c33c75a5900a523ed9ae587c650b9889ad8714a5b`；旧包及早期尝试原件保留，旧源码包不用于本次启动。原资源摘要 `a834a520cda9437130c4fe0607b6b906d9b84c1a7591fd98b6cdead0b4214c97` 保持，仍是历史来源绑定，不是当前盘点。

本轮只运行临时合成接收测试；未联系原服务或数据库、未运行 Docker、未读写实际 `.env.m3`、未启动原 API／Worker／前端，0 真实模型发送。0054 未应用；身份、唯一资金池、原 2 元占款及原 500／100／30／1 元上限保持。

M3 仍在 S5 实施，真实 S3—S7 未通过。后续按原最小方案完成原资源／存储核验、迁移、真实主备与员工闭环、完整三轮、浏览器／恢复及全量候选冻结；不再增加账单前置或以离线准备替代实际验收。原确认尚待回复，不重复拆分提问；S8 仍另行授权。
