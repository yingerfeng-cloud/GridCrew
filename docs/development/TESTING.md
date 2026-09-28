# GridCrew 测试与 M1 验收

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

## M1 最终验收

必须使用全新克隆和专属 Compose project。环境生成器只写入 git 忽略文件，随机生成本次凭据，并拒绝覆盖已有文件：

```bash
python scripts/generate_m1_verification_env.py \
  --output .env.m1-verify \
  --project-name gridcrew-m1-acceptance \
  --postgres-port 15432
export GRIDCREW_ENV_FILE="$PWD/.env.m1-verify"
python scripts/gridcrew.py bootstrap
pnpm --filter @gridcrew/web exec playwright install chromium
python scripts/gridcrew.py up
python scripts/gridcrew.py verify-m1
```

验收入口先检查完整服务、迁移和全量 `check`，再引导受控身份/租户 fixture，执行全部真实 integration、认证 M0 Smoke、Worker 恢复及三个浏览器闭环。之后它短暂停写源环境，将 PostgreSQL、Keycloak 与 S3 恢复到独立空项目，运行恢复后浏览器验收，删除目标项目及其卷并恢复源服务。任何 pytest skip、Playwright skip、依赖缺失或清理/恢复失败均以非零退出；敏感 dump 只在临时目录存在，最终仅保留无凭据回执。

## 门禁对应关系

- `frontend`：格式、Lint、类型、Vitest、构建；
- `python`：Ruff、mypy、pytest、Workflow Replay；
- `architecture`：Python/TS 依赖边界与 Compose 安全基线；
- `contracts`：OpenAPI 与生成 TS 漂移；
- `integration-smoke`：使用 `verify-m1` 验证真实基础设施、迁移、身份、文件/事件、浏览器、Worker 恢复与隔离恢复；
- `security-and-license`：Secret 与第三方许可证。

## M2 S5 既有隔离项目复验补记

`scripts/verify_m2_s5_existing_project.py --project gridcrew-m1-m2s3 --database-name gridcrew_test_s4_regression_20260927 <tests/integration 文件...>` 只复用已核验的四个健康、未暂停回环服务和非空测试库；不创建/删除服务或卷，凭据不输出/落盘，0 skip 门禁必须保留。Worker 故障只结束用例自己创建的进程，DB/S3 暂停须精确项目/端口核验并 finally 恢复。

`test_m2_projection_order.py` 的两代 Run 是 SQL 边界 fixture，不代表真实 Continue-As-New；`test_m2_s5_legacy_replay.py` 只读复验该保留环境的升级前 History，不能代替 S6 脱敏归档/跨 build 或 S7 全新克隆空卷。历史 fixture 专项恢复工具只处理实施计划固定记录的四个 Run，通过 live 恢复命令完成，不直接改执行状态。详细阶段证据见 [M2 实施计划](../tasks/GridCrew_M2_实施计划.md)。
