# GridCrew M0 实施计划

> 依据：[GridCrew M0 正式任务书](GridCrew_M0_终局架构冻结与工程骨架正式任务书.md)  
> 状态：已完成，等待独立验收
> 日期：2026-09-19

## 开工结论

- 权威资料已按 `AGENTS.md` 规定顺序读取；M-1C 与 V3.1 原型纳管基线验证已通过。
- Git 位于 `main`，开工基线已提交，工作区清洁，本地身份已配置。
- Node、pnpm、Python、uv、Docker Engine 和 Compose 均满足正式任务书版本要求。
- 指定基础镜像及多架构摘要可获得；当前开发机的 Docker Hub DNS 异常通过“内容摘要一致的本地镜像入口覆盖”处理，不改变官方镜像基线。
- 未发现需要改变 Temporal-first、模块边界、许可证或 M0 范围的阻断项。

## 分轮执行

| 轮次 | 交付 | 轮次门禁 |
|---|---|---|
| 0 | 开工核查、技术栈与镜像基线、开放问题收口 | 严格基线验证、文档校验、Git 清洁性 |
| 1 | pnpm/uv workspace、共享配置、统一命令、架构测试骨架 | 空工程安装、构建、类型、单测、命令自检 |
| 2 | PostgreSQL、Temporal、SeaweedFS、OTel、Jaeger、应用 Compose | `docker compose config`、健康检查、最小权限和端口检查 |
| 3 | 配置、Contracts、持久化/对象存储适配器、FastAPI、Alembic | Python lint/type/test、迁移升降级、API 契约测试 |
| 4 | Smoke Workflow、三类 Worker、失败重试和幂等触发 | Temporal Test Environment 与真实跨 Worker 集成 |
| 5 | 品牌壳层、真实健康页、API 客户端和浏览器测试 | Web lint/type/test/build、Playwright |
| 6 | OpenAPI→TS Contracts、追踪、指标、安全基础 | Contract drift、Trace、Secret 与许可证门禁 |
| 7 | CI、架构门禁、开发文档与 Runbook | 全量非破坏性门禁和真实 Integration |
| 8 | 干净环境重建、全链路验收、执行报告、停止 | 正式任务书全部命令通过、Git 清洁 |

## 实施顺序与提交策略

每轮先实现最小可验证切片，再执行该轮门禁；通过后形成独立提交。计划提交主题依次为：

1. `docs: freeze M0 technical baseline`
2. `chore: initialize GridCrew monorepo tooling`
3. `chore: add local infrastructure baseline`
4. `feat: add GridCrew API foundation`
5. `feat: add Temporal platform smoke workflow`
6. `feat: add GridCrew health workspace`
7. `test: add M0 integration and architecture gates`
8. `docs: add M0 developer and runbook documentation`
9. `chore: finalize M0 verification evidence`

提交主题允许按实际可审查边界合并或拆分，但不得改写已形成的历史。

## 风险控制

- 镜像代理只做按摘要验证的等价传输；摘要不一致立即停止。
- Workflow 保持确定性，所有数据库、S3、HTTP 与系统时钟访问都在 Activity 或适配器侧。
- M0 只创建平台元数据技术表和 `system/smoke/` 临时对象，不创建 Tenant、Task、DigitalEmployee 等正式业务模型。
- 真实集成与纯单元测试分开标记，不能用 Mock 代替验收证据。
- M0 完成后停止，等待独立验收，不自动进入 M1。
