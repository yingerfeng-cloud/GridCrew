# GridCrew 基线脚本

所有脚本仅使用 Python 标准库。

```bash
python scripts/verify_project_baseline.py --strict --check-git --check-docx --check-prototype --check-archive
python scripts/package_project_baseline.py
python scripts/verify_portable_archive.py
```

验证脚本只读。打包脚本在 `artifacts/` 生成不含 `.git`、密钥、缓存、日志、Docker 数据和 Office 临时文件的 ZIP；可移植性验证会在临时目录解压并更新其验证报告。
