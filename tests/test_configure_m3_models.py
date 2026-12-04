from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.configure_m3_models import initialize, main


def test_initialize_creates_private_file_without_overwriting(tmp_path: Path) -> None:
    path = tmp_path / ".env.m3"
    initialize(path)
    assert path.stat().st_mode & 0o777 == 0o600
    original = path.read_bytes()
    with pytest.raises(FileExistsError):
        initialize(path)
    assert path.read_bytes() == original
    assert b"GRIDCREW_M3_ALLOWED_PROVIDERS=openai\n" in original
    assert b"GRIDCREW_M3_BAILIAN_API_KEY=" not in original
    assert b"GRIDCREW_M3_ARK_API_KEY=" not in original


def test_cli_missing_credentials_is_a_reported_incomplete_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / ".env.m3"
    initialize(path)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr("sys.argv", ["configure_m3_models.py", "check", "--env-file", str(path)])
    assert main() == 1
    status = json.loads(capsys.readouterr().out)
    assert status["settings_valid"] is True
    assert status["configuration_ready"] is False
    assert status["calls_enabled"] is False
    assert status["configuration_gaps"] == ["openai_api_key"]


def test_cli_validation_errors_never_render_credential_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    marker = "m3-unit-invalid-private-input"
    path = tmp_path / ".env.m3"
    path.write_text("GRIDCREW_M3_BAILIAN_API_KEY=" + marker + "\nGRIDCREW_M3_TOTAL_BUDGET=999\n")
    path.chmod(0o600)
    monkeypatch.setattr("sys.argv", ["configure_m3_models.py", "check", "--env-file", str(path)])
    assert main() == 2
    output = capsys.readouterr().out
    assert marker not in output and "input_value" not in output
    assert json.loads(output)["reason"]["fields"] == ["total_budget"]
