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

专项命令：

```bash
pnpm contracts:generate   # 从 FastAPI OpenAPI 重新生成 TypeScript Contracts
pnpm contracts:check      # 只读检查 OpenAPI/TS 漂移
pnpm test:e2e             # 对真实健康页执行 Playwright
uv run pytest -m integration
python scripts/verify_worker_recovery.py
```

命令不修改全局工具，不拼接未经校验的 Shell 字符串，并将下游错误码原样返回。
