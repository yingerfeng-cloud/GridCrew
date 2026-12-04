# 数据库迁移

## 日常升级

```bash
python scripts/gridcrew.py migrate
```

统一命令会在 API 容器内执行 Alembic，因此使用 Compose 注入的 `GRIDCREW_DATABASE_URL`，不要求宿主机解析容器服务名。M0 唯一迁移创建 `gridcrew_platform_metadata` 技术表，不包含 Tenant、Task、DigitalEmployee 等业务表。

## 升降级验证

```bash
uv run alembic -c migrations/alembic.ini upgrade head
uv run alembic -c migrations/alembic.ini downgrade base
uv run alembic -c migrations/alembic.ini upgrade head
```

生产变更前必须备份并审查生成 SQL；禁止通过手工改表绕过迁移链。回滚只处理 Schema，不替代 Temporal 的执行补偿语义。
