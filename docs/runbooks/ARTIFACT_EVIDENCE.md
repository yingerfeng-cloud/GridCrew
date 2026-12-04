# Artifact、Evidence 与文件对账

## 安全与一致性边界

M1 只接受 UTF-8 文本、可解析 JSON 和带 `%PDF-` 文件签名的 PDF，默认单文件上限为 10 MiB。扩展名、声明媒体类型和实际内容必须一致；服务端分块计数并计算 SHA-256，不信任客户端摘要。空文件、超限、路径型文件名、类型伪装和摘要不符会在发布前拒绝。

文件提交协议不伪装成数据库与 S3 原子事务：

```text
校验 -> tenant-bound staging object
     -> PostgreSQL pending ArtifactVersion + Evidence + Link + Audit/Outbox
     -> copy 到不可变 final key 并核对 S3 size/media type/SHA-256
     -> ArtifactVersion available、Upload committed
     -> 精确删除单个 staging key
```

版本内容、object key、摘要、大小和媒体类型发布后不可覆盖。自动上传证据保存系统核验结果，但扫描状态明确为 `not_scanned`；这不代表“无病毒”，M1 不会执行上传内容。用户独立创建的 Evidence 保存为 `unverified`，用户声明与系统核验字段分离。

下载每次重新授权，只允许 `available` 且未被标记为 `blocked/failed` 的版本。HTTP 响应使用生成的安全文件名、`attachment`、`X-Content-Type-Options: nosniff` 和 `Cache-Control: no-store, private`。API 不返回桶名、staging key 或 final object key。

Artifact 与 Evidence 的关联不会传播权限：创建或撤销关联时，除 `artifact_evidence:link/unlink` 外，还会分别验证 Artifact 读取与 Evidence 读取权限。撤销是追加状态变化，不物理删除历史关系。

## 失败恢复

- S3 staging 成功、数据库事务失败：同一主体使用相同 Idempotency-Key 和相同内容重试。稳定 operation ID 与内容摘要产生相同 staging key；不同内容会产生不同 key，不能覆盖原暂存对象。
- 数据库已提交、finalize 失败：版本保持 `pending_storage`、不可下载。相同上传重试可重入完成；也可使用下述受控人工对账命令。
- final object 或 staging object 的大小、媒体类型、S3 `sha256` 元数据与数据库不一致：停止，保留 `pending_storage` 并调查；不得手工把版本改成 `available`。
- staging 清理失败：已提交版本仍可用，日志仅记录错误类型；后续只能按已知 operation 的精确 key 清理，不得使用通配符或租户前缀批量删除。

## 受控人工对账

命令只接受一个已知 tenant 和 operation。操作人必须是目标租户内仍有效、持有租户范围 `tenant_admin` 系统角色的人类 Principal；service、system、digital employee、普通成员和跨租户操作都会拒绝。成功会追加 `artifact:reconcile` AuditEvent，reason 不得包含凭据、文件正文或客户敏感数据。

```bash
uv run python scripts/reconcile_artifact_upload.py \
  --tenant-id 00000000-0000-0000-0000-000000000000 \
  --principal-id 00000000-0000-0000-0000-000000000000 \
  --operation-id 00000000-0000-0000-0000-000000000000 \
  --reason "已确认暂存对象摘要与上传记录一致，批准完成提交"
```

示例 UUID 仅为占位。命令只处理 `pending_storage` 或验证已提交结果，不扫描桶、不接受任意 object key、不删除未确认对象。它会先核对 staging，再复制并核对 final，数据库提交成功后只删除该上传记录保存的精确 staging key。

## 验证查询

验收时至少核对：Artifact 当前版本、ArtifactVersion `storage_status/scan_status/checksum/size_bytes/media_type`、ArtifactUpload `state/error_code`、Evidence `verification_status/details`、关联状态、Audit/Outbox 数量，以及下载正文重新计算的 SHA-256。查询与日志不得输出文件正文、S3 凭据或认证令牌。
