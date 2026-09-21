# GridCrew 开始开发

## 前置工具

版本以根目录版本文件和[技术栈基线](../architecture/TECH_STACK_BASELINE.md)为准：Node.js 24.18.0、pnpm 11.17.0、Python 3.13.14、uv 0.12.16，以及支持 Compose v2 的 Docker Desktop。

## 首次启动

```bash
cp .env.example .env
# 为所有 change-me 字段设置仅供本机使用的值
python scripts/gridcrew.py doctor
python scripts/gridcrew.py bootstrap
python scripts/gridcrew.py up
python scripts/gridcrew.py migrate
python scripts/gridcrew.py smoke
```

`smoke` 需要本地 Keycloak 已完成初始化，且 GridCrew 中已按[本地身份运行手册](../runbooks/LOCAL_IDENTITY.md)建立服务主体映射；系统诊断接口不接受匿名调用。

`up` 会启动 Web、API、Agent/Tool/Artifact Workers、PostgreSQL、Temporal、SeaweedFS、OTel Collector 和 Jaeger，并等待服务健康。所有宿主机端口只绑定 `127.0.0.1`。

## 开发入口

- Web：http://127.0.0.1:5173/health
- API/OpenAPI：http://127.0.0.1:8000/docs 与 `/openapi.json`
- Temporal：http://127.0.0.1:8088
- Jaeger：http://127.0.0.1:16686
- Prometheus 格式指标：http://127.0.0.1:8889/metrics

本机单独调试 Web 时可先保持核心服务运行，再执行 `pnpm --filter @gridcrew/web dev`。健康页始终请求真实 API，不提供运行时 Mock 模式。

## 开始修改前

依次阅读根 `AGENTS.md`、`docs/index.md`、相关目录索引、当前正式任务书、架构基线和相关 ADR。任何新业务模型、第二套状态机或架构基线变化都必须由当前里程碑任务书和 ADR 明确授权。
