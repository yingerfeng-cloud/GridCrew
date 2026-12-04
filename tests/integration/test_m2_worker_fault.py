"""Real Worker death after DB/S3 commit must recover the original unique delivery."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
from contextlib import AsyncExitStack
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from gridcrew_application import (
    AuthenticationMethod,
    AuthorizationService,
    AuthorizationSubject,
    TaskService,
    TemporalDispatchService,
    task_workflow_id,
)
from gridcrew_config import Environment, Settings
from gridcrew_contracts import TaskWorkflowResult
from gridcrew_dispatcher.main import TemporalTaskClient
from gridcrew_domain import ActorType
from gridcrew_object_store import S3ObjectStore
from gridcrew_persistence import (
    SqlAuthorizationReader,
    SqlSecurityAuditWriter,
    SqlTaskActivityStore,
    SqlTaskCompensationStore,
    SqlTaskStore,
    SqlTemporalDispatchStore,
)
from gridcrew_temporal_workflows import (
    DATA_CONVERTER,
    TASK_ARTIFACT_TASK_QUEUE,
    TASK_CONTROL_TASK_QUEUE,
    TASK_INSPECT_ARTIFACT_ACTIVITY_NAME,
    TASK_PREPARE_ACTIVITY_NAME,
    TASK_RECORD_RESULT_ACTIVITY_NAME,
    TASK_WORKFLOW_TASK_QUEUE,
    DigitalEmployeeTaskWorkflow,
)
from gridcrew_worker_artifact.activities import ArtifactActivities
from gridcrew_worker_tool.task_activities import TaskControlActivities
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.api.enums.v1 import EventType, TimeoutType
from temporalio.client import Client
from temporalio.worker import Replayer, Worker

from scripts.m2_verification_scope import isolated_project
from tests.integration.test_m2_task_delivery import (
    INPUT_BYTES,
    ROOT,
    _database_urls,
    _seed_task_source,
)


async def _docker(*arguments: str) -> str:
    child = await asyncio.create_subprocess_exec(
        "docker", *arguments, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    output, _ = await asyncio.wait_for(child.communicate(), timeout=15)
    if child.returncode != 0:
        raise RuntimeError("bounded isolated Docker operation failed")
    return output.decode()


async def _validated_dependency_container(mode: str, settings: Settings) -> str:
    if mode not in {"postgres", "seaweedfs"}:
        raise ValueError("unsupported isolated dependency fault")
    project = isolated_project()
    name = f"{project}-{mode}-1"
    row = json.loads(await _docker("inspect", name))[0]
    labels = row["Config"]["Labels"]
    port = "5432/tcp" if mode == "postgres" else "8333/tcp"
    bindings = row["NetworkSettings"]["Ports"][port]
    endpoint = urlsplit(
        settings.database_url.get_secret_value() if mode == "postgres" else settings.s3_endpoint
    )
    if (
        row["Name"] != f"/{name}"
        or labels.get("com.docker.compose.project") != project
        or labels.get("com.docker.compose.service") != mode
        or not row["State"]["Running"]
        or row["State"]["Paused"]
        or row["State"].get("Health", {}).get("Status") != "healthy"
        or endpoint.hostname != "127.0.0.1"
        or len(bindings) != 1
        or bindings[0]["HostIp"] != "127.0.0.1"
        or int(bindings[0]["HostPort"]) != endpoint.port
    ):
        raise RuntimeError("dependency fault target is not the preserved isolated loopback service")
    return name


@pytest.mark.integration
@pytest.mark.parametrize("fault_mode", ["worker", "postgres", "seaweedfs", "late_attempt"])
async def test_owned_worker_dies_after_commit_and_restarts_without_duplicate_delivery(
    monkeypatch: pytest.MonkeyPatch,
    fault_mode: str,
) -> None:
    migration_url, application_url = _database_urls()
    required = [
        os.environ.get(name)
        for name in (
            "GRIDCREW_TEST_TEMPORAL_ADDRESS",
            "GRIDCREW_TEST_S3_ENDPOINT",
            "GRIDCREW_TEST_S3_ACCESS_KEY",
            "GRIDCREW_TEST_S3_SECRET_KEY",
        )
    ]
    if not all(required):
        pytest.skip("isolated real Temporal and S3 are required")
    address, endpoint, access_key, secret_key = required
    assert address and endpoint and access_key and secret_key
    monkeypatch.setenv("GRIDCREW_DATABASE_URL", migration_url)
    await asyncio.to_thread(command.upgrade, Config(ROOT / "migrations/alembic.ini"), "head")
    migration_engine, engine = (
        create_async_engine(migration_url),
        create_async_engine(application_url),
    )
    process: asyncio.subprocess.Process | None = None
    settings = Settings(
        env=Environment.TEST,
        database_url=SecretStr(application_url),
        temporal_address=address,
        s3_endpoint=endpoint,
        s3_access_key=SecretStr(access_key),
        s3_secret_key=SecretStr(secret_key),
        s3_bucket="gridcrew-m2-s5-worker-fault",
    )
    storage = S3ObjectStore(settings)
    await asyncio.to_thread(storage.ensure_bucket)
    try:
        ids, checksum = await _seed_task_source(migration_engine)
        await asyncio.to_thread(
            storage.put_bytes,
            f"test/tenants/{ids['tenant']}/artifacts/{ids['artifact']}/1.txt",
            INPUT_BYTES,
            media_type="text/plain",
            checksum=checksum,
        )
        auth = AuthorizationService(
            SqlAuthorizationReader.from_engine(engine), SqlSecurityAuditWriter.from_engine(engine)
        )
        tasks = TaskService(auth, SqlTaskStore.from_engine(engine), environment="test")
        subject = AuthorizationSubject(
            principal_id=ids["owner"],
            actor_type=ActorType.HUMAN,
            authentication_method=AuthenticationMethod.BROWSER_SESSION,
            tenant_id=ids["tenant"],
            source_fingerprint="s5-owned-worker-fault",
            correlation_id="s5-owned-worker-fault",
            trace_id="c" * 32,
        )
        task = await tasks.create_task(
            subject,
            business_key=f"s5-worker-fault-{uuid4().hex}",
            workspace_id=ids["workspace"],
            employee_release_id=ids["release"],
            goal="Verify Worker restart after real commit",
            risk_level="low",
            artifact_id=ids["artifact"],
            artifact_version=1,
            expected_checksum=checksum,
            require_approval=False,
            reason="S5 bounded owned Worker fault",
            idempotency_key=f"s5-worker-{uuid4().hex}",
        )
        client = await Client.connect(address, data_converter=DATA_CONVERTER)
        store = SqlTaskActivityStore.from_engine(engine)
        control = TaskControlActivities(store, SqlTaskCompensationStore.from_engine(engine))
        artifact = ArtifactActivities(storage, "s5-restarted-worker", store, environment="test")
        dispatch = TemporalDispatchService(
            auth,
            SqlTemporalDispatchStore.from_engine(engine),
            TemporalTaskClient(client),
            environment="test",
        )
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(
                Worker(
                    client,
                    task_queue=TASK_WORKFLOW_TASK_QUEUE,
                    workflows=[DigitalEmployeeTaskWorkflow],
                )
            )
            await stack.enter_async_context(
                Worker(
                    client,
                    task_queue=TASK_CONTROL_TASK_QUEUE,
                    activities=[
                        control.prepare_task,
                        control.record_result,
                        control.compensate_result,
                        control.mark_compensation_pending,
                    ],
                )
            )
            worker_environment = {
                key: os.environ[key]
                for key in (
                    "PATH",
                    "PYTHONPATH",
                    "VIRTUAL_ENV",
                    "LANG",
                    "LC_ALL",
                    "NO_PROXY",
                    "no_proxy",
                    "GRIDCREW_TEST_APP_DATABASE_URL",
                    "GRIDCREW_TEST_TEMPORAL_ADDRESS",
                    "GRIDCREW_TEST_S3_ENDPOINT",
                    "GRIDCREW_TEST_S3_ACCESS_KEY",
                    "GRIDCREW_TEST_S3_SECRET_KEY",
                )
                if key in os.environ
            }
            worker_environment["GRIDCREW_S5_OWNED_TASK_ID"] = str(task.id)
            worker_environment["GRIDCREW_S5_FAULT_MODE"] = fault_mode
            # Never propagate the test runner's migrator/OIDC credentials to a Worker.
            assert "GRIDCREW_TEST_DATABASE_URL" not in worker_environment
            assert "GRIDCREW_DATABASE_URL" not in worker_environment
            process = await asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                "tests.integration.m2_worker_fault_process",
                cwd=ROOT,
                env=worker_environment,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                stdin=asyncio.subprocess.PIPE,
            )
            assert process.stdout is not None
            assert (await dispatch.run_once("s5-owned-worker-start")).acknowledged >= 1

            async def committed_marker() -> dict[str, str]:
                assert process is not None and process.stdout is not None
                for _ in range(100):
                    line = await process.stdout.readline()
                    if not line:
                        raise AssertionError("owned Worker exited before its post-commit marker")
                    prefix = (
                        b"S5_COMMITTED_REPLY_HELD "
                        if fault_mode in {"worker", "late_attempt"}
                        else b"S5_BEFORE_DEPENDENCY_CALL "
                    )
                    if line.startswith(prefix):
                        return dict(json.loads(line.split(b" ", 1)[1]))
                raise AssertionError("owned Worker did not reach its post-commit hold")

            marker = await asyncio.wait_for(committed_marker(), timeout=30)
            assert marker["task_id"] == str(task.id)
            workflow_id = task_workflow_id(ids["tenant"], task.id)
            handle = client.get_workflow_handle(workflow_id, result_type=TaskWorkflowResult)
            if fault_mode in {"postgres", "seaweedfs"}:
                name = await _validated_dependency_container(fault_mode, settings)
                assert process.stdin is not None
                paused = False
                try:
                    await _docker("pause", name)
                    paused = True
                    process.stdin.write(b"continue\n")
                    await process.stdin.drain()
                    # Account for the SDK's throttled last heartbeat delivery;
                    # remain well inside the frozen schedule-to-close budget.
                    await asyncio.sleep(24)
                finally:
                    if paused:
                        await asyncio.shield(_docker("unpause", name))
                state = json.loads(await _docker("inspect", name))[0]["State"]
                assert state["Running"] and not state["Paused"]
                dependency_result = await asyncio.wait_for(handle.result(), timeout=45)
                marker["artifact_id"] = str(dependency_result.output_artifact_id)
                marker["checksum"] = dependency_result.output_checksum
            async with engine.connect() as connection:
                before = (
                    await connection.execute(
                        text(
                            "SELECT v.object_key, v.checksum, v.size_bytes, o.operation_id, "
                            "o.state FROM task_deliverables d JOIN artifact_versions v "
                            "ON v.tenant_id=d.tenant_id AND v.artifact_id=d.artifact_id "
                            "AND v.version=d.artifact_version JOIN activity_operations o "
                            "ON o.tenant_id=d.tenant_id AND o.task_id=d.task_id "
                            "WHERE d.tenant_id=:tenant AND d.task_id=:task"
                        ),
                        {"tenant": ids["tenant"], "task": task.id},
                    )
                ).one()
            original = await asyncio.to_thread(storage.get_bytes, before.object_key)
            assert hashlib.sha256(original).hexdigest() == before.checksum == marker["checksum"]
            assert len(original) == before.size_bytes and before.state == "applied"
            assert fault_mode != "worker" or (await handle.describe()).close_time is None
            # Stop only the process handle this test created; no service/container
            # or user Worker is stopped. The persisted effect remains in place.
            if fault_mode != "late_attempt":
                process.terminate()
                assert await asyncio.wait_for(process.wait(), timeout=10) != 0
            if fault_mode in {"worker", "late_attempt"}:
                await stack.enter_async_context(
                    Worker(
                        client,
                        task_queue=TASK_ARTIFACT_TASK_QUEUE,
                        activities=[artifact.inspect_task_artifact],
                    )
                )
            result = await asyncio.wait_for(handle.result(), timeout=45)
            assert str(result.output_artifact_id) == marker["artifact_id"]
            assert result.output_checksum == before.checksum
            if fault_mode == "late_attempt":
                assert process.stdin is not None
                process.stdin.write(b"continue\n")
                await process.stdin.drain()

                async def late_rejected() -> None:
                    assert process is not None and process.stdout is not None
                    for _ in range(100):
                        line = await process.stdout.readline()
                        if not line:
                            raise AssertionError("owned attempt exited without native rejection")
                        if line.startswith(b"S5_LATE_COMPLETION_REJECTED "):
                            receipt = json.loads(line.split(b" ", 1)[1])
                            assert receipt == {"task_id": str(task.id), "status": "not_found"}
                            return
                    raise AssertionError("owned late completion was not rejected")

                await asyncio.wait_for(late_rejected(), timeout=10)
            history = await handle.fetch_history()
            expected_budgets = {
                TASK_PREPARE_ACTIVITY_NAME: (10, 30, 3, 5),
                TASK_INSPECT_ARTIFACT_ACTIVITY_NAME: (60, 300, 4, 10),
                TASK_RECORD_RESULT_ACTIVITY_NAME: (15, 60, 5, 5),
            }
            actual_budgets = {}
            for event in history.events:
                if event.event_type == EventType.Value("EVENT_TYPE_ACTIVITY_TASK_SCHEDULED"):
                    scheduled = event.activity_task_scheduled_event_attributes
                    actual_budgets[scheduled.activity_type.name] = (
                        scheduled.start_to_close_timeout.seconds,
                        scheduled.schedule_to_close_timeout.seconds,
                        scheduled.retry_policy.maximum_attempts,
                        scheduled.heartbeat_timeout.seconds,
                    )
            assert actual_budgets == expected_budgets
            retried = [
                event.activity_task_started_event_attributes
                for event in history.events
                if event.event_type == EventType.Value("EVENT_TYPE_ACTIVITY_TASK_STARTED")
                and event.activity_task_started_event_attributes.attempt >= 2
            ]
            assert retried
            heartbeat_retry = any(
                item.last_failure.HasField("timeout_failure_info")
                and item.last_failure.timeout_failure_info.timeout_type
                == TimeoutType.Value("TIMEOUT_TYPE_HEARTBEAT")
                for item in retried
            )
            transient_retry = any(
                item.last_failure.HasField("application_failure_info")
                and item.last_failure.application_failure_info.type
                == "GridCrewTaskArtifactUnavailable"
                and not item.last_failure.application_failure_info.non_retryable
                for item in retried
            )
            assert (
                heartbeat_retry
                if fault_mode in {"worker", "late_attempt"}
                else heartbeat_retry or transient_retry
            )
            print(
                "S5 real retry receipt",
                json.dumps(
                    {
                        "fault_mode": fault_mode,
                        "heartbeat_retry": heartbeat_retry,
                        "transient_dependency_retry": transient_retry,
                        "max_attempt": max(item.attempt for item in retried),
                    }
                ),
            )
            assert await dispatch.reconcile_closed(limit=500) >= 1
            await Replayer(
                workflows=[DigitalEmployeeTaskWorkflow], data_converter=DATA_CONVERTER
            ).replay_workflow(history)
        async with engine.connect() as connection:
            facts = (
                await connection.execute(
                    text(
                        "SELECT (SELECT count(*) FROM task_deliverables WHERE tenant_id=:tenant "
                        "AND task_id=:task), (SELECT count(*) FROM evidence "
                        "WHERE tenant_id=:tenant "
                        "AND request_id=:operation_text), (SELECT count(*) FROM audit_events WHERE "
                        "tenant_id=:tenant AND object_id=:task AND action='task:deliver_result'), "
                        "(SELECT count(*) FROM outbox_events WHERE tenant_id=:tenant AND "
                        "aggregate_id=:task AND event_type='gridcrew.task.result_delivered.v1'), "
                        "state, attempt_count FROM activity_operations WHERE tenant_id=:tenant "
                        "AND task_id=:task AND operation_id=:operation"
                    ),
                    {
                        "tenant": ids["tenant"],
                        "task": task.id,
                        "operation_text": str(before.operation_id),
                        "operation": before.operation_id,
                    },
                )
            ).one()
        assert tuple(facts[:5]) == (1, 1, 1, 1, "applied")
        # Native attempts include DB calls that never committed a claim while
        # PostgreSQL was paused. This counter measures durable claims only.
        assert facts.attempt_count >= (1 if fault_mode == "postgres" else 2)
        assert await asyncio.to_thread(storage.get_bytes, before.object_key) == original
        detail = await tasks.get_task(subject, task.id)
        assert detail.execution is not None and detail.execution.state == "completed"
        assert detail.deliverables[0].delivery_status == "delivered"
    finally:
        if process is not None and process.returncode is None:
            process.terminate()
            await asyncio.wait_for(process.wait(), timeout=10)
        await engine.dispose()
        await migration_engine.dispose()
