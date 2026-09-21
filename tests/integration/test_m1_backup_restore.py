from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from scripts.m1_backup_restore import (
    EMPTY_TARGET_CONFIRMATION,
    BackupError,
    create_backup,
    restore_backup,
)


def _required_test_environment(monkeypatch: pytest.MonkeyPatch) -> str | None:
    names = (
        "GRIDCREW_BACKUP_GRIDCREW_DATABASE_URL",
        "GRIDCREW_BACKUP_KEYCLOAK_DATABASE_URL",
        "GRIDCREW_BACKUP_S3_ENDPOINT",
        "GRIDCREW_BACKUP_S3_ACCESS_KEY",
        "GRIDCREW_BACKUP_S3_SECRET_KEY",
        "GRIDCREW_BACKUP_S3_BUCKET",
        "GRIDCREW_RESTORE_GRIDCREW_DATABASE_URL",
        "GRIDCREW_RESTORE_KEYCLOAK_DATABASE_URL",
        "GRIDCREW_RESTORE_S3_ENDPOINT",
        "GRIDCREW_RESTORE_S3_ACCESS_KEY",
        "GRIDCREW_RESTORE_S3_SECRET_KEY",
        "GRIDCREW_RESTORE_S3_BUCKET",
    )
    if any(not os.environ.get(name) for name in names):
        pytest.skip("isolated source and empty restore PostgreSQL/S3 settings are required")
    source_gridcrew = os.environ["GRIDCREW_BACKUP_GRIDCREW_DATABASE_URL"]
    target_gridcrew = os.environ["GRIDCREW_RESTORE_GRIDCREW_DATABASE_URL"]
    if "gridcrew" not in source_gridcrew or source_gridcrew == target_gridcrew:
        pytest.fail("backup integration requires distinct GridCrew source and restore endpoints")
    source_object_space = (
        os.environ["GRIDCREW_BACKUP_S3_ENDPOINT"],
        os.environ["GRIDCREW_BACKUP_S3_BUCKET"],
    )
    target_object_space = (
        os.environ["GRIDCREW_RESTORE_S3_ENDPOINT"],
        os.environ["GRIDCREW_RESTORE_S3_BUCKET"],
    )
    if source_object_space == target_object_space:
        pytest.fail("backup integration requires a distinct restore object space")
    image = os.environ.get("GRIDCREW_TEST_POSTGRES_CLIENT_IMAGE")
    if image:
        monkeypatch.setenv("GRIDCREW_POSTGRES_CLIENT_IMAGE", image)
    return os.environ.get("GRIDCREW_BACKUP_DOCKER_NETWORK")


@pytest.mark.integration
async def test_coordinated_backup_restores_only_to_empty_isolated_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docker_network = _required_test_environment(monkeypatch)
    backup = tmp_path / "m1-backup"
    receipt_path = tmp_path / "restore-receipt.json"

    manifest = await create_backup(
        output=backup,
        environment_id=os.environ.get("GRIDCREW_M1_BACKUP_SOURCE_ID", "m1-round6-source"),
        writes_stopped=True,
        docker_network=docker_network,
    )
    serialized = json.dumps(manifest, sort_keys=True)
    for secret_variable in (
        "GRIDCREW_BACKUP_S3_SECRET_KEY",
        "GRIDCREW_BACKUP_S3_ACCESS_KEY",
    ):
        assert os.environ[secret_variable] not in serialized
    assert manifest["consistency"] == "coordinated_writes_stopped"
    databases = manifest["databases"]
    assert isinstance(databases, dict)
    assert databases["gridcrew"]["schema_version"] is not None
    assert databases["keycloak"]["table_count"] > 0

    receipt = await restore_backup(
        backup=backup,
        target_environment_id=os.environ.get(
            "GRIDCREW_M1_BACKUP_TARGET_ID", "m1-round6-isolated-restore"
        ),
        confirmation=EMPTY_TARGET_CONFIRMATION,
        receipt=receipt_path,
        docker_network=docker_network,
    )
    assert receipt["object_checksums_verified"] is True
    assert receipt["credential_values_written_to_manifest"] is False
    assert receipt["temporal_business_history_restored"] is False
    assert receipt_path.is_file()

    engine = create_async_engine(os.environ["GRIDCREW_RESTORE_GRIDCREW_DATABASE_URL"])
    try:
        async with engine.connect() as connection:
            orphaned_links = await connection.scalar(
                text(
                    "SELECT count(*) FROM artifact_evidence_links links "
                    "LEFT JOIN artifact_versions versions ON "
                    "versions.tenant_id = links.tenant_id "
                    "AND versions.artifact_id = links.artifact_id "
                    "AND versions.version = links.artifact_version "
                    "LEFT JOIN evidence ON evidence.tenant_id = links.tenant_id "
                    "AND evidence.id = links.evidence_id "
                    "WHERE versions.artifact_id IS NULL OR evidence.id IS NULL"
                )
            )
            outbox_duplicates = await connection.scalar(
                text(
                    "SELECT count(*) - count(DISTINCT (tenant_id, idempotency_key)) "
                    "FROM outbox_events"
                )
            )
            inbox_duplicates = await connection.scalar(
                text(
                    "SELECT count(*) - count(DISTINCT (tenant_id, consumer_name, event_id)) "
                    "FROM inbox_receipts"
                )
            )
            evidence_count = await connection.scalar(text("SELECT count(*) FROM evidence"))
            audit_count = await connection.scalar(text("SELECT count(*) FROM audit_events"))
        assert orphaned_links == 0
        assert outbox_duplicates == 0
        assert inbox_duplicates == 0
        assert int(evidence_count or 0) > 0
        assert int(audit_count or 0) > 0
    finally:
        await engine.dispose()

    with pytest.raises(BackupError, match="must contain no user tables"):
        await restore_backup(
            backup=backup,
            target_environment_id="m1-round6-second-restore",
            confirmation=EMPTY_TARGET_CONFIRMATION,
            receipt=tmp_path / "second-receipt.json",
            docker_network=docker_network,
        )
