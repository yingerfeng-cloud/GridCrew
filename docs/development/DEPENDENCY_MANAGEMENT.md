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

2026-10-06 用户批准新增 `Apache-2.0 OR MIT` 与 `MPL-2.0 AND (Apache-2.0 OR MIT)` 两个完整表达式，条件及精确评估版本见[M3 S0-D02 准入记录](../compliance/M3_S0_D02_LICENSE_ADMISSION.md)。门禁仍按精确表达式匹配；不将 AND 简化为 OR/MIT，不放行其他未批准组合。门禁通过只表示声明已准入，不证明客户交付包已附齐版权/许可证、MPL 覆盖源码及修改和获取说明；分发前须另行核验。此批准不授权修改正式依赖锁或启动 M3 业务实现。

2026-10-09 用户另行明确批准上述精确候选写入正式锁；正式采用、frozen 安装、工程/真实回归和配置加载器直接声明已有 `python-dotenv==1.2.3` 的理由见[M3 采用记录](../tasks/GridCrew_M3_S0_正式依赖采用与模型配置记录.md)与[M3 技术栈增量](../architecture/M3_TECH_STACK_BASELINE.md)。前段“此批准不授权改锁”只描述 2026-10-06 的许可证授权，不覆盖本次明确批准；原分发条件继续适用。
