# GridCrew 基线脚本

所有脚本仅使用 Python 标准库。

```bash
python scripts/verify_project_baseline.py --strict --check-git --check-docx --check-prototype --check-archive
python scripts/package_project_baseline.py
python scripts/verify_portable_archive.py
```

验证脚本只读。打包脚本在 `artifacts/` 生成不含 `.git`、密钥、缓存、日志、Docker 数据和 Office 临时文件的 ZIP；可移植性验证会在临时目录解压并更新其验证报告。

M1 受控运维命令：

```bash
uv run gridcrew-event-replay --help
uv run python scripts/reconcile_artifact_upload.py --help
uv run python scripts/m1_backup_restore.py --help
```

备份恢复命令只从环境读取凭据，要求显式停写确认，并拒绝非空或与源相同的恢复目标。完整步骤见 `docs/runbooks/BACKUP_RESTORE.md`。
