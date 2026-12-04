"""Extract and verify the portable GridCrew M-1C baseline archive."""

from __future__ import annotations

import argparse
import hashlib
import shutil
import subprocess
import sys
import tempfile
import zipfile
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / "artifacts" / "GridCrew_M-1C-baseline.zip"
REPORT = ROOT / "docs/baseline/PORTABLE_ARCHIVE_VERIFICATION.md"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive", type=Path, default=ARCHIVE)
    parser.add_argument("--report", type=Path, default=REPORT)
    args = parser.parse_args()
    archive_path = args.archive.resolve()
    report_path = args.report.resolve()
    if not archive_path.is_file():
        print(f"archive missing: {archive_path}", file=sys.stderr)
        return 1
    temporary = Path(tempfile.mkdtemp(prefix="gridcrew-m1c-"))
    extracted = temporary / "GridCrew"
    try:
        with zipfile.ZipFile(archive_path) as archive:
            archive.extractall(extracted)
        names = [path.relative_to(extracted).as_posix() for path in extracted.rglob("*")]
        has_chinese_name = any(any(ord(char) > 127 for char in name) for name in names)
        archive_label = (
            archive_path.relative_to(ROOT) if archive_path.is_relative_to(ROOT) else archive_path
        )
        command = [
            sys.executable,
            "scripts/verify_project_baseline.py",
            "--strict",
            "--check-docx",
            "--check-prototype",
        ]
        result = subprocess.run(
            command,
            cwd=extracted,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            check=False,
        )
        report = "\n".join(
            [
                "# 可移植归档验证报告",
                "",
                "状态：通过" if result.returncode == 0 and has_chinese_name else "状态：失败",
                f"ZIP：{archive_label}",
                f"SHA-256：{sha256(archive_path)}",
                f"临时解压目录：{temporary}",
                f"中文文件名检查：{'通过' if has_chinese_name else '失败'}",
                f"严格验证返回码：{result.returncode}",
                f"验证时间（UTC）：{datetime.now(UTC).isoformat()}",
                "",
                "```text",
                result.stdout.strip(),
                "```",
                "",
                "临时解压目录已在验证完成后删除。",
            ]
        )
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(report + "\n", encoding="utf-8")
        print(report)
        return 0 if result.returncode == 0 and has_chinese_name else 1
    finally:
        shutil.rmtree(temporary, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
