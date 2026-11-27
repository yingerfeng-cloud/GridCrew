"""M3 scope adds exact resource proof, without relaxing the existing M2 CLI."""

from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, Mock

import pytest
from temporalio.client import Client

from scripts import m2_backup_restore as shared
from scripts.m3_backup_scope import (
    REQUIRED_M3_TABLES,
    OriginalM3BackupGuard,
    require_m3_cut,
    reviewed_probe_namespaces,
)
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
            compose={"services": {name: {"networks": ["gridcrew"]} for name in rows}},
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


def test_original_empty_probe_requires_its_own_archived_directory(tmp_path: Path) -> None:
    business = "business"
    probe = "gridcrew-m3-heartbeat-probe-" + "a" * 32
    record = tmp_path / "creation.json"
    record.write_text(
        json.dumps(
            {
                "status": "real_Temporal_same_worker_native_heartbeat_probe_passed",
                "label": "synthetic_timing_probe_not_M3_evaluation",
                "models": 0,
                "namespace": probe,
            }
        )
    )
    record.chmod(0o600)
    directory = tmp_path / "directory.json"
    names = {
        business: "12345678-abcd-4def-abcd-123456789012",
        probe: "92345678-abcd-4def-abcd-123456789012",
    }

    def write_directory(ids: dict[str, str]) -> None:
        directory.write_text(
            json.dumps(
                {
                    "profile": "gridcrew.runtime.namespace-directory.v1",
                    "entries": [{"name": name, "namespace_id": uuid} for name, uuid in ids.items()],
                }
            )
        )
        directory.chmod(0o600)

    write_directory(names)
    assert reviewed_probe_namespaces(record, directory, business) == names
    for invalid in (
        {business: names[business]},
        names | {"foreign": "32345678-abcd-4def-abcd-123456789012"},
    ):
        write_directory(invalid)
        with pytest.raises(shared.BackupError, match="unrelated or missing"):
            reviewed_probe_namespaces(record, directory, business)
    write_directory(names)
    record.write_text(record.read_text().replace('"models": 0', '"models": 1'))
    with pytest.raises(shared.BackupError, match="probe receipt"):
        reviewed_probe_namespaces(record, directory, business)


@pytest.mark.parametrize(
    "state", ["empty", "unreviewed", "id_changed", "workflow", "schedule", "more"]
)
async def test_reviewed_native_namespace_must_match_and_be_empty(
    monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    ids = {"business": "b", "temporal-system": "s", "owned-probe": "p"}
    listing = SimpleNamespace(
        namespaces=[
            SimpleNamespace(namespace_info=SimpleNamespace(name=n, id=v)) for n, v in ids.items()
        ],
        next_page_token=b"another-page" if state == "more" else b"",
    )
    api = SimpleNamespace(list_namespaces=AsyncMock(return_value=listing))
    client = cast(
        Client, SimpleNamespace(namespace="business", workflow_service=api, service_client=object())
    )

    async def items(category: str) -> AsyncIterator[str]:
        if category == state:
            yield category

    secondary = SimpleNamespace(
        list_workflows=lambda **_: items("workflow"),
        list_schedules=AsyncMock(return_value=items("schedule")),
    )
    open_secondary = Mock(return_value=secondary)
    monkeypatch.setattr(shared, "Client", open_secondary)
    reviewed = (ids | {"owned-probe": "changed"}) if state == "id_changed" else ids
    if state == "empty":
        assert await shared.verify_namespace_scope(client, reviewed) == ids
        open_secondary.assert_called_once_with(client.service_client, namespace="owned-probe")
    else:
        with pytest.raises(shared.BackupError):
            await shared.verify_namespace_scope(client, None if state == "unreviewed" else reviewed)
        if state in {"unreviewed", "id_changed", "more"}:
            open_secondary.assert_not_called()


def test_pre_score_cut_requires_real_evaluation_files_and_three_empty_score_tables() -> None:
    tables = {name: {"rows": 1} for name in REQUIRED_M3_TABLES}
    scores = ("evaluation_results", "evaluation_round_results", "evaluation_case_results")
    tables.update({name: {"rows": 0} for name in scores})
    manifest = {
        "schema": shared.SCHEMA,
        "databases": {"gridcrew": {"snapshot": {"tables": tables}}},
        "object_store": {"object_count": 1},
        "artifact_objects": [{"actual": "software-only boundary fixture"}],
    }
    require_m3_cut(manifest, before_first_score=True)
    with pytest.raises(shared.BackupError, match="absent"):
        require_m3_cut(manifest)
    for name in scores:
        del tables[name]
        with pytest.raises(shared.BackupError, match="three original result tables"):
            require_m3_cut(manifest, before_first_score=True)
        tables[name] = {"rows": 1}
        with pytest.raises(shared.BackupError, match="three original result tables"):
            require_m3_cut(manifest, before_first_score=True)
        tables[name] = {"rows": 0}
    tables["evaluation_case_inputs"]["rows"] = 0
    with pytest.raises(shared.BackupError, match="absent"):
        require_m3_cut(manifest, before_first_score=True)


@pytest.mark.parametrize(
    ("before_score", "rows", "accepted"),
    [
        (False, (0, 0, 0), False),
        (False, (1, 3, 180), True),
        (True, (0, 0, 0), True),
        (True, (0, 1, 0), False),
        (True, (0, 0, 1), False),
        (True, (1, 3, 180), False),
    ],
)
async def test_source_score_check_and_final_media_use_the_same_boundary(
    before_score: bool, rows: tuple[int, int, int], accepted: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import m1_backup_restore as common
    from scripts.m3_backup_scope import require_source_score_rows

    names = ("evaluation_results", "evaluation_round_results", "evaluation_case_results")
    counts = dict(zip(names, rows, strict=True))
    tables = {name: {"rows": 1} for name in REQUIRED_M3_TABLES}
    tables.update({name: {"rows": count} for name, count in counts.items()})
    manifest = {
        "schema": shared.SCHEMA,
        "databases": {"gridcrew": {"snapshot": {"tables": tables}}},
        "object_store": {"object_count": 1},
        "artifact_objects": ["software fixture"],
    }
    flags = Mock()
    flags.mappings.return_value.one.return_value = {name: bool(n) for name, n in counts.items()}
    connection = AsyncMock()
    connection.execute.side_effect = [None, flags]
    engine = Mock(dispose=AsyncMock())
    engine.connect.return_value = AsyncMock()
    engine.connect.return_value.__aenter__.return_value = connection
    monkeypatch.setattr(common, "_database_engine", Mock(return_value=engine))
    if accepted:
        await require_source_score_rows("source-only", before_first_score=before_score)
        require_m3_cut(manifest, before_first_score=before_score)
    else:
        with pytest.raises(shared.BackupError):
            await require_source_score_rows("source-only", before_first_score=before_score)
        with pytest.raises(shared.BackupError):
            require_m3_cut(manifest, before_first_score=before_score)
    assert str(connection.execute.await_args_list[0].args[0]) == "SET TRANSACTION READ ONLY"
    engine.dispose.assert_awaited_once_with()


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
