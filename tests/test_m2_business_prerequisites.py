from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from scripts import verify_m2_business_restore as gate


@pytest.fixture
def prepared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, dict[str, Any], AsyncMock]:
    directory = tmp_path / "gridcrew-m2-s6-dr-business-prerequisites"
    directory.mkdir(mode=0o700)
    source = "gridcrew-m2-s6-dr-64bb0fde79d4-source"
    configured = {
        "GRIDCREW_COMPOSE_PROJECT_NAME": source,
        "GRIDCREW_OIDC_ISSUER": "http://127.0.0.1:10481/realms/gridcrew-local",
        "GRIDCREW_POSTGRES_PORT": "10432",
        "GRIDCREW_S3_PORT": "10333",
        "GRIDCREW_M2_DR_KEYCLOAK_PORT": "10481",
        "GRIDCREW_M2_DR_TEMPORAL_PORT": "10733",
        "GRIDCREW_MIGRATION_POSTGRES_PASSWORD": uuid4().hex,
    }
    for name in ("source", "target"):
        values = dict(configured)
        if name == "target":
            values["GRIDCREW_COMPOSE_PROJECT_NAME"] = source.removesuffix("-source") + "-restore"
        path = directory / (name + ".env")
        path.write_text("".join(f"{key}={value}\n" for key, value in values.items()))
        path.chmod(0o600)
    owned: dict[str, Any] = {}
    for name in ("postgres", "seaweedfs", "keycloak", "temporal"):
        owned[name] = {
            "state": {"Running": True, "Paused": False, "Health": {"Status": "healthy"}},
            "restart_count": 0,
        }
    for name in ("temporal-schema", "keycloak-init", "temporal-namespace"):
        owned[name] = {"state": {"Running": False, "ExitCode": 0}}
    monkeypatch.setattr(gate, "_containers", lambda project: owned)
    monkeypatch.setattr(gate, "_docker", lambda args: "")
    ports = {"5432/tcp": 10432, "8333/tcp": 10333, "8080/tcp": 10481, "7233/tcp": 10733}
    monkeypatch.setattr(gate, "_port", lambda item, port: ports[port])
    empty = AsyncMock(return_value=True)
    monkeypatch.setattr(gate, "_empty_database", empty)
    return directory, owned, empty


def test_pristine_prepared_source_can_be_reused_without_initialization(
    prepared: tuple[Path, dict[str, Any], AsyncMock],
) -> None:
    directory, _, empty = prepared
    source, target = gate.prepared_workspace(directory)
    assert source["GRIDCREW_COMPOSE_PROJECT_NAME"].endswith("-source")
    assert target["GRIDCREW_COMPOSE_PROJECT_NAME"].endswith("-restore")
    empty.assert_awaited_once()


def test_prepared_source_with_schema_or_facts_cannot_be_reused(
    prepared: tuple[Path, dict[str, Any], AsyncMock],
) -> None:
    directory, _, empty = prepared
    empty.return_value = False
    with pytest.raises(RuntimeError, match="schema or business facts"):
        gate.prepared_workspace(directory)


def test_nonempty_target_cannot_be_reused(
    prepared: tuple[Path, dict[str, Any], AsyncMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    directory, _, empty = prepared
    monkeypatch.setattr(gate, "_docker", lambda args: "already-existing-container")
    with pytest.raises(RuntimeError, match="no target containers"):
        gate.prepared_workspace(directory)
    empty.assert_not_called()


def test_restarted_source_cannot_be_reused(
    prepared: tuple[Path, dict[str, Any], AsyncMock],
) -> None:
    directory, owned, empty = prepared
    owned["keycloak"]["restart_count"] = 1
    with pytest.raises(RuntimeError, match="health, restart"):
        gate.prepared_workspace(directory)
    empty.assert_not_called()


def test_existing_business_journal_cannot_be_reused(
    prepared: tuple[Path, dict[str, Any], AsyncMock],
) -> None:
    directory, _, empty = prepared
    (directory / "accepted-business-tasks.json").touch(mode=0o600)
    with pytest.raises(RuntimeError, match="previous business attempt"):
        gate.prepared_workspace(directory)
    empty.assert_not_called()
