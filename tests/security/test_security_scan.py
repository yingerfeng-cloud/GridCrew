from __future__ import annotations

import subprocess
import sys
from pathlib import Path


def run_scan(path: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - fixed interpreter and in-repository scanner
        [sys.executable, "scripts/security_scan.py", str(path)],
        check=False,
        capture_output=True,
        text=True,
    )


def test_secret_scanner_accepts_documented_placeholder(tmp_path: Path) -> None:
    candidate = tmp_path / "example.env"
    candidate.write_text("API_SECRET=change-me\n", encoding="utf-8")

    result = run_scan(candidate)

    assert result.returncode == 0


def test_secret_scanner_rejects_known_token_shape(tmp_path: Path) -> None:
    candidate = tmp_path / "leaked.env"
    fake_token = "ghp_" + "abcdefghijklmnopqrstuvwxyz1234567890"
    candidate.write_text(f"TOKEN={fake_token}\n", encoding="utf-8")

    result = run_scan(candidate)

    assert result.returncode == 1
    assert "possible GitHub token" in result.stdout


def test_api_disables_query_string_access_logs() -> None:
    """OIDC callback codes and state must not be emitted by Uvicorn access logs."""

    entrypoint = Path("apps/api/src/gridcrew_api/main.py").read_text(encoding="utf-8")

    assert "access_log=False" in entrypoint
