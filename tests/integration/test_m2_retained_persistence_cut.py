"""Resume only the first explicitly recorded S6 native cut into a new empty target.

The failed target and original cut remain untouched. This is not discovery,
business Task recovery, or the fresh-environment persistence gate.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import text
from temporalio.api.workflowservice.v1 import DescribeNamespaceRequest
from temporalio.client import Client, WorkflowHistory
from temporalio.worker import Replayer, Worker

from scripts import m1_backup_restore as common
from scripts import m2_backup_restore as recovery
from scripts.verification_support import jwt_subject, load_env_file, service_access_token
from scripts.verify_m2_persistence_restore import compose
from tests.integration.m2_persistence_probe import OwnedPersistenceRestoreProbeWorkflow
from tests.integration.m2_restore_readiness import wait_for_owned_restore_poller
from tests.integration.test_m2_persistence_restore import _permissions, configured

pytestmark = pytest.mark.integration
SOURCE = "gridcrew-m2-s6-dr-d7a28d101b6c-source"
BACKUP_ID = "3d3b6be9-d382-41d6-bc84-94cbff1c7311"
RUNS = {
    "owned-persistence-066f07b85b5242309f21a5f28e051f62": "01a0ebc1-3e0b-75bf-a420-da9b277e4b5f",
    "owned-persistence-25b066c77ff8439991a61196f31a736f": "01a0ebc1-3e24-7202-9745-9645dcb5f912",
}
SCHEDULE = "owned-persistence-5eb134392faf4b04826093eeffeb2efd"


@pytest.mark.asyncio
async def test_resume_exact_retained_native_cut_without_reseeding() -> None:
    source_path = Path(os.environ["GRIDCREW_M2_DR_SOURCE_ENV"])
    target_path = Path(os.environ["GRIDCREW_M2_DR_TARGET_ENV"])
    directory = Path(os.environ["GRIDCREW_M2_DR_PRIVATE_DIRECTORY"])
    assert source_path.parent == target_path.parent == directory
    source_values, target_values = load_env_file(source_path), load_env_file(target_path)
    source, target = configured(source_values), configured(target_values)
    assert source.project == SOURCE
    assert target.project.startswith("gridcrew-m2-s6-dr-d7a28d101b6c-restore-")
    manifest = recovery.load_manifest(directory / "backup")
    assert manifest["backup_id"] == BACKUP_ID
    assert {item["workflow_id"]: item["run_id"] for item in manifest["native"]["runs"]} == RUNS
    assert manifest["native"]["schedules"] == [{"id": SCHEDULE, "paused": True}]
    await recovery._no_clients(source)
    await asyncio.to_thread(recovery._guard, source)
    histories = {
        item["status"]: WorkflowHistory.from_json(
            item["workflow_id"], (directory / "backup" / item["history_file"]).read_text()
        )
        for item in manifest["native"]["runs"]
    }
    assert set(histories) == {"RUNNING", "COMPLETED"}
    start = histories["RUNNING"].events[0].workflow_execution_started_event_attributes
    assert start.workflow_type.name == "OwnedPersistenceRestoreProbeWorkflow"
    queue = start.task_queue.name
    source_engine = common._database_engine(source.databases["keycloak"])
    try:
        async with source_engine.connect() as connection:
            subject = await connection.scalar(
                text(
                    "SELECT u.id FROM user_entity u JOIN client c "
                    "ON c.id=u.service_account_client_link "
                    "WHERE c.client_id='gridcrew-local-service'"
                )
            )
            assert isinstance(subject, str)
    finally:
        await source_engine.dispose()
    permissions = await _permissions(source.databases["gridcrew"])
    assert permissions == {
        "evidence_update": False,
        "command_update": False,
        "revision_update": False,
        "deliverable_delete": False,
        "task_insert": True,
    }
    receipt = directory / (target.project + "-receipt.json")
    result = await recovery.restore_backup(
        backup=directory / "backup",
        source=source,
        target=target,
        confirmation=recovery.CONFIRMATION,
        receipt=receipt,
    )
    assert result["four_database_content_and_acl_hashes_verified"]
    assert await _permissions(target.databases["gridcrew"]) == permissions
    with pytest.raises(recovery.BackupError, match="must be empty"):
        await recovery.restore_backup(
            backup=directory / "backup",
            source=source,
            target=target,
            confirmation=recovery.CONFIRMATION,
            receipt=directory / (target.project + "-refused.json"),
        )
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
    token = await asyncio.to_thread(service_access_token, target_values)
    assert jwt_subject(token) == subject
    client = await Client.connect(f"127.0.0.1:{target_values['GRIDCREW_M2_DR_TEMPORAL_PORT']}")
    namespace = await client.workflow_service.describe_namespace(
        DescribeNamespaceRequest(namespace="default")
    )
    assert namespace.namespace_info.id == manifest["native"]["namespace_id"]
    running, closed = histories["RUNNING"], histories["COMPLETED"]
    waiting = client.get_workflow_handle(running.workflow_id, run_id=RUNS[running.workflow_id])
    completed = client.get_workflow_handle(closed.workflow_id, run_id=RUNS[closed.workflow_id])
    assert (await waiting.fetch_history()).to_json() == running.to_json()
    assert (await completed.fetch_history()).to_json() == closed.to_json()
    assert await completed.result() == "original-run:complete"
    started = asyncio.get_running_loop().time()
    identity = "s6-owned-restore-" + uuid4().hex
    async with Worker(
        client,
        task_queue=queue,
        workflows=[OwnedPersistenceRestoreProbeWorkflow],
        identity=identity,
    ):
        native_ready_seconds = await wait_for_owned_restore_poller(
            client, queue=queue, identity=identity
        )
        assert await waiting.query(OwnedPersistenceRestoreProbeWorkflow.state) == "waiting"
        await waiting.signal(OwnedPersistenceRestoreProbeWorkflow.release)
        async with asyncio.timeout(30):
            assert await waiting.result() == "original-run:waiting"
    elapsed = asyncio.get_running_loop().time() - started
    replayer = Replayer(workflows=[OwnedPersistenceRestoreProbeWorkflow])
    await replayer.replay_workflow(closed)
    await replayer.replay_workflow(await waiting.fetch_history())
    schedule = await client.get_schedule_handle(SCHEDULE).describe()
    assert schedule.schedule.state.paused and schedule.info.num_actions == 0
    objects = manifest["object_store"]["objects"]
    await asyncio.to_thread(common._verify_restored_s3, target.client(), target.bucket, objects)
    await asyncio.to_thread(common._verify_restored_s3, source.client(), source.bucket, objects)
    await recovery._no_clients(source)
    await asyncio.to_thread(recovery._guard, source)
    for name, value in source.databases.items():
        assert await recovery.database_snapshot(value) == manifest["databases"][name]["snapshot"]
    for environment in (source, target):
        engine = common._database_engine(environment.databases["gridcrew"])
        try:
            async with engine.connect() as connection:
                assert await connection.scalar(text("SELECT count(*) FROM tasks")) == 0
        finally:
            await engine.dispose()
    reference = {
        "gate": "retained native cut only; not fresh full gate or business recovery",
        "source_project": source.project,
        "target_project": target.project,
        "backup_id": BACKUP_ID,
        "namespace_id": namespace.namespace_info.id,
        "original_native_runs": RUNS,
        "cut_seconds": manifest["cut_duration_seconds"],
        "persistent_restore_seconds": result["persistent_restore_seconds"],
        "native_probe_resume_seconds": elapsed,
        "native_poller_ready_seconds": native_ready_seconds,
        "schedule_id": SCHEDULE,
        "schedule_actions": 0,
        "schedule_paused": True,
        "exact_four_database_content_and_effective_acl_verified": True,
        "source_unchanged_stopped": True,
        "original_manifest_unchanged": True,
        "original_manifest_sha256": hashlib.sha256(
            (directory / "backup/manifest.json").read_bytes()
        ).hexdigest(),
        "fresh_service_oidc_matches_original_identity": True,
        "original_probe_histories_replayed": True,
        "gridcrew_business_tasks": 0,
        "four_state_business_gate_passed": False,
        "s6_passed": False,
        "candidate_commit": None,
    }
    recovery._private_json(directory / (target.project + "-reference.json"), reference)
    print(json.dumps(reference, sort_keys=True))
