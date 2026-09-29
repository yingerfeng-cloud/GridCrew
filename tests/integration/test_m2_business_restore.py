"""Real original four-state Task cut, empty restoration and authorized continuation."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import platform
import time
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from gridcrew_contracts import TaskWorkflowResult
from gridcrew_object_store import S3ObjectStore
from gridcrew_temporal_workflows import (
    DATA_CONVERTER,
    TASK_WORKFLOW_TASK_QUEUE,
    DigitalEmployeeTaskWorkflow,
    HumanApprovalWorkflow,
    ScheduledEmployeeWorkflow,
)
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.api.workflowservice.v1 import DescribeNamespaceRequest
from temporalio.client import Client, WorkflowFailureError, WorkflowHistory
from temporalio.exceptions import CancelledError
from temporalio.worker import Replayer

from scripts import m1_backup_restore as common
from scripts import m2_backup_restore as recovery
from scripts.verification_support import load_env_file
from scripts.verify_m2_persistence_restore import compose
from tests.integration.m2_business_dr_support import (
    BUILD_ID,
    BusinessWorkers,
    HumanHttp,
    api_harness,
    login_human,
    seed_owned_source,
    settings_for,
    wait_phase,
)
from tests.integration.m2_native_history_equivalence import assert_exact_original_history
from tests.integration.m2_restore_readiness import wait_for_owned_restore_poller
from tests.integration.test_m2_persistence_restore import configured
from tests.integration.test_m2_task_compensation import _FailedUntilReleased, _PausedRecordControl

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]
IMMUTABLE_TABLES = (
    "tasks",
    "task_input_artifacts",
    "task_deliverables",
    "employee_releases",
    "employee_release_policy_references",
    "artifact_versions",
    "evidence",
    "input_revisions",
    "input_revision_artifacts",
    "approvals",
    "approval_decisions",
    "audit_events",
)
COMMAND_EFFECT_TABLES = (
    "task_commands",
    "approval_decisions",
    "input_revisions",
    "task_deliverables",
    "artifact_versions",
    "evidence",
    "compensation_receipts",
)


async def fact_hashes(settings: Any, tenant: UUID, tables: tuple[str, ...]) -> dict[str, set[str]]:
    """Hash full exact tenant rows; no raw input/audit contents leave the client."""
    assert set(tables) <= set(IMMUTABLE_TABLES + COMMAND_EFFECT_TABLES)
    engine = create_async_engine(settings.database_url.get_secret_value())
    try:
        async with engine.connect() as connection:
            result: dict[str, set[str]] = {}
            for name in tables:
                rows = await connection.execute(
                    text(
                        f'SELECT row_to_json(t)::text FROM public."{name}" t '  # noqa: S608 - finite whitelist above
                        "WHERE tenant_id=:tenant"
                    ),
                    {"tenant": tenant},
                )
                result[name] = {hashlib.sha256(str(row[0]).encode()).hexdigest() for row in rows}
            return result
    finally:
        await engine.dispose()


async def task_phase(http: HumanHttp, task: dict[str, Any], phase: str) -> dict[str, Any]:
    async with asyncio.timeout(60):
        while True:
            result = await http.get(f"/api/v1/tasks/{task['id']}")
            if (result.get("execution") or {}).get("state") == phase:
                return result
            await asyncio.sleep(0.1)


async def first_approval(http: HumanHttp, task_id: str) -> dict[str, Any]:
    async with asyncio.timeout(30):
        while True:
            items = (await http.get("/api/v1/approvals"))["items"]
            matches = [value for value in items if value["task_id"] == task_id]
            if matches:
                return dict(matches[0])
            await asyncio.sleep(0.1)


async def outcome(client: Client, task: dict[str, Any]) -> TaskWorkflowResult:
    async with asyncio.timeout(60):
        return cast(
            TaskWorkflowResult,
            await client.get_workflow_handle(
                task["execution"]["workflow_id"], result_type=TaskWorkflowResult
            ).result(),
        )


async def check_bytes(settings: Any, tasks: dict[str, dict[str, Any]]) -> dict[str, str]:
    objects = S3ObjectStore(settings)
    engine = create_async_engine(settings.database_url.get_secret_value())
    result: dict[str, str] = {}
    try:
        async with engine.connect() as connection:
            for name, task in tasks.items():
                for delivered in task["deliverables"]:
                    row = (
                        (
                            await connection.execute(
                                text(
                                    "SELECT v.object_key,v.checksum,"
                                    "e.checksum AS evidence_checksum,e.verification_details "
                                    "FROM artifact_versions v JOIN evidence e ON e.id=:evidence "
                                    "AND e.tenant_id=v.tenant_id WHERE v.tenant_id=:tenant "
                                    "AND v.artifact_id=:artifact AND v.version=:version"
                                ),
                                {
                                    "evidence": UUID(delivered["evidence_id"]),
                                    "tenant": UUID(task["tenant_id"]),
                                    "artifact": UUID(delivered["artifact_id"]),
                                    "version": delivered["artifact_version"],
                                },
                            )
                        )
                        .mappings()
                        .one()
                    )
                    content = await asyncio.to_thread(objects.get_bytes, row["object_key"])
                    digest = hashlib.sha256(content).hexdigest()
                    assert (
                        digest
                        == delivered["checksum"]
                        == row["checksum"]
                        == row["evidence_checksum"]
                    )
                    document = json.loads(content)
                    assert (
                        document["source_checksum"]
                        == row["verification_details"]["source_checksum"]
                    )
                    result[name] = digest
    finally:
        await engine.dispose()
    return result


@pytest.mark.asyncio
async def test_original_business_tasks_restore_continue_without_duplicate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_name = os.environ.get("GRIDCREW_M2_DR_SOURCE_ENV")
    target_name = os.environ.get("GRIDCREW_M2_DR_TARGET_ENV")
    private_name = os.environ.get("GRIDCREW_M2_DR_PRIVATE_DIRECTORY")
    if not all((source_name, target_name, private_name)):
        pytest.fail("owned four-state business recovery prerequisites required, not skipped")
    source_path, target_path, directory = (
        Path(str(value)) for value in (source_name, target_name, private_name)
    )
    assert source_path.parent == target_path.parent == directory
    assert directory.stat().st_mode & 0o077 == 0
    source_values, target_values = load_env_file(source_path), load_env_file(target_path)
    source, target = configured(source_values), configured(target_values)
    assert source.project != target.project
    assert source_values["GRIDCREW_OIDC_ISSUER"] == target_values["GRIDCREW_OIDC_ISSUER"]
    source_settings, target_settings = settings_for(source_values), settings_for(target_values)
    monkeypatch.setenv("GRIDCREW_DATABASE_URL", source.databases["gridcrew"])
    await asyncio.to_thread(command.upgrade, Config(str(ROOT / "migrations/alembic.ini")), "head")
    migration = create_async_engine(source.databases["gridcrew"])
    try:
        ids, checksum = await seed_owned_source(migration, source_settings, source_values)
    finally:
        await migration.dispose()
    client = await Client.connect(
        source_settings.temporal_address, namespace=source.namespace, data_converter=DATA_CONVERTER
    )
    tasks: dict[str, dict[str, Any]] = {}
    source_states: dict[str, dict[str, Any]] = {}
    async with api_harness(source_settings) as (app, stack):
        owner = await login_human(stack, app, source_settings, source_values, admin=False)
        approver = await login_human(stack, app, source_settings, source_values, admin=True)
        assert owner.principal == str(ids["owner"]) and approver.principal == str(ids["approver"])
        original_cookie_hashes = (owner.cookie_hash, approver.cookie_hash)
        for name in ("completed", "waiting_input", "waiting_approval", "compensation_pending"):
            approval = name in {"waiting_input", "waiting_approval"}
            tasks[name] = await owner.post(
                "/api/v1/tasks",
                {
                    "business_key": "owned-dr-" + name.replace("_", "-") + "-" + uuid4().hex,
                    "workspace_id": str(ids["workspace"]),
                    "employee_release_id": str(ids["release"]),
                    "goal": "Verify actual restored input bytes",
                    "risk_level": "low",
                    "artifact_id": str(ids["artifact"]),
                    "artifact_version": 1,
                    "expected_checksum": checksum,
                    "require_approval": approval,
                    "approver_principal_id": str(ids["approver"]) if approval else None,
                    "reason": "S6 original owned four-state recovery",
                },
                idempotency="owned-dr-create-" + uuid4().hex,
            )
        recovery._private_json(
            directory / "accepted-business-tasks.json",
            {
                "tasks": tasks,
                "ids": {key: str(value) for key, value in ids.items()},
                "input_checksum": checksum,
            },
        )
        async with BusinessWorkers(
            source_settings, client, fault_task=UUID(tasks["compensation_pending"]["id"])
        ) as workers:
            assert (await workers.dispatch.run_once("owned-dr-source-start")).acknowledged == 4
            for name in tasks:
                tasks[name] = await owner.get(f"/api/v1/tasks/{tasks[name]['id']}")
                assert tasks[name]["execution"] is not None
            recovery._private_json(directory / "started-business-tasks.json", {"tasks": tasks})
            await outcome(client, tasks["completed"])
            await workers.dispatch.reconcile_closed()
            tasks["completed"] = await task_phase(owner, tasks["completed"], "completed")
            for name in ("waiting_input", "waiting_approval"):
                await wait_phase(
                    client, tasks[name]["execution"]["workflow_id"], "waiting_approval"
                )
            requested = await first_approval(approver, tasks["waiting_input"]["id"])
            await approver.post(
                f"/api/v1/approvals/{requested['id']}/rounds/1/decisions",
                {
                    "command_id": str(uuid4()),
                    "decision": "changes_requested",
                    "reason": "Original input context requested before cut",
                },
            )
            assert (
                await workers.commands.run_once("owned-dr-source-return-input")
            ).acknowledged == 1
            await wait_phase(
                client, tasks["waiting_input"]["execution"]["workflow_id"], "waiting_input"
            )
            assert isinstance(workers.control, _PausedRecordControl)
            async with asyncio.timeout(30):
                await workers.control.record_started.wait()
            pending = await owner.get(f"/api/v1/tasks/{tasks['compensation_pending']['id']}")
            assert len(pending["deliverables"]) == 1
            await owner.post(
                f"/api/v1/tasks/{pending['id']}/cancel-requests",
                {
                    "command_id": str(uuid4()),
                    "expected_projection_version": pending["execution"]["chain_sequence"],
                    "reason": "Actual post-delivery cancellation; compensation unavailable",
                },
            )
            assert (await workers.commands.run_once("owned-dr-source-cancel")).acknowledged == 1
            await wait_phase(client, pending["execution"]["workflow_id"], "compensation_pending")
            assert isinstance(workers.compensation, _FailedUntilReleased)
            assert workers.compensation.failed_calls == 6
            original_native_phases: dict[str, str] = {}
            for name in tasks:
                tasks[name] = await owner.get(f"/api/v1/tasks/{tasks[name]['id']}")
                if name == "completed":
                    assert tasks[name]["execution"]["state"] == name
                else:
                    state = await wait_phase(client, tasks[name]["execution"]["workflow_id"], name)
                    original_native_phases[name] = str(state["phase"])
            recovery._private_json(
                directory / "four-state-business-tasks.json",
                {"tasks": tasks, "native_phases": original_native_phases},
            )
            # Real formal Schedule has one actual wrapper/occurrence/Task, stays
            # paused before, during and after recovery; no automatic enable.
            schedule = await approver.post(
                "/api/v1/schedules",
                {
                    "business_key": "owned-dr-schedule-" + uuid4().hex,
                    "workspace_id": str(ids["workspace"]),
                    "employee_release_id": str(ids["release"]),
                    "service_principal_id": str(ids["service"]),
                    "spec": {
                        "timing": {"kind": "interval", "every_seconds": 60},
                        "time_zone": "Asia/Shanghai",
                        "overlap_policy": "skip",
                    },
                    "task_template": {
                        "goal": "Verify real Schedule bytes once before backup",
                        "risk_level": "low",
                        "artifact_id": str(ids["artifact"]),
                        "artifact_version": 1,
                        "expected_checksum": checksum,
                    },
                    "reason": "Owned formal paused Schedule cut",
                },
                status=201,
                idempotency="owned-dr-schedule-create-" + uuid4().hex,
            )
            assert (
                await workers.schedule_create.run_once("owned-dr-source-schedule")
            ).acknowledged == 1
            await approver.post(
                f"/api/v1/schedules/{schedule['id']}/trigger",
                {
                    "expected_version": schedule["version"],
                    "reason": "One explicit original manual occurrence",
                },
                idempotency="owned-dr-schedule-trigger-" + uuid4().hex,
            )
            assert (
                await workers.schedule_state.run_once("owned-dr-source-trigger")
            ).acknowledged == 1
            async with asyncio.timeout(45):
                while True:
                    await workers.dispatch.run_once("owned-dr-source-occurrence")
                    await workers.dispatch.reconcile_closed()
                    runs = (await approver.get(f"/api/v1/schedules/{schedule['id']}/runs"))["items"]
                    if runs:
                        scheduled = await owner.get(f"/api/v1/tasks/{runs[0]['task_id']}")
                        if (
                            scheduled.get("execution")
                            and scheduled["execution"]["state"] == "completed"
                        ):
                            break
                    await asyncio.sleep(0.1)
            tasks["scheduled_completed"] = scheduled
            async with asyncio.timeout(30):
                while True:
                    native_schedule = await client.get_schedule_handle(
                        schedule["temporal_schedule_id"]
                    ).describe()
                    if not native_schedule.info.running_actions:
                        break
                    await asyncio.sleep(0.1)
            assert native_schedule.schedule.state.paused and native_schedule.info.num_actions == 1
            for name in tasks:
                tasks[name] = await owner.get(f"/api/v1/tasks/{tasks[name]['id']}")
                if name in {"waiting_input", "waiting_approval", "compensation_pending"}:
                    source_states[name] = await client.get_workflow_handle(
                        tasks[name]["execution"]["workflow_id"]
                    ).query("state")
                    assert source_states[name]["phase"] == name
            source_checksums = await check_bytes(source_settings, tasks)
            assert set(source_checksums) == {
                "completed",
                "compensation_pending",
                "scheduled_completed",
            }
            original_facts = await fact_hashes(source_settings, ids["tenant"], IMMUTABLE_TABLES)
            assert len(original_facts["tasks"]) == 5
            assert len(original_facts["evidence"]) == 3
            assert len(original_facts["task_deliverables"]) == 3
            assert len(original_facts["approval_decisions"]) == 1
            # Operator-local configuration, not an API/header bypass. Demonstrate
            # actual new Task, original commands and authentication are refused.
            app.state.settings = source_settings.model_copy(update={"api_maintenance_mode": True})
            assert (await owner.http.post("/api/v1/tasks", json={})).status_code == 503
            assert (
                await owner.http.post(f"/api/v1/tasks/{pending['id']}/recovery-commands", json={})
            ).status_code == 503
            assert (await owner.http.get("/auth/login")).status_code == 503
        assert all(worker.is_shutdown for worker in workers.workers)
    # No local API/dispatcher/Worker client survives into the database cut.
    source_runtime: dict[str, Any] = {
        "deployment": "owned host SDK/ASGI fixture",
        "worker_build_id": BUILD_ID,
        "worker_container_image": None,
        "worker_image_not_applicable_reason": "Three SDK Workers from locked host installation",
        "python_version": platform.python_version(),
        "worker_identities": workers.identities,
        "queues": [worker.config()["task_queue"] for worker in workers.workers],
        "api_logical_callback": source_settings.api_public_base_url,
        "api_external_listener_opened": False,
        "api_maintenance_verified": True,
        "all_local_workers_shutdown": True,
        "local_dispatcher_pump_running": False,
        "local_publisher_started": False,
        "source_sql_role": "gridcrew",
        "worker_config": {
            "max_workflow_tasks": 16,
            "max_activities": 16,
            "max_cached_workflows": 256,
            "graceful_shutdown_seconds": 20,
        },
        "source_sha256": {
            str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
            for folder in ("packages/py", "workers", "apps/api/src")
            for path in (ROOT / folder).rglob("*.py")
        },
        "lock_sha256": {
            name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
            for name in ("uv.lock", "pyproject.toml")
        },
    }
    for name in (
        "tests/integration/m2_business_dr_support.py",
        "tests/integration/test_m2_business_restore.py",
        "tests/integration/test_m2_task_compensation.py",
        "tests/integration/test_m2_task_delivery.py",
        "tests/integration/test_m1_role_matrix.py",
        "tests/integration/test_m1_privilege_escalation.py",
        "tests/integration/m2_native_history_equivalence.py",
    ):
        source_runtime["source_sha256"][name] = common._sha256_file(ROOT / name)
    recovery._private_json(
        directory / "original-business-references.json",
        {
            "tasks": tasks,
            "query_states": source_states,
            "ids": {key: str(value) for key, value in ids.items()},
            "input_checksum": checksum,
            "source_checksums": source_checksums,
            "schedule": schedule,
            "runtime_inventory": source_runtime,
        },
    )
    source_container = recovery._containers(source.project)["keycloak"]
    assert source_container["restart_count"] == 0
    assert recovery._containers(source.project)["temporal"]["restart_count"] == 0
    await asyncio.to_thread(recovery._docker, ["stop", "--time", "60", source_container["id"]])
    recovery_start = time.monotonic()
    backup_path = directory / "business-backup"
    manifest = await recovery.create_backup(
        output=backup_path, source=source, stop_owned_temporal=True
    )
    recovery._private_json(backup_path / "business-runtime-inventory.json", source_runtime)
    cut_index = {
        "backup_manifest_sha256": common._sha256_file(backup_path / "manifest.json"),
        "runtime_inventory_sha256": common._sha256_file(
            backup_path / "business-runtime-inventory.json"
        ),
        "immutable_original_fact_hashes": {
            name: sorted(values) for name, values in original_facts.items()
        },
    }
    recovery._private_json(directory / "business-cut-index.json", cut_index)
    assert len(manifest["native"]["runs"]) == 8
    original_execution_ids = {
        (reference["workflow_id"], reference["run_id"]) for reference in manifest["native"]["runs"]
    }
    original_task_runs = {
        name: (task["id"], task["execution"]["run_id"]) for name, task in tasks.items()
    }
    receipt = await recovery.restore_backup(
        backup=backup_path,
        source=source,
        target=target,
        confirmation=recovery.CONFIRMATION,
        receipt=directory / "business-persistent-restore.json",
    )
    # Source is already sealed and retains the same public issuer in its facts.
    await asyncio.to_thread(
        compose,
        target_path,
        target_values,
        "up",
        "-d",
        "--no-deps",
        "--wait",
        "--wait-timeout",
        "120",
        "temporal",
        "keycloak",
    )
    target_before = recovery._containers(target.project)["temporal"]
    assert target_before["restart_count"] == 0
    target_keycloak_before = recovery._containers(target.project)["keycloak"]
    assert target_keycloak_before["restart_count"] == 0
    restored = await Client.connect(
        target_settings.temporal_address, namespace=target.namespace, data_converter=DATA_CONVERTER
    )
    native_namespace = await restored.workflow_service.describe_namespace(
        DescribeNamespaceRequest(namespace=target.namespace)
    )
    assert native_namespace.namespace_info.id == manifest["native"]["namespace_id"]
    restored_native_digests: dict[str, str] = {}
    for reference in manifest["native"]["runs"]:
        history = await restored.get_workflow_handle(
            reference["workflow_id"], run_id=reference["run_id"]
        ).fetch_history()
        # Verify the original archive's raw SHA, then every complete native event.
        original_history = WorkflowHistory.from_json(
            reference["workflow_id"], recovery._archive(backup_path, reference).read_text()
        )
        restored_native_digests[reference["run_id"]] = assert_exact_original_history(
            history, original_history
        )
    # All three original waiting parents continue with unmodified target stores.
    async with api_harness(target_settings) as (app, stack):
        owner = await login_human(stack, app, target_settings, target_values, admin=False)
        approver = await login_human(stack, app, target_settings, target_values, admin=True)
        assert owner.principal == str(ids["owner"]) and approver.principal == str(ids["approver"])
        assert (
            owner.cookie_hash != original_cookie_hashes[0]
            and approver.cookie_hash != original_cookie_hashes[1]
        )
        for name in tasks:
            original = await owner.get(f"/api/v1/tasks/{tasks[name]['id']}")
            assert original["id"] == tasks[name]["id"]
            assert original["execution"]["run_id"] == tasks[name]["execution"]["run_id"]
        assert await check_bytes(target_settings, tasks) == source_checksums
        async with BusinessWorkers(target_settings, restored) as workers:
            await wait_for_owned_restore_poller(
                restored, queue=TASK_WORKFLOW_TASK_QUEUE, identity=workers.identities[0]
            )
            for name in source_states:
                current = await wait_phase(restored, tasks[name]["execution"]["workflow_id"], name)
                assert current["phase"] == source_states[name]["phase"]
            waiting = tasks["waiting_input"]
            requests = (await owner.get(f"/api/v1/tasks/{waiting['id']}/input-requests"))["items"]
            open_request = [value for value in requests if value["close_reason"] is None][-1]
            input_path = (
                f"/api/v1/tasks/{waiting['id']}/input-requests/{open_request['round']}/revisions"
            )
            input_body = {
                "command_id": str(uuid4()),
                "values": {"review_context": "Original restored source context verified"},
                "reason": "Resume original input after actual four-store restoration",
            }
            await owner.post(input_path, input_body)
            assert (await workers.commands.run_once("owned-dr-target-input")).acknowledged == 1
            await wait_phase(restored, waiting["execution"]["workflow_id"], "waiting_approval")
            for name in ("waiting_approval", "waiting_input"):
                approval_record = await first_approval(approver, tasks[name]["id"])
                round_number = max(value["round"] for value in approval_record["rounds"])
                path = f"/api/v1/approvals/{approval_record['id']}/rounds/{round_number}/decisions"
                body = {
                    "command_id": str(uuid4()),
                    "decision": "approved",
                    "reason": "Approve original restored round after input/bytes verification",
                }
                before_denied = await fact_hashes(
                    target_settings, ids["tenant"], COMMAND_EFFECT_TABLES
                )
                await owner.post(path, body, status=403)
                assert (
                    await fact_hashes(target_settings, ids["tenant"], COMMAND_EFFECT_TABLES)
                    == before_denied
                )
                await approver.post(path, body)
                assert (
                    await workers.commands.run_once("owned-dr-target-approval")
                ).acknowledged == 1
                await outcome(restored, tasks[name])
            pending = await owner.get(f"/api/v1/tasks/{tasks['compensation_pending']['id']}")
            recovery_path = f"/api/v1/tasks/{pending['id']}/recovery-commands"
            body = {
                "command_id": str(uuid4()),
                "action": "resume_compensation",
                "expected_projection_version": pending["execution"]["chain_sequence"],
                "reason": "Original receipt/object verified; retry fixed compensation",
            }
            before_denied = await fact_hashes(target_settings, ids["tenant"], COMMAND_EFFECT_TABLES)
            await owner.post(recovery_path, body, status=403)
            await approver.post(recovery_path, {**body, "action": "mark_completed"}, status=422)
            assert (
                await fact_hashes(target_settings, ids["tenant"], COMMAND_EFFECT_TABLES)
                == before_denied
            )
            await approver.post(recovery_path, body)
            assert (await workers.commands.run_once("owned-dr-target-recovery")).acknowledged == 1
            with pytest.raises(WorkflowFailureError) as failure:
                await outcome(restored, tasks["compensation_pending"])
            assert isinstance(failure.value.cause, CancelledError)
            before_duplicate = await fact_hashes(
                target_settings, ids["tenant"], COMMAND_EFFECT_TABLES
            )
            await approver.post(recovery_path, body)
            assert (
                await workers.commands.run_once("owned-dr-target-duplicate-recovery")
            ).acknowledged == 0
            assert (
                await fact_hashes(target_settings, ids["tenant"], COMMAND_EFFECT_TABLES)
                == before_duplicate
            )
            await workers.dispatch.reconcile_closed()
            for name in tasks:
                tasks[name] = await task_phase(
                    owner,
                    tasks[name],
                    "cancelled" if name == "compensation_pending" else "completed",
                )
            final_checksums = await check_bytes(target_settings, tasks)
            assert all(
                final_checksums[name] == checksum for name, checksum in source_checksums.items()
            )
            assert set(final_checksums) == set(tasks)
            assert (
                tasks["compensation_pending"]["deliverables"][0]["delivery_status"] == "abandoned"
            )
            native_schedule = await restored.get_schedule_handle(
                schedule["temporal_schedule_id"]
            ).describe()
            assert native_schedule.schedule.state.paused and native_schedule.info.num_actions == 1
            assert (
                len((await approver.get(f"/api/v1/schedules/{schedule['id']}/runs"))["items"]) == 1
            )
            assert (await owner.get("/api/v1/tasks"))["total"] == 5
            final_facts = await fact_hashes(target_settings, ids["tenant"], IMMUTABLE_TABLES)
            for name, hashes in original_facts.items():
                assert hashes <= final_facts[name], name
            assert len(final_facts["tasks"]) == 5
            assert len(final_facts["evidence"]) == len(final_facts["task_deliverables"]) == 5
            assert len(final_facts["approval_decisions"]) == 3
            assert len(final_facts["input_revisions"]) == 1
            assert len(final_facts["audit_events"]) > len(original_facts["audit_events"])
            for name, task in tasks.items():
                assert (task["id"], task["execution"]["run_id"]) == original_task_runs[name]
                # chain_sequence orders projection events, not Run generations.
                assert task["execution"]["run_generation"] == 1
    # Strict native Replay, SQL facts and source archives agree after live work.
    replayer = Replayer(
        workflows=[DigitalEmployeeTaskWorkflow, HumanApprovalWorkflow, ScheduledEmployeeWorkflow],
        data_converter=DATA_CONVERTER,
    )
    replayed = 0
    replayed_execution_ids: set[tuple[str, str]] = set()
    async for execution in restored.list_workflows():
        handle = restored.get_workflow_handle(execution.id, run_id=execution.run_id)
        assert (await handle.describe()).close_time is not None
        await replayer.replay_workflow(await handle.fetch_history())
        replayed += 1
        replayed_execution_ids.add((execution.id, execution.run_id))
    assert original_execution_ids <= replayed_execution_ids
    assert replayed == 9  # Original eight plus only the approved second-round child.
    for name, value in source.databases.items():
        assert await recovery.database_snapshot(value) == manifest["databases"][name]["snapshot"]
    await asyncio.to_thread(
        common._verify_restored_s3,
        source.client(),
        source.bucket,
        manifest["object_store"]["objects"],
    )
    source_after = recovery._containers(source.project)
    assert (
        not source_after["temporal"]["state"]["Running"]
        and not source_after["keycloak"]["state"]["Running"]
    )
    target_keycloak_after = recovery._containers(target.project)["keycloak"]
    assert (
        target_keycloak_after["restart_count"] == 0
        and target_keycloak_after["state"]["StartedAt"]
        == target_keycloak_before["state"]["StartedAt"]
    )
    assert common._sha256_file(backup_path / "manifest.json") == cut_index["backup_manifest_sha256"]
    assert (
        common._sha256_file(backup_path / "business-runtime-inventory.json")
        == cut_index["runtime_inventory_sha256"]
    )
    target_after = recovery._containers(target.project)["temporal"]
    assert (
        target_after["restart_count"] == 0
        and target_after["state"]["StartedAt"] == target_before["state"]["StartedAt"]
    )
    evidence = {
        "gate": "S6 real four-state business restoration",
        "backup_id": manifest["backup_id"],
        "source_project": source.project,
        "target_project": target.project,
        "tasks": {
            name: {
                "task_id": task["id"],
                "workflow_id": task["execution"]["workflow_id"],
                "run_id": task["execution"]["run_id"],
                "final_state": task["execution"]["state"],
                "checksum": final_checksums[name],
            }
            for name, task in tasks.items()
        },
        "schedule_id": schedule["temporal_schedule_id"],
        "schedule_paused": True,
        "schedule_actions": 1,
        "strict_native_replayed_runs": replayed,
        "source_unchanged": True,
        "target_server_restart_count": 0,
        "fresh_human_oidc_original_principals": True,
        "owner_approval_and_recovery_denied": True,
        "original_compensation_recovered_and_duplicate_no_effect": True,
        "gridcrew_tasks": 5,
        "lost_original_tasks": 0,
        "duplicate_business_tasks": 0,
        "lost_original_deliverables": 0,
        "duplicate_deliverables": 0,
        "original_immutable_fact_rows_preserved": {
            name: len(values) for name, values in original_facts.items()
        },
        "original_parent_runs_unchanged": True,
        "denied_and_duplicate_commands_no_fact_effect": True,
        "target_keycloak_restart_count": 0,
        "cut_index_sha256": common._sha256_file(directory / "business-cut-index.json"),
        "restored_original_native_protobuf_sha256": restored_native_digests,
        "cut_seconds": manifest["cut_duration_seconds"],
        "persistent_restore_seconds": receipt["persistent_restore_seconds"],
        "business_recovery_seconds": time.monotonic() - recovery_start,
        "candidate_commit": None,
        "s6_passed": False,
        "s7_started": False,
        "browser_e2e_proof": False,
    }
    recovery._private_json(directory / "business-restore-reference.json", evidence)
    print("Owned real business restore reference:", json.dumps(evidence, sort_keys=True))
