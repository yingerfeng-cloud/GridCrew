# GridCrew 命令

统一入口为 `python scripts/gridcrew.py <command>`：

| 命令 | 作用 |
|---|---|
| `doctor` | 只读检查本机工具，不自动安装全局依赖 |
| `bootstrap` | 严格按 pnpm/uv 锁文件安装工作区 |
| `up` | 构建、启动并等待完整本地栈健康 |
| `down` | 停止本地栈，默认保留数据卷 |
| `status` | 查看完整本地栈状态 |
| `migrate` | 将 GridCrew 数据库升级到 Alembic head |
| `smoke` | 经 HTTP API 执行真实 Temporal 平台烟雾链路 |
| `test` | 执行前端与非集成 Python 测试 |
| `security` | 执行 Secret 与许可证门禁 |
| `check` | 执行完整静态、单元、架构、契约与基线门禁 |
| `verify-m1` | 在专属 `gridcrew-m1-*` Compose 项目上执行禁止 skip 的 M1 全量验收与隔离恢复 |
| `verify-m2` | S7 统一实施验证：私有源码快照→新克隆/锁定安装→M0/M1/M2与三类恢复、恢复后浏览器→精确资源清理；2026-10-01完整实跑已通过，见M2执行报告；不执行S8/M3 |

专项命令：

```bash
pnpm contracts:generate   # 从 FastAPI OpenAPI 重新生成 TypeScript Contracts
pnpm contracts:check      # 只读检查 OpenAPI/TS 漂移
pnpm test:e2e             # 对真实健康页执行 Playwright
uv run pytest -m integration
python scripts/verify_worker_recovery.py
```

`smoke` 和 Worker 恢复会从 `GRIDCREW_ENV_FILE` 获取本地 Keycloak 服务客户端凭据，换取真实服务身份 Token；不会退回匿名诊断。`verify-m1` 还要求环境文件无 `change-me`，并拒绝默认 `gridcrew` 项目名，完整准备流程见[测试指南](TESTING.md)。

命令不修改全局工具，不拼接未经校验的 Shell 字符串，并将下游错误码原样返回。

`verify-m2` 不要求提前提交未通过门禁的 S7：它只在新建私有仓库中提交工作区快照，再从该确切提交克隆并安装。原工作区 HEAD/索引不改；私有验证提交不是 S7 阶段提交或冻结候选。入口拒绝缺少必需测试/浏览器、skip、意外结果和资源残留。成功后生成机器回执与可读报告；失败保留专属资源/私有介质，不自动重试或清理历史栈。S7 阶段提交及候选冻结仍须由全部实证和源码一致性确认支持，S8/M3 不在此入口执行。

`verify-m2 --resume-owned-attempt <仓库外私有原回执目录>` 仅接续统一入口的特定前置构建超时：仍重新快照、新克隆、frozen安装及完整检查；核对原失败命令/日志、迁移/Compose/锁文件不变、严格7服务健康及完整资源归属，并实际只读确认全部业务表、Workflow与Schedule为空。复用原配置，不重新初始化身份；最终资源基线沿用原创建前快照。任一检查失败即停止，不切换项目、不接受部分业务运行、不以原失败当通过。没有此显式参数时保持新建专属空源行为。

工程门禁前单独运行锁定SDK的官方时间跳跃测试服务准备：在本次新克隆内下载兼容二进制，实际启动/RPC/关闭并记录SHA；120秒准备期限、不自动重试、不借开发机服务缓存、不替代生产Temporal或跳过测试。下载失败属于明确的依赖前置失败，不能记作业务用例通过。

M3 完整 Python 软件选择可使用 `python scripts/m3_s7_python_shards.py --output <全新私有目录> --shards 4`。它覆盖 pytest 注册的 apps、workers、packages/py 和 tests；四进程按模块分配，保留各自独立收集和原始逐例报告，任一失败／跳过／缺项均不产生全量成功报告。`scripts/m3_s7_python_gate.py` 的原同进程入口仍可用。该命令不代表真实模型、浏览器、空卷 M0—M3 统一 S7 或独立 S8 通过。
