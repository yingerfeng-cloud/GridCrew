from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import AsyncMock, Mock

import boto3  # type: ignore[import-untyped]
import pytest

from scripts import m1_backup_restore as common
from scripts import m2_backup_restore as recovery
from scripts.m1_backup_restore import DEFAULT_POSTGRES_IMAGE


def environment(project: str = "gridcrew-m2-s6-dr-unit-source") -> recovery.Environment:
    return recovery.Environment(
        project=project,
        databases={
            name: f"postgresql://{role}:private-value@127.0.0.1:35432/{name}"
            for name, role in recovery.DATABASE_ROLES.items()
        },
        admin_url="postgresql://postgres:private-value@127.0.0.1:35432/postgres",
        endpoint="http://127.0.0.1:38333",
        access_key="test-secret-access",
        secret_key="test-secret-value",
        bucket="unit-bucket",
        namespace="default",
    )


def containers(*, temporal_running: bool = False) -> dict[str, dict[str, object]]:
    result: dict[str, dict[str, object]] = {}
    for name in ("postgres", "seaweedfs", "temporal", "keycloak"):
        result[name] = {
            "id": name,
            "image_id": name,
            "image": name,
            "state": {
                "Running": name in recovery.SUPPORT or (name == "temporal" and temporal_running),
                "Paused": False,
                "Health": {"Status": "healthy"},
                "OOMKilled": False,
                "ExitCode": 0,
            },
            "networks": {"gridcrew-m2-s6-dr-unit-source-net": {}},
            "ports": {
                "5432/tcp": [{"HostIp": "127.0.0.1", "HostPort": "35432"}],
                "8333/tcp": [{"HostIp": "127.0.0.1", "HostPort": "38333"}],
            },
        }
    return result


@pytest.mark.parametrize("tool", ["pg_dump", "pg_restore"])
def test_m2_preserves_acl_and_never_passes_password_in_arguments(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    tool: str,
) -> None:
    runner = Mock(return_value=CompletedProcess([], 0))
    monkeypatch.setattr("scripts.m2_backup_restore.subprocess.run", runner)
    recovery._postgres(
        value=environment().databases["gridcrew"], tool=tool, directory=tmp_path, name="gridcrew"
    )
    args = runner.call_args.args[0]
    assert "--no-privileges" not in args
    assert "--no-owner" in args
    assert "private-value" not in " ".join(args)
    assert runner.call_args.kwargs["env"]["PGPASSWORD"] == "private-value"
    assert DEFAULT_POSTGRES_IMAGE in args


def test_m2_rejects_unapproved_postgres_image(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("GRIDCREW_POSTGRES_CLIENT_IMAGE", "postgres:latest")
    with pytest.raises(recovery.BackupError, match="locked"):
        recovery._postgres(
            value=environment().databases["gridcrew"],
            tool="pg_dump",
            directory=tmp_path,
            name="gridcrew",
        )


@pytest.mark.parametrize(
    "service",
    [
        "api",
        "dispatcher",
        "event-publisher",
        "worker-agent",
        "worker-tool",
        "worker-artifact",
        "keycloak",
        "temporal-schema",
    ],
)
def test_m2_refuses_each_live_writer(monkeypatch: pytest.MonkeyPatch, service: str) -> None:
    values = containers()
    values[service] = {**values["keycloak"], "state": {"Running": True}}
    monkeypatch.setattr(recovery, "_containers", lambda _: values)
    with pytest.raises(recovery.BackupError, match="writer or ingress"):
        recovery._guard(environment())


def test_m2_guard_accepts_only_stopped_writers_and_private_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    values = containers()
    monkeypatch.setattr(recovery, "_containers", lambda _: values)
    assert recovery._guard(environment()) == values
    values["postgres"]["networks"] = {"shared-user-network": {}}
    with pytest.raises(recovery.BackupError, match="isolated network"):
        recovery._guard(environment())


def test_m2_guard_refuses_open_or_failed_temporal(monkeypatch: pytest.MonkeyPatch) -> None:
    values = containers(temporal_running=True)
    monkeypatch.setattr(recovery, "_containers", lambda _: values)
    with pytest.raises(recovery.BackupError, match="writer or ingress"):
        recovery._guard(environment())
    assert recovery._guard(environment(), temporal_running=True) == values
    values["temporal"]["state"] = {"Running": False, "OOMKilled": False, "ExitCode": 137}
    with pytest.raises(recovery.BackupError, match="cleanly"):
        recovery._guard(environment())


def test_m2_refuses_non_loopback_port(monkeypatch: pytest.MonkeyPatch) -> None:
    values = containers()
    values["postgres"]["ports"] = {"5432/tcp": [{"HostIp": "0.0.0.0", "HostPort": "35432"}]}  # noqa: S104 - rejection case
    monkeypatch.setattr(recovery, "_containers", lambda _: values)
    with pytest.raises(recovery.BackupError, match="loopback"):
        recovery._guard(environment())


def test_m2_refuses_wrong_database_or_runtime_role(monkeypatch: pytest.MonkeyPatch) -> None:
    values = containers()
    monkeypatch.setattr(recovery, "_containers", lambda _: values)
    configured = environment()
    configured.databases["gridcrew"] = configured.databases["gridcrew"].replace(
        "gridcrew_migrator", "gridcrew"
    )
    with pytest.raises(recovery.BackupError, match="endpoint/role"):
        recovery._guard(configured)


@pytest.mark.parametrize("project", ["gridcrew", "round3a", "gridcrew-m1-m2s3"])
def test_m2_refuses_out_of_scope_projects_without_docker(
    project: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = Mock()
    monkeypatch.setattr(recovery, "_docker", runner)
    with pytest.raises(recovery.BackupError, match="outside"):
        recovery._containers(project)
    runner.assert_not_called()


@pytest.mark.asyncio
async def test_m2_requires_explicit_owned_temporal_stop(tmp_path: Path) -> None:
    with pytest.raises(recovery.BackupError, match="authorization"):
        await recovery.create_backup(
            output=tmp_path / "backup", source=environment(), stop_owned_temporal=False
        )
    assert not (tmp_path / "backup").exists()


@pytest.mark.asyncio
async def test_m2_restore_requires_explicit_confirmation_before_manifest_access(
    tmp_path: Path,
) -> None:
    with pytest.raises(recovery.BackupError, match="confirmation"):
        await recovery.restore_backup(
            backup=tmp_path / "missing",
            source=environment(),
            target=environment("gridcrew-m2-s6-dr-unit-restore"),
            confirmation="yes",
            receipt=tmp_path / "receipt",
        )


@pytest.mark.parametrize("name", ["../outside.dump", "/outside.dump"])
def test_m2_refuses_traversing_archives(tmp_path: Path, name: str) -> None:
    with pytest.raises(recovery.BackupError, match="escaped"):
        recovery._archive(tmp_path, {"archive_file": name, "sha256": "bad"})


def manifest(backup: Path) -> dict[str, object]:
    value: dict[str, object] = {
        "schema": recovery.SCHEMA,
        "consistency": "verified_all_writers_stopped_temporal_stopped",
        "databases": {},
        "object_store": {"objects": []},
        "native": {"runs": [], "schedules": []},
    }
    databases: dict[str, object] = {}
    for name in recovery.DATABASE_ROLES:
        content = name.encode()
        (backup / f"{name}.dump").write_bytes(content)
        databases[name] = {
            "archive_file": f"{name}.dump",
            "sha256": hashlib.sha256(content).hexdigest(),
        }
    value["databases"] = databases
    return value


def test_m2_requires_both_temporal_archives(tmp_path: Path) -> None:
    value = manifest(tmp_path)
    databases = value["databases"]
    assert isinstance(databases, dict)
    del databases["temporal_visibility"]
    (tmp_path / "manifest.json").write_text(json.dumps(value))
    with pytest.raises(recovery.BackupError, match="incomplete"):
        recovery.load_manifest(tmp_path)


def test_m2_archive_corruption_fails_before_restore(tmp_path: Path) -> None:
    value = manifest(tmp_path)
    (tmp_path / "manifest.json").write_text(json.dumps(value))
    assert recovery.load_manifest(tmp_path) == value
    (tmp_path / "temporal.dump").write_bytes(b"corrupted")
    with pytest.raises(recovery.BackupError, match="checksum"):
        recovery.load_manifest(tmp_path)


def test_retained_media_requires_the_pinned_manifest_bytes(tmp_path: Path) -> None:
    value = manifest(tmp_path)
    encoded = json.dumps(value).encode()
    path = tmp_path / "manifest.json"
    path.write_bytes(encoded)
    pin = hashlib.sha256(encoded).hexdigest()
    assert recovery.load_manifest(tmp_path, expected_sha256=pin) == value
    path.write_bytes(encoded + b"\n")
    with pytest.raises(recovery.BackupError, match="retained manifest checksum"):
        recovery.load_manifest(tmp_path, expected_sha256=pin)


@pytest.mark.parametrize("collision", ["project", "network", "namespace"])
async def test_retained_import_refuses_target_collisions_before_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, collision: str
) -> None:
    source = environment()
    target = source if collision == "project" else environment("gridcrew-m2-s6-dr-unit-restore")
    services = containers()
    manifest_data = {
        "source_project": source.project,
        "native": {"namespace": "different" if collision == "namespace" else source.namespace},
        "service_images": services,
    }
    writer = Mock(side_effect=AssertionError("unexpected write"))
    guard = Mock(return_value=services)
    monkeypatch.setattr(recovery, "_postgres", writer)
    with pytest.raises(recovery.BackupError):
        await recovery.restore_isolated_target(
            backup=tmp_path,
            manifest=manifest_data,
            target=target,
            expected_snapshots={},
            source_networks={"gridcrew-m2-s6-dr-unit-source-net"},
            service_guard=guard,
        )
    writer.assert_not_called()
    if collision != "network":
        guard.assert_not_called()


@pytest.mark.parametrize(
    "endpoint,local", [("http://127.0.0.1:12345", True), ("https://example.org", False)]
)
def test_only_loopback_object_media_uses_a_direct_connection(
    monkeypatch: pytest.MonkeyPatch, endpoint: str, local: bool
) -> None:
    factory = Mock()
    monkeypatch.setattr(boto3, "client", factory)
    common._s3_client(endpoint, "test", "test")
    assert factory.call_args.kwargs["config"].proxies == ({} if local else None)


def test_m2_refuses_enabled_schedule_manifest(tmp_path: Path) -> None:
    value = manifest(tmp_path)
    value["native"] = {"runs": [], "schedules": [{"id": "owned", "paused": False}]}
    (tmp_path / "manifest.json").write_text(json.dumps(value))
    with pytest.raises(recovery.BackupError, match="enabled Schedule"):
        recovery.load_manifest(tmp_path)


def test_m2_private_receipt_is_exclusive_and_owner_only(tmp_path: Path) -> None:
    path = tmp_path / "receipt.json"
    recovery._private_json(path, {"task_resumption_verified": False})
    assert os.stat(path).st_mode & 0o777 == 0o600
    with pytest.raises(FileExistsError):
        recovery._private_json(path, {"task_resumption_verified": True})
    assert json.loads(path.read_text()) == {"task_resumption_verified": False}


@pytest.mark.asyncio
async def test_acl_preparation_refuses_nonempty_target_before_permission_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(recovery, "_empty_database", AsyncMock(return_value=False))
    with pytest.raises(recovery.BackupError, match="empty GridCrew"):
        await recovery._prepare_empty_gridcrew_acl(
            environment().databases["gridcrew"], expected_defaults="approved"
        )


@pytest.mark.asyncio
async def test_acl_preparation_refuses_unapproved_defaults_before_permission_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(recovery, "_empty_database", AsyncMock(return_value=True))
    monkeypatch.setattr(
        recovery,
        "database_snapshot",
        AsyncMock(return_value={"catalogue_sha256": {"defaults": "foreign"}}),
    )
    with pytest.raises(recovery.BackupError, match="approved source bootstrap"):
        await recovery._prepare_empty_gridcrew_acl(
            environment().databases["gridcrew"], expected_defaults="approved"
        )


def test_m2_approved_mirror_has_exact_same_locked_digest(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    mirror = DEFAULT_POSTGRES_IMAGE.replace(
        "postgres:", "public.ecr.aws/docker/library/postgres:", 1
    )
    monkeypatch.setenv("GRIDCREW_POSTGRES_CLIENT_IMAGE", mirror)
    runner = Mock(return_value=CompletedProcess([], 0))
    monkeypatch.setattr("scripts.m2_backup_restore.subprocess.run", runner)
    recovery._postgres(
        value=environment().databases["gridcrew"],
        tool="pg_dump",
        directory=tmp_path,
        name="gridcrew",
    )
    assert mirror in runner.call_args.args[0]
    assert mirror.split("@sha256:")[1] == DEFAULT_POSTGRES_IMAGE.split("@sha256:")[1]
