# GridCrew M0 模块边界

## 可靠执行与数据权威

- Temporal 是正式任务、审批、定时、长任务、跨系统执行和补偿的唯一可靠执行内核。
- PostgreSQL 保存平台技术数据、业务事实和查询投影，不实现并行任务状态机。
- Workflow 代码只包含确定性编排；数据库、S3、HTTP 和系统时间访问必须位于 Activity 或适配器。

## Python 方向

```text
domain                 无框架纯领域边界
contracts              Pydantic 跨边界 Schema
config                 环境配置与 Secret 包装
observability          日志、Trace、Metrics
persistence            PostgreSQL 适配器
object_store           S3 兼容适配器
temporal_workflows     确定性 Workflow 与稳定 Task Queue
apps/api               通过接口组合上述能力
workers/*              各自注册限定的 Workflow/Activities
```

`domain` 不依赖 FastAPI、Pydantic、SQLAlchemy、Temporal 或厂商 SDK。`temporal_workflows` 不依赖数据库、S3、HTTP 或文件 I/O。Agent Worker 在 M0 不引入 LangGraph 或模型调用。

## TypeScript 方向

```text
apps/web → @gridcrew/ui
         → @gridcrew/contracts（由 OpenAPI 生成）
         → @gridcrew/config

@gridcrew/ui ↛ apps/web
@gridcrew/contracts ↛ React / Ant Design / 业务页面
```

## M1—M7 预留边界

Skill、Workflow、Tool、Connector、Digital Employee、Artifact 与 Evidence 将保持独立、版本化领域对象；Model Gateway、Tool Gateway、Channel Adapter、权限与审计在各自边界演进。M0 不提前创建这些业务表、业务页面或第二套执行逻辑。

自动化架构测试位于 `tests/architecture/`，任何边界变化必须同步测试；重要变化必须有新 ADR。
