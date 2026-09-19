# GridCrew 依赖管理

## 原则

- Node 与 pnpm 版本由 `.node-version` 和根 `package.json` 锁定；Python 与 uv 版本由 `.python-version` 和技术基线锁定。
- `pnpm-lock.yaml`、`uv.lock` 必须提交；CI 只使用 frozen 模式。
- 禁止 `latest`、未说明理由的主版本升级和隐式全局依赖。
- 外部镜像使用明确 Tag；关键镜像同时固定 OCI digest。

## 更新流程

1. 确认更新仍在当前任务书允许的版本线内；
2. 修改声明并重新生成锁文件；
3. 运行构建、单元、真实集成、Secret 与许可证门禁；
4. 更新 `TECH_STACK_BASELINE.md` 和许可证报告；
5. 若改变架构边界，先新增 ADR 并获得批准。

## Contracts

Python Pydantic Schema 与 FastAPI OpenAPI 是 HTTP Contracts 的单一来源：

```bash
pnpm contracts:generate
pnpm contracts:check
```

不得手写另一套含义不同的 TypeScript 接口。`packages/ts/contracts/src/generated.ts` 与 `openapi.json` 都是受版本控制的生成产物。

## 许可证

```bash
uv run python scripts/license_gate.py
```

门禁拒绝未准入或未知许可证，并生成 `artifacts/licenses/license-report.json`。任何 GPL/AGPL 或其他新增许可证必须先完成分发影响评估，不得静默加入默认依赖。
