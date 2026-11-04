from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

CREDENTIAL_FIELD = "token"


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


@pytest.mark.parametrize(
    ("name", "body", "exit_code"),
    [
        ("probe.py", f"client({CREDENTIAL_FIELD}=credentials.token)\n", 0),
        ("probe.py", f'client({CREDENTIAL_FIELD}="credentials.token")\n', 1),
        ("probe.env", f"{CREDENTIAL_FIELD}=credentials.token\n", 1),
        ("probe.py", f"client({CREDENTIAL_FIELD}=credentials.token\n", 1),
        ("probe.py", f"{CREDENTIAL_FIELD}=credentials.token-forbidden\n", 1),
    ],
)
def test_python_reference_exemption_cannot_hide_literal_or_environment_secret(
    tmp_path: Path, name: str, body: str, exit_code: int
) -> None:
    candidate = tmp_path / name
    candidate.write_text(body, encoding="utf-8")
    assert run_scan(candidate).returncode == exit_code


def test_api_disables_query_string_access_logs() -> None:
    """OIDC callback codes and state must not be emitted by Uvicorn access logs."""

    entrypoint = Path("apps/api/src/gridcrew_api/main.py").read_text(encoding="utf-8")

    assert "access_log=False" in entrypoint
