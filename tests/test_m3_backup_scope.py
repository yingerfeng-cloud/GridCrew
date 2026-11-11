"""M3 scope adds exact resource proof, without relaxing the existing M2 CLI."""

from __future__ import annotations

import copy
import hashlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, Mock

import pytest

from scripts import m2_backup_restore as shared
from scripts.m3_backup_scope import REQUIRED_M3_TABLES, OriginalM3BackupGuard, require_m3_cut
from scripts.m3_runtime_support import SERVICES, RuntimePack
from tests.test_m2_backup_restore import containers, environment


def original_scope(
    tmp_path: Path,
) -> tuple[OriginalM3BackupGuard, dict[str, Any], shared.Environment]:
    project = "gridcrew-m3-runtime-000000000001"
    network = project + "-net"
    rows: dict[str, Any] = copy.deepcopy(containers())
    for name in set(SERVICES) - set(rows):
        rows[name] = copy.deepcopy(rows["keycloak"])
    proof: dict[str, Any] = {"containers": {}, "network_id": "f" * 64}
    package = hashlib.sha256(str(tmp_path).encode()).hexdigest()
    for index, (name, row) in enumerate(sorted(rows.items()), start=1):
        row.update(
            id=f"{index:064x}",
            image_id="sha256:" + f"{index:064x}",
            image=name + "@sha256:" + f"{index:064x}",
            networks={network: {"NetworkID": proof["network_id"]}},
            labels={
                "gridcrew.m3.runtime.run": "000000000001",
                "gridcrew.m3.runtime.package": package,
            },
        )
        proof["containers"][name] = {
            "id": row["id"],
            "image_id": row["image_id"],
            "reference": row["image"],
        }
    pack = cast(
        RuntimePack,
        SimpleNamespace(
            directory=tmp_path,
            plan={"project": project, "network": network, "run": "000000000001"},
        ),
    )
    return OriginalM3BackupGuard(pack, proof), rows, environment(project)


def test_exact_original_resources_keep_all_shared_writer_and_endpoint_rules(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    guard, rows, env = original_scope(tmp_path)
    monkeypatch.setattr(shared, "containers_for_verified_project", lambda _: rows)
    assert guard(env) == rows
    rows["keycloak"]["state"]["Running"] = True
    with pytest.raises(shared.BackupError, match="writer or ingress"):
        guard(env)


@pytest.mark.parametrize(
    "changed", ["id", "image_id", "image", "run", "package", "network", "missing"]
)
async def test_wrong_source_proof_rejects_before_native_stop_or_dump(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, changed: str
) -> None:
    guard, rows, env = original_scope(tmp_path)
    row = rows["postgres"]
    if changed in {"id", "image_id", "image"}:
        row[changed] = "changed"
    elif changed in {"run", "package"}:
        row["labels"]["gridcrew.m3.runtime." + changed] = "changed"
    elif changed == "network":
        row["networks"][guard.pack.plan["network"]]["NetworkID"] = "a" * 64
    else:
        rows.pop("keycloak-init")
    monkeypatch.setattr(shared, "containers_for_verified_project", lambda _: rows)
    native = AsyncMock(side_effect=AssertionError("must not read/control native source"))
    docker = Mock(side_effect=AssertionError("must not stop or dump"))
    monkeypatch.setattr(shared, "_native_cut", native)
    monkeypatch.setattr(shared, "_docker", docker)
    with pytest.raises(shared.BackupError):
        await shared.create_backup(
            output=tmp_path / "backup", source=env, stop_owned_temporal=True, guard=guard
        )
    native.assert_not_called()
    docker.assert_not_called()
    assert not (tmp_path / "backup").exists()


def test_m2_default_and_unrecognised_targets_still_reject_M3_or_foreign_projects(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    guard, _, env = original_scope(tmp_path)
    docker = Mock(side_effect=AssertionError("unapproved project must not be inspected"))
    monkeypatch.setattr(shared, "_docker", docker)
    with pytest.raises(shared.BackupError, match="outside"):
        shared._guard(env)
    with pytest.raises(shared.BackupError, match="outside"):
        guard(environment("user-project"))
    docker.assert_not_called()


@pytest.mark.parametrize("missing", ["model_calls", "evaluation_results", "connector_versions"])
def test_M3_cut_cannot_reuse_empty_or_legacy_only_media(missing: str) -> None:
    tables = {name: {"rows": 1} for name in REQUIRED_M3_TABLES}
    value = {
        "schema": shared.SCHEMA,
        "databases": {"gridcrew": {"snapshot": {"tables": tables}}},
        "object_store": {"object_count": 1},
        "artifact_objects": [{"actual": "software-only boundary fixture"}],
    }
    require_m3_cut(value)
    tables[missing]["rows"] = 0
    with pytest.raises(shared.BackupError, match="absent"):
        require_m3_cut(value)


@pytest.mark.parametrize("limit", [True, 0, 4097, 4096])
async def test_M2_default_cannot_silently_expand_native_archive_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: int
) -> None:
    docker = Mock(side_effect=AssertionError("must fail before resource inspection"))
    monkeypatch.setattr(shared, "_docker", docker)
    with pytest.raises(shared.BackupError, match="verified scope"):
        await shared.create_backup(
            output=tmp_path / "not-created",
            source=environment(),
            stop_owned_temporal=True,
            native_run_limit=limit,
        )
    docker.assert_not_called()
    assert not (tmp_path / "not-created").exists()
