"""Real four-database/native History partial gate; not four-state Task recovery."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from temporalio.api.workflowservice.v1 import DescribeNamespaceRequest
from temporalio.client import (
    Client,
    Schedule,
    ScheduleActionStartWorkflow,
    ScheduleIntervalSpec,
    ScheduleSpec,
    ScheduleState,
)
from temporalio.worker import Replayer, Worker

from scripts import m1_backup_restore as common
from scripts import m2_backup_restore as recovery
from scripts.verification_support import jwt_subject, load_env_file, service_access_token
from scripts.verify_m2_persistence_restore import compose
from tests.integration.m2_persistence_probe import OwnedPersistenceRestoreProbeWorkflow
from tests.integration.m2_restore_readiness import wait_for_owned_restore_poller

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]


def configured(values: dict[str, str]) -> recovery.Environment:
    passwords = {
        "gridcrew": "GRIDCREW_MIGRATION_POSTGRES_PASSWORD",
        "keycloak": "GRIDCREW_KEYCLOAK_POSTGRES_PASSWORD",
        "temporal": "GRIDCREW_TEMPORAL_POSTGRES_PASSWORD",
        "temporal_visibility": "GRIDCREW_TEMPORAL_POSTGRES_PASSWORD",
    }
    port = values["GRIDCREW_POSTGRES_PORT"]
    return recovery.Environment(
        project=values["GRIDCREW_COMPOSE_PROJECT_NAME"],
        databases={
            name: f"postgresql+asyncpg://{role}:{values[passwords[name]]}@127.0.0.1:{port}/{name}"
            for name, role in recovery.DATABASE_ROLES.items()
        },
        admin_url=f"postgresql+asyncpg://postgres:{values['GRIDCREW_POSTGRES_ADMIN_PASSWORD']}@127.0.0.1:{port}/postgres",
        endpoint=f"http://127.0.0.1:{values['GRIDCREW_S3_PORT']}",
        access_key=values["GRIDCREW_S3_ACCESS_KEY"],
        secret_key=values["GRIDCREW_S3_SECRET_KEY"],
        bucket=values["GRIDCREW_S3_BUCKET"],
        namespace=values["GRIDCREW_TEMPORAL_NAMESPACE"],
    )


async def _permissions(value: str) -> dict[str, bool]:
    engine = common._database_engine(value)
    try:
        async with engine.connect() as connection:
            result = await connection.execute(
                text(
                    "SELECT has_table_privilege('gridcrew','evidence','UPDATE') AS evidence_update,"
                    "has_table_privilege('gridcrew','task_commands','UPDATE') AS command_update,"
                    "has_table_privilege('gridcrew','schedule_revisions','UPDATE') "
                    "AS revision_update,"
                    "has_table_privilege('gridcrew','task_deliverables','DELETE') "
                    "AS deliverable_delete,"
                    "has_table_privilege('gridcrew','tasks','INSERT') AS task_insert"
                )
            )
            return {name: bool(value) for name, value in result.mappings().one().items()}
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_real_four_database_acl_history_restore(monkeypatch: pytest.MonkeyPatch) -> None:
    required = [
        os.environ.get(key)
        for key in (
            "GRIDCREW_M2_DR_SOURCE_ENV",
            "GRIDCREW_M2_DR_TARGET_ENV",
            "GRIDCREW_M2_DR_PRIVATE_DIRECTORY",
        )
    ]
    if not all(required):
        pytest.fail("owned persistence gate prerequisites are required; not skipped")
    source_path, target_path, directory = (Path(str(value)) for value in required)
    assert source_path.parent == target_path.parent == directory
    assert directory.stat().st_mode & 0o077 == 0
    source_values, target_values = load_env_file(source_path), load_env_file(target_path)
    source, target = configured(source_values), configured(target_values)
    assert source.project != target.project
    assert recovery.PROJECT_PATTERN.fullmatch(source.project)
    assert recovery.PROJECT_PATTERN.fullmatch(target.project)
    monkeypatch.setenv("GRIDCREW_DATABASE_URL", source.databases["gridcrew"])
    config = Config(str(ROOT / "migrations/alembic.ini"))
    await asyncio.to_thread(command.upgrade, config, "head")
    permissions = await _permissions(source.databases["gridcrew"])
    assert permissions == {
        "evidence_update": False,
        "command_update": False,
        "revision_update": False,
        "deliverable_delete": False,
        "task_insert": True,
    }
    source_token = await asyncio.to_thread(service_access_token, source_values)
    source_subject = jwt_subject(source_token)
    client = source.client()
    await asyncio.to_thread(client.create_bucket, Bucket=source.bucket)
    payload = b"owned M2 persistence probe; not a business Artifact\n" + uuid4().bytes
    key = "technical-persistence-probe.bin"
    checksum = hashlib.sha256(payload).hexdigest()
    await asyncio.to_thread(
        client.put_object,
        Bucket=source.bucket,
        Key=key,
        Body=payload,
        ContentType="application/octet-stream",
        Metadata={"sha256": checksum},
    )
    temporal = await Client.connect(f"127.0.0.1:{source_values['GRIDCREW_M2_DR_TEMPORAL_PORT']}")
    queue = "owned-persistence-" + uuid4().hex
    completed_id, waiting_id, schedule_id = ("owned-persistence-" + uuid4().hex for _ in range(3))
    async with Worker(temporal, task_queue=queue, workflows=[OwnedPersistenceRestoreProbeWorkflow]):
        completed = await temporal.start_workflow(
            OwnedPersistenceRestoreProbeWorkflow.run, "complete", id=completed_id, task_queue=queue
        )
        assert await completed.result() == "original-run:complete"
        waiting = await temporal.start_workflow(
            OwnedPersistenceRestoreProbeWorkflow.run, "waiting", id=waiting_id, task_queue=queue
        )
        async with asyncio.timeout(30):
            assert await waiting.query(OwnedPersistenceRestoreProbeWorkflow.state) == "waiting"
        completed_history = await completed.fetch_history()
        waiting_history = await waiting.fetch_history()
        completed_run, waiting_run = completed.result_run_id, waiting.result_run_id
        assert completed_run and waiting_run
    schedule = await temporal.create_schedule(
        schedule_id,
        Schedule(
            action=ScheduleActionStartWorkflow(
                OwnedPersistenceRestoreProbeWorkflow.run,
                "scheduled",
                id="owned-scheduled-probe-" + uuid4().hex,
                task_queue=queue,
            ),
            spec=ScheduleSpec(intervals=[ScheduleIntervalSpec(every=timedelta(hours=1))]),
            state=ScheduleState(paused=True, note="owned persistence probe; do not enable"),
        ),
    )
    before_description = await schedule.describe()
    assert before_description.schedule.state.paused and before_description.info.num_actions == 0
    # Wait for the actual visibility index; no synthetic rows/history.
    async with asyncio.timeout(30):
        while True:
            visible = {item.id async for item in temporal.list_workflows()}
            if {completed_id, waiting_id}.issubset(visible):
                break
            await asyncio.sleep(0.1)
    await asyncio.to_thread(compose, source_path, source_values, "stop", "keycloak")
    manifest = await recovery.create_backup(
        output=directory / "backup", source=source, stop_owned_temporal=True
    )
    assert set(manifest["databases"]) == set(recovery.DATABASE_ROLES)
    assert manifest["native"]["schedules"] == [{"id": schedule_id, "paused": True}]
    assert {completed_id, waiting_id}.issubset(
        {item["workflow_id"] for item in manifest["native"]["runs"]}
    )
    assert not manifest["task_resumption_verified"]
    manifest_text = json.dumps(manifest)
    for credential in (
        source.access_key,
        source.secret_key,
        source_token,
        source_values["GRIDCREW_POSTGRES_ADMIN_PASSWORD"],
    ):
        assert credential not in manifest_text
    result = await recovery.restore_backup(
        backup=directory / "backup",
        source=source,
        target=target,
        confirmation=recovery.CONFIRMATION,
        receipt=directory / "persistent-receipt.json",
    )
    assert result["four_database_content_and_acl_hashes_verified"]
    assert not result["task_resumption_verified"] and not result["business_rto_verified"]
    assert await _permissions(target.databases["gridcrew"]) == permissions
    with pytest.raises(recovery.BackupError, match="must be empty"):
        await recovery.restore_backup(
            backup=directory / "backup",
            source=source,
            target=target,
            confirmation=recovery.CONFIRMATION,
            receipt=directory / "second-receipt.json",
        )
    assert not (directory / "second-receipt.json").exists()
    # Never run schema/namespace/realm bootstrap again over the restored native stores.
    await asyncio.to_thread(
        compose,
        target_path,
        target_values,
        "up",
        "-d",
        "--no-deps",
        "--wait",
        "--wait-timeout",
        "180",
        "temporal",
        "keycloak",
    )
    native_instance = (await asyncio.to_thread(recovery._containers, target.project))["temporal"]
    assert native_instance["restart_count"] == 0
    restored_token = await asyncio.to_thread(service_access_token, target_values)
    assert jwt_subject(restored_token) == source_subject
    assert restored_token != source_token
    restored = await Client.connect(f"127.0.0.1:{target_values['GRIDCREW_M2_DR_TEMPORAL_PORT']}")
    namespace = await restored.workflow_service.describe_namespace(
        DescribeNamespaceRequest(namespace=target.namespace)
    )
    assert namespace.namespace_info.id == manifest["native"]["namespace_id"]
    restored_completed = restored.get_workflow_handle(completed_id, run_id=completed_run)
    restored_waiting = restored.get_workflow_handle(waiting_id, run_id=waiting_run)
    assert (await restored_completed.fetch_history()).to_json() == completed_history.to_json()
    assert (await restored_waiting.fetch_history()).to_json() == waiting_history.to_json()
    assert await restored_completed.result() == "original-run:complete"
    resumed_started = asyncio.get_running_loop().time()
    identity = "s6-owned-restore-" + uuid4().hex
    async with Worker(
        restored,
        task_queue=queue,
        workflows=[OwnedPersistenceRestoreProbeWorkflow],
        identity=identity,
    ):
        native_ready_seconds = await wait_for_owned_restore_poller(
            restored, queue=queue, identity=identity
        )
        assert await restored_waiting.query(OwnedPersistenceRestoreProbeWorkflow.state) == "waiting"
        await restored_waiting.signal(OwnedPersistenceRestoreProbeWorkflow.release)
        async with asyncio.timeout(30):
            assert await restored_waiting.result() == "original-run:waiting"
    probe_resume_seconds = asyncio.get_running_loop().time() - resumed_started
    final_history = await restored_waiting.fetch_history()
    replayer = Replayer(workflows=[OwnedPersistenceRestoreProbeWorkflow])
    await replayer.replay_workflow(completed_history)
    await replayer.replay_workflow(final_history)
    after_schedule = await restored.get_schedule_handle(schedule_id).describe()
    assert after_schedule.schedule.state.paused and after_schedule.info.num_actions == 0
    restored_object = await asyncio.to_thread(
        target.client().get_object, Bucket=target.bucket, Key=key
    )
    assert bytes(restored_object["Body"].read()) == payload
    assert restored_object["Metadata"] == {"sha256": checksum}
    # SQL/bytes remain unchanged on the stopped source even after target native resume.
    await recovery._no_clients(source)
    source_services = await asyncio.to_thread(recovery._guard, source)
    final_native = (await asyncio.to_thread(recovery._containers, target.project))["temporal"]
    assert final_native["restart_count"] == 0
    assert final_native["state"]["StartedAt"] == native_instance["state"]["StartedAt"]
    for name, value in source.databases.items():
        assert await recovery.database_snapshot(value) == manifest["databases"][name]["snapshot"]
    for database_environment in (source, target):
        engine = common._database_engine(database_environment.databases["gridcrew"])
        try:
            async with engine.connect() as connection:
                assert await connection.scalar(text("SELECT count(*) FROM tasks")) == 0
        finally:
            await engine.dispose()
    reference = {
        "gate": "S6 partial native persistence, not four-state Task recovery",
        "source_project": source.project,
        "target_project": target.project,
        "backup_id": manifest["backup_id"],
        "cut_seconds": manifest["cut_duration_seconds"],
        "persistent_restore_seconds": result["persistent_restore_seconds"],
        "native_membership_retire_seconds": result["native_membership_retire_seconds"],
        "native_probe_resume_seconds": probe_resume_seconds,
        "native_poller_ready_seconds": native_ready_seconds,
        "target_temporal_restart_count": final_native["restart_count"],
        "namespace": target.namespace,
        "namespace_id": namespace.namespace_info.id,
        "completed_probe": {"workflow_id": completed_id, "run_id": completed_run},
        "waiting_probe": {"workflow_id": waiting_id, "run_id": waiting_run},
        "schedule_id": schedule_id,
        "schedule_paused": True,
        "schedule_actions": 0,
        "same_original_native_runs_restored_and_replayed": True,
        "database_acl_checks": permissions,
        "s3_technical_object_sha256": checksum,
        "fresh_restored_service_oidc_subject_verified": True,
        "source_temporal_stopped": not source_services["temporal"]["state"]["Running"],
        "gridcrew_business_tasks": 0,
        "four_state_business_gate_passed": False,
        "s6_passed": False,
        "candidate_commit": None,
    }
    recovery._private_json(directory / "partial-native-reference.json", reference)
    print(json.dumps(reference, sort_keys=True))
