"""Offline preview preparation guards, no Docker or actual environment file access."""

import json
import stat
from pathlib import Path

import pytest
from dotenv import dotenv_values

from scripts.prepare_m3_preview import PROJECT, ROOT, prepare


def test_preparation_is_private_isolated_and_keeps_model_keys_out(tmp_path: Path) -> None:
    output = tmp_path / "preview"
    plan = prepare(ROOT, output)
    assert plan["status"] == "prepared_not_started" and plan["model_keys_loaded"] is False
    assert stat.S_IMODE(output.stat().st_mode) == 0o700
    for name in ("preview.env", "host.env", "compose.preview.yaml", "plan.json"):
        assert stat.S_IMODE((output / name).stat().st_mode) == 0o600
    values = dotenv_values(output / "preview.env")
    assert values["GRIDCREW_COMPOSE_PROJECT_NAME"] == PROJECT
    assert values["GRIDCREW_COMPOSE_NETWORK_NAME"] == PROJECT + "-net"
    assert all(not k.startswith("GRIDCREW_M3_") for k in values)
    assert all("change-me" not in (v or "") for v in values.values())
    assert "--profile web" not in " ".join(plan["start_command"])
    assert "--volumes" not in " ".join(plan["start_command"])
    password = values["GRIDCREW_KEYCLOAK_LOCAL_ADMIN_PASSWORD"]
    assert isinstance(password, str) and password not in json.dumps(plan)
    assert len({values[k] for k in values if k.endswith("_PASSWORD")}) > 5
    host = dotenv_values(output / "host.env")
    database_url = host["GRIDCREW_DATABASE_URL"]
    assert isinstance(database_url, str) and "@127.0.0.1:5432/" in database_url
    assert (
        host["GRIDCREW_KEYCLOAK_LOCAL_ADMIN_PASSWORD"]
        == values["GRIDCREW_KEYCLOAK_LOCAL_ADMIN_PASSWORD"]
    )
    assert "image: " + PROJECT + "/api:local" in (output / "compose.preview.yaml").read_text()


def test_existing_private_directory_is_never_overwritten(tmp_path: Path) -> None:
    output = tmp_path / "existing"
    output.mkdir()
    (output / "keep").write_text("keep")
    with pytest.raises(ValueError, match="new private directory"):
        prepare(ROOT, output)
    assert (output / "keep").read_text() == "keep"


@pytest.mark.parametrize(
    "project", ["gridcrew", "another-project", "gridcrew-m3-preview-../escape"]
)
def test_shared_or_invalid_project_is_rejected_before_any_write(
    tmp_path: Path, project: str
) -> None:
    output = tmp_path / "new"
    with pytest.raises(ValueError, match="dedicated preview"):
        prepare(ROOT, output, project)
    assert not output.exists()
