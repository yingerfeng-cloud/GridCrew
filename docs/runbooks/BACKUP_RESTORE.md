# M1 协调备份与隔离恢复

## 覆盖范围与边界

M1 备份覆盖 GridCrew PostgreSQL、Keycloak PostgreSQL，以及 GridCrew S3 桶内对象与安全元数据。备份 manifest 记录 Alembic schema 版本、逐表行数、可用 ArtifactVersion 的对象引用、S3 对象数量/大小/SHA-256、环境标识和实测时长，不包含数据库 URL、密码、S3 密钥、Token 或私钥。

Keycloak dump 为了支持重新登录，必然包含身份配置及 Keycloak 自身保存的凭据材料；因此完整备份目录属于受控敏感介质，必须在备份系统中独立加密、限权和设置保留期，不能作为普通交付附件提交到仓库或发送。这里的“不含凭据”只指 manifest、命令参数和恢复回执不写入连接密码、访问密钥或明文 Token，并不把数据库 dump 误称为非敏感文件。

本流程采用短暂停写的一致性策略：备份前停止 Web 写入口对应的 API、`event-publisher` 和 Keycloak，确认没有写入者后再执行命令。只看到两个 dump 文件并不代表一致备份；只有完整 manifest 写入并完成 Artifact/S3 摘要比对才算成功。

Temporal 正式业务历史不在 M1 恢复范围。本轮只恢复平台基础数据和文件；M0 Smoke 可用于运行回归，正式长任务历史灾备由 M2 专项验收。

## 备份

先在变更窗口内停止写入者：

```bash
docker compose --env-file .env -f infra/compose/compose.yaml stop api event-publisher keycloak
```

通过受控密钥环境提供两个源数据库 URL 和 S3 配置，然后显式确认停写：

```bash
export GRIDCREW_BACKUP_GRIDCREW_DATABASE_URL='<secret PostgreSQL URL>'
export GRIDCREW_BACKUP_KEYCLOAK_DATABASE_URL='<secret PostgreSQL URL>'
export GRIDCREW_BACKUP_S3_ENDPOINT='<trusted S3 endpoint>'
export GRIDCREW_BACKUP_S3_ACCESS_KEY='<secret>'
export GRIDCREW_BACKUP_S3_SECRET_KEY='<secret>'
export GRIDCREW_BACKUP_S3_BUCKET='<source bucket>'

uv run python scripts/m1_backup_restore.py backup \
  --output artifacts/m1-backup-YYYYMMDDTHHMMSSZ \
  --environment-id '<source environment ID>' \
  --writes-stopped
```

脚本通过锁定摘要的 PostgreSQL 18.4 客户端容器运行 `pg_dump --format=custom --no-owner --no-privileges`。目标目录已存在时拒绝覆盖；失败的临时目录会清理，且不会留下可被误认为完成的 manifest。成功后先检查 `manifest.json`，再恢复 API、publisher 和 Keycloak。

## 只恢复到空隔离目标

先创建与源环境不同的空数据库和空 S3 桶。目标数据库只要存在任何 public user table、目标桶只要存在任何对象，恢复即拒绝；目标端点指纹与源相同也会拒绝。

```bash
export GRIDCREW_RESTORE_GRIDCREW_DATABASE_URL='<empty target PostgreSQL URL>'
export GRIDCREW_RESTORE_KEYCLOAK_DATABASE_URL='<empty target PostgreSQL URL>'
export GRIDCREW_RESTORE_S3_ENDPOINT='<trusted target S3 endpoint>'
export GRIDCREW_RESTORE_S3_ACCESS_KEY='<secret>'
export GRIDCREW_RESTORE_S3_SECRET_KEY='<secret>'
export GRIDCREW_RESTORE_S3_BUCKET='<empty target bucket>'

uv run python scripts/m1_backup_restore.py restore \
  --backup artifacts/m1-backup-YYYYMMDDTHHMMSSZ \
  --target-environment-id '<isolated target environment ID>' \
  --confirm RESTORE_TO_EMPTY_ISOLATED_TARGET \
  --receipt artifacts/m1-restore-receipt.json
```

恢复前会复核 dump 与逐对象 archive SHA-256；恢复后对比全部表行数、schema 版本、ArtifactVersion 对象引用、S3 对象数量和正文摘要。receipt 记录实测耗时与验证范围，不承诺未经生产演练的 RPO/RTO。

## 恢复后验收

在隔离目标配置 API/Keycloak/S3 后，必须依次验证：

1. 使用恢复的 Keycloak 人类主体重新完成 OIDC 登录，而不是复用源环境 Session。
2. 选择恢复的租户，读取代表性组织、空间、Audit 和 Evidence。
3. 普通成员执行管理员动作返回 403，跨租户目标不可见。
4. 下载 manifest 中代表性 ArtifactVersion，重新计算 SHA-256 并与数据库和 manifest 一致。
5. 核对 Outbox/Inbox 去重事实及投影 checkpoint，不手工重置事件 envelope。
6. 对源数据库、源桶和原有 Docker volume 做前后摘要/数量对照，确认恢复没有修改源环境。

任一验证不通过时保留隔离目标和 receipt 进行调查，不把部分恢复切换为正式环境，也不在非空目标上重跑。
