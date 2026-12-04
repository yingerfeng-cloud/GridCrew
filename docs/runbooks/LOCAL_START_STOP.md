# 本地启动与停止

## 启动

```bash
python scripts/gridcrew.py doctor
python scripts/gridcrew.py bootstrap
python scripts/gridcrew.py up
python scripts/gridcrew.py status
python scripts/gridcrew.py migrate
```

`up` 会等待服务健康。就绪标准是 Web/API、PostgreSQL、Temporal、SeaweedFS、OTel、Jaeger 和三个 Worker 均正常；Temporal Schema 与 Namespace 一次性容器应以状态 0 退出。

## 停止

```bash
python scripts/gridcrew.py down
```

默认保留 PostgreSQL 与 SeaweedFS 命名卷。只有明确需要重建空环境时才手工执行带 `--volumes` 的 Compose down；这会删除本地开发数据。

## 诊断

```bash
python scripts/gridcrew.py status
docker compose --env-file .env --profile core --profile observability --profile web \
  -f infra/compose/compose.yaml logs --tail 100 api worker-agent worker-tool worker-artifact
```

常见问题：`.env` 缺字段、指定端口已占用、镜像注册表网络异常、Worker 未在对应 Task Queue 轮询。不得以关闭健康检查或改绑公网端口作为修复。
