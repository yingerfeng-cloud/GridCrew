# 数据库迁移

## 日常升级

```bash
python scripts/gridcrew.py migrate
```

Alembic 只读取 `GRIDCREW_DATABASE_URL`。M0 唯一迁移创建 `gridcrew_platform_metadata` 技术表，不包含 Tenant、Task、DigitalEmployee 等业务表。

## 升降级验证

```bash
uv run alembic -c migrations/alembic.ini upgrade head
uv run alembic -c migrations/alembic.ini downgrade base
uv run alembic -c migrations/alembic.ini upgrade head
```

生产变更前必须备份并审查生成 SQL；禁止通过手工改表绕过迁移链。回滚只处理 Schema，不替代 Temporal 的执行补偿语义。
