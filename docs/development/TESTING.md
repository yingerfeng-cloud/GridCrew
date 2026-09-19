# GridCrew M0 测试分层

## 快速回归

```bash
python scripts/gridcrew.py test
python scripts/gridcrew.py check
```

单元与架构测试不连接真实基础设施；Temporal Workflow 测试使用官方 Test Environment，验证失败重试历史与 Replay 确定性。

## 前端

```bash
pnpm -r test
pnpm -r typecheck
pnpm -r build
GRIDCREW_PLAYWRIGHT_CHANNEL=chrome pnpm test:e2e  # 可复用本机 Chrome
```

Vitest 覆盖加载、失败、空状态和成功结果；Playwright 必须访问真实 Web/API/Temporal 链路，禁止用页面路由 Mock 代替验收。

## 真实集成

启动完整环境后执行：

```bash
export GRIDCREW_DATABASE_URL='postgresql+asyncpg://gridcrew:<local-password>@127.0.0.1:5432/gridcrew'
export GRIDCREW_INTEGRATION_API_URL='http://127.0.0.1:8000'
uv run pytest -m integration
python scripts/verify_worker_recovery.py --env-file .env
```

集成层覆盖迁移升级/降级/再升级、API → Temporal → 跨 Worker → PostgreSQL/S3、Activity 重试、Workflow ID 幂等，以及 Tool Worker 停止后恢复。缺少显式环境变量时集成测试会跳过，避免普通测试误连环境。

## 门禁对应关系

- `frontend`：格式、Lint、类型、Vitest、构建；
- `python`：Ruff、mypy、pytest、Workflow Replay；
- `architecture`：Python/TS 依赖边界与 Compose 安全基线；
- `contracts`：OpenAPI 与生成 TS 漂移；
- `integration-smoke`：真实基础设施、迁移、浏览器与恢复；
- `security-and-license`：Secret 与第三方许可证。
