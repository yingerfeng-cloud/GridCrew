"""S4 Schedule create uses real scoped facts, audit, and a paused Temporal command."""

from __future__ import annotations

import asyncio
import os
import tempfile
from collections.abc import Iterator
from contextlib import AsyncExitStack, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TypedDict, cast
from uuid import UUID, uuid4

import pytest
import uvicorn
from alembic import command
from alembic.config import Config
from gridcrew_api.app import create_app
from gridcrew_api.runtime import ApiRuntime, InfrastructureRuntime
from gridcrew_api.schedule_inspector import inspect_schedule_sync
from gridcrew_application import (
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationService,
    AuthorizationSubject,
    IdempotencyConflict,
    ResourceConflict,
    ResourceNotFound,
    ScheduleService,
    TaskService,
    TemporalDispatchService,
)
from gridcrew_config import Environment, Settings
from gridcrew_contracts import ScheduledWorkflowResult, ScheduleSpecInput, ScheduleTaskTemplate
from gridcrew_dispatcher.main import TemporalTaskClient
from gridcrew_dispatcher.schedule_client import TemporalScheduleClient
from gridcrew_dispatcher.schedule_dispatch import (
    ScheduleCreateDispatchService,
    ScheduleStateDispatchService,
)
from gridcrew_domain import ActorType
from gridcrew_object_store import S3ObjectStore
from gridcrew_persistence import (
    SqlAuthorizationReader,
    SqlScheduleControlStore,
    SqlScheduleStore,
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
    TASK_WORKFLOW_TASK_QUEUE,
    DigitalEmployeeTaskWorkflow,
    ScheduledEmployeeWorkflow,
)
from gridcrew_worker_artifact.activities import ArtifactActivities
from gridcrew_worker_tool.schedule_activities import ScheduleControlActivities
from gridcrew_worker_tool.task_activities import TaskControlActivities
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.client import (
    Client,
    ScheduleActionExecutionStartWorkflow,
    WorkflowFailureError,
)
from temporalio.service import RPCError, RPCStatusCode
from temporalio.worker import Worker

from scripts.m2_verification_results import playwright_result
from tests.integration.test_m1_role_matrix import seed_baseline_role
from tests.integration.test_m2_task_delivery import (
    INPUT_BYTES,
    _database_urls,
    _real_oidc_subject,
    _seed_task_source,
)

ROOT = Path(__file__).resolve().parents[2]


class _ScheduleCreateArgs(TypedDict):
    business_key: str
    workspace_id: UUID
    employee_release_id: UUID
    service_principal_id: UUID
    spec: ScheduleSpecInput
    task_template: ScheduleTaskTemplate
    reason: str
    idempotency_key: str


@contextmanager
def _retained_browser_directory() -> Iterator[str]:
    """Keep the original browser report and artifacts on success and failure."""
    directory = Path(tempfile.mkdtemp(prefix="gridcrew-m2-s4-playwright-"))
    directory.chmod(0o700)
    print(f"Actual S4 browser report/media retained: {directory}", flush=True)
    yield str(directory)


def _write_browser_logs(directory: Path, stdout: bytes, stderr: bytes) -> None:
    for name, content in (("stdout.log", stdout), ("stderr.log", stderr)):
        descriptor = os.open(directory / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)


async def _browser_schedule_round(
    settings: Settings,
    schedule_id: UUID,
    business_key: str,
    create_dispatcher: ScheduleCreateDispatchService,
    state_dispatcher: ScheduleStateDispatchService,
    task_dispatcher: TemporalDispatchService,
) -> None:
    keycloak_url = os.environ.get("GRIDCREW_TEST_KEYCLOAK_URL")
    client_secret = os.environ.get("GRIDCREW_OIDC_CLIENT_SECRET")
    if not keycloak_url or not client_secret:
        pytest.fail("S4 browser gate requires isolated real OIDC credentials")
    issuer = f"{keycloak_url.rstrip('/')}/realms/gridcrew-local"
    api_settings = settings.model_copy(
        update={
            "oidc_issuer": issuer,
            "oidc_authorization_endpoint": f"{issuer}/protocol/openid-connect/auth",
            "oidc_token_endpoint": f"{issuer}/protocol/openid-connect/token",
            "oidc_jwks_uri": f"{issuer}/protocol/openid-connect/certs",
            "oidc_end_session_endpoint": f"{issuer}/protocol/openid-connect/logout",
            "oidc_client_secret": SecretStr(client_secret),
            "api_public_base_url": "http://127.0.0.1:8000",
        }
    )
    runtime = InfrastructureRuntime(api_settings)
    app = create_app(api_settings, runtime_override=cast(ApiRuntime, runtime))
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=8000, log_level="warning", access_log=False)
    )
    server_task = asyncio.create_task(server.serve())
    pump_stop = asyncio.Event()

    async def pump() -> None:
        while not pump_stop.is_set():
            await create_dispatcher.run_once("s4-browser-create")
            await state_dispatcher.run_once("s4-browser-state")
            await task_dispatcher.run_once("s4-browser-task")
            await asyncio.sleep(0.1)

    pump_task = asyncio.create_task(pump())
    try:
        for _ in range(200):
            if server.started:
                break
            if server_task.done():
                raise AssertionError("S4 browser API server exited during startup")
            await asyncio.sleep(0.05)
        assert server.started
        with _retained_browser_directory() as output_dir:
            report_path = Path(output_dir) / "report.json"
            environment = dict(os.environ)
            environment.update(
                {
                    "GRIDCREW_E2E_M2_S4": "true",
                    "GRIDCREW_E2E_M2_S4_SCHEDULE_ID": str(schedule_id),
                    "GRIDCREW_E2E_M2_S4_BUSINESS_KEY": business_key,
                    "GRIDCREW_PLAYWRIGHT_CHANNEL": "chrome",
                    "GRIDCREW_PLAYWRIGHT_DIRECT_VITE": "true",
                    "PLAYWRIGHT_JSON_OUTPUT_FILE": str(report_path),
                }
            )
            process = await asyncio.create_subprocess_exec(
                str(ROOT / "apps/web/node_modules/.bin/playwright"),
                "test",
                "-c",
                "playwright.config.ts",
                "m2-s4-schedule.spec.ts",
                "--workers=1",
                "--retries=0",
                "--forbid-only",
                "--fail-on-flaky-tests",
                "--reporter=json",
                "--output",
                str(Path(output_dir) / "artifacts"),
                cwd=ROOT,
                env=environment,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=180)
            except TimeoutError:
                process.terminate()
                await process.wait()
                raise
            _write_browser_logs(Path(output_dir), stdout, stderr)
            assert process.returncode == 0, "S4 browser failed; no success receipt"
            assert playwright_result(report_path, ["m2-s4-schedule.spec.ts"])["passed"] == 1
    finally:
        pump_stop.set()
        await pump_task
        server.should_exit = True
        await server_task
        await runtime.close()


@pytest.mark.integration
async def test_schedule_create_is_paused_idempotent_and_rechecks_service_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    migration_url, application_url = _database_urls()
    monkeypatch.setenv("GRIDCREW_DATABASE_URL", migration_url)
    await asyncio.to_thread(command.upgrade, Config(ROOT / "migrations/alembic.ini"), "head")
    migration_engine = create_async_engine(migration_url)
    application_engine = create_async_engine(application_url)
    created_temporal_schedule_id: str | None = None
    backfill_temporal_schedule_id: str | None = None
    auto_temporal_schedule_id: str | None = None
    deleted_before_start_temporal_schedule_id: str | None = None
    browser_temporal_schedule_id: str | None = None
    try:
        ids, checksum = await _seed_task_source(migration_engine)
        service_id = uuid4()
        service_membership_id = uuid4()
        service_identity_id = uuid4()
        ids["viewer"] = uuid4()
        async with migration_engine.begin() as connection:
            await seed_baseline_role(
                connection,
                tenant_id=ids["tenant"],
                system_id=ids["system"],
                principal_id=ids["owner"],
                role_key="tenant_admin",
                scope_type="tenant",
            )
            await connection.execute(
                text(
                    "INSERT INTO principals (id, actor_type, status, display_name, version) "
                    "VALUES (:id, 'service', 'active', 'S4 Schedule service', 1)"
                ),
                {"id": service_id},
            )
            await connection.execute(
                text(
                    "INSERT INTO principals (id, actor_type, status, display_name, version) "
                    "VALUES (:id, 'human', 'active', 'S4 non-manager', 1)"
                ),
                {"id": ids["viewer"]},
            )
            await connection.execute(
                text(
                    "INSERT INTO tenant_memberships "
                    "(id, tenant_id, principal_id, status, version, created_by, updated_by) "
                    "VALUES (:id, :tenant, :principal, 'active', 1, :actor, :actor)"
                ),
                {
                    "id": service_membership_id,
                    "tenant": ids["tenant"],
                    "principal": service_id,
                    "actor": ids["system"],
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO service_identities "
                    "(id, tenant_id, principal_id, business_key, credential_ref, purpose, "
                    "status, version, created_by, updated_by) VALUES "
                    "(:id, :tenant, :principal, :key, 'keycloak:s4-test', "
                    "'Scheduled file verification', 'active', 1, :actor, :actor)"
                ),
                {
                    "id": service_identity_id,
                    "tenant": ids["tenant"],
                    "principal": service_id,
                    "key": f"schedule-service-{service_id.hex}",
                    "actor": ids["system"],
                },
            )
            member_role_id = await connection.scalar(
                text(
                    "SELECT id FROM access_roles "
                    "WHERE tenant_id = :tenant AND business_key = 'member'"
                ),
                {"tenant": ids["tenant"]},
            )
            assert member_role_id is not None
            await connection.execute(
                text(
                    "INSERT INTO tenant_memberships "
                    "(id, tenant_id, principal_id, status, version, created_by, updated_by) "
                    "VALUES (:id, :tenant, :principal, 'active', 1, :actor, :actor)"
                ),
                {
                    "id": uuid4(),
                    "tenant": ids["tenant"],
                    "principal": ids["viewer"],
                    "actor": ids["system"],
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO role_assignments "
                    "(id, tenant_id, principal_id, role_id, scope_type, workspace_id, "
                    "status, version, created_by, updated_by) VALUES "
                    "(:id, :tenant, :principal, :role, 'workspace', :workspace, "
                    "'active', 1, :actor, :actor)"
                ),
                {
                    "id": uuid4(),
                    "tenant": ids["tenant"],
                    "principal": ids["viewer"],
                    "role": member_role_id,
                    "workspace": ids["workspace"],
                    "actor": ids["system"],
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO role_assignments "
                    "(id, tenant_id, principal_id, role_id, scope_type, workspace_id, "
                    "status, version, created_by, updated_by) VALUES "
                    "(:id, :tenant, :principal, :role, 'workspace', :workspace, "
                    "'active', 1, :actor, :actor)"
                ),
                {
                    "id": uuid4(),
                    "tenant": ids["tenant"],
                    "principal": service_id,
                    "role": member_role_id,
                    "workspace": ids["workspace"],
                    "actor": ids["system"],
                },
            )
        authorization = AuthorizationService(
            SqlAuthorizationReader.from_engine(application_engine),
            SqlSecurityAuditWriter.from_engine(application_engine),
        )
        service = ScheduleService(
            authorization,
            SqlScheduleStore.from_engine(application_engine),
            SqlTaskStore.from_engine(application_engine),
            environment=Environment.TEST.value,
        )
        subject = AuthorizationSubject(
            principal_id=ids["owner"],
            actor_type=ActorType.HUMAN,
            authentication_method=AuthenticationMethod.BROWSER_SESSION,
            tenant_id=ids["tenant"],
            source_fingerprint="s4-schedule-create-integration",
            correlation_id="s4-schedule-create",
            trace_id="s4-schedule-create",
        )
        spec = ScheduleSpecInput.model_validate(
            {
                "timing": {"kind": "daily", "hour": 9, "minute": 30},
                "time_zone": "Asia/Shanghai",
                "overlap_policy": "skip",
                "catchup_window_seconds": 300,
                "max_backfill_occurrences": 5,
            }
        )
        template = ScheduleTaskTemplate.model_validate(
            {
                "goal": "Verify the same immutable artifact version",
                "risk_level": "low",
                "artifact_id": ids["artifact"],
                "artifact_version": 1,
                "expected_checksum": checksum,
            }
        )
        values: _ScheduleCreateArgs = {
            "business_key": f"s4-daily-{uuid4().hex}",
            "workspace_id": ids["workspace"],
            "employee_release_id": ids["release"],
            "service_principal_id": service_id,
            "spec": spec,
            "task_template": template,
            "reason": "S4 bounded recurring verification",
            "idempotency_key": f"s4-create-{uuid4().hex}",
        }
        created = await service.create_schedule(subject, **values)
        replayed = await service.create_schedule(subject, **values)
        assert created.id == replayed.id
        assert created.status == "paused"
        assert created.current_revision == 1
        assert created.temporal_sync_status == "pending"
        assert created.spec == spec
        assert (await service.get_schedule(subject, created.id)).id == created.id
        assert any(
            item.id == created.id
            for item in (await service.list_schedules(subject, limit=100, cursor=None)).items
        )
        async with migration_engine.connect() as connection:
            counts = (
                await connection.execute(
                    text(
                        "SELECT "
                        "(SELECT count(*) FROM schedule_bindings WHERE id = :id), "
                        "(SELECT count(*) FROM schedule_revisions WHERE schedule_id = :id), "
                        "(SELECT count(*) FROM temporal_dispatch_records "
                        " WHERE kind = 'schedule_control' AND target_id = :id), "
                        "(SELECT count(*) FROM audit_events "
                        " WHERE object_type = 'schedule_binding' AND object_id = :id), "
                        "(SELECT count(*) FROM outbox_events "
                        " WHERE aggregate_type = 'schedule_binding' AND aggregate_id = :id)"
                    ),
                    {"id": created.id},
                )
            ).one()
        assert tuple(counts) == (1, 1, 1, 1, 1)
        temporal_client = await Client.connect(
            os.environ["GRIDCREW_TEST_TEMPORAL_ADDRESS"], data_converter=DATA_CONVERTER
        )
        dispatcher = ScheduleCreateDispatchService(
            authorization,
            SqlScheduleControlStore.from_engine(application_engine),
            TemporalScheduleClient(temporal_client),
            batch_size=20,
            lease_duration=timedelta(seconds=30),
        )
        batch = await dispatcher.run_once("s4-test-dispatcher")
        assert (batch.claimed, batch.acknowledged, batch.rejected) == (1, 1, 0)
        created_temporal_schedule_id = created.temporal_schedule_id
        description = await temporal_client.get_schedule_handle(
            created_temporal_schedule_id
        ).describe()
        assert description.schedule.state.paused
        assert description.info.num_actions == 0
        assert (await service.get_schedule(subject, created.id)).temporal_sync_status == "current"
        async with migration_engine.begin() as connection:
            await connection.execute(
                text(
                    "UPDATE temporal_dispatch_records SET status = 'outcome_unknown', "
                    "available_at = :now WHERE kind = 'schedule_control' AND target_id = :id"
                ),
                {"now": datetime.now(UTC), "id": created.id},
            )
        uncertain_replay = await dispatcher.run_once("s4-test-dispatcher")
        assert (uncertain_replay.claimed, uncertain_replay.acknowledged) == (1, 1)
        assert (await service.get_schedule(subject, created.id)).temporal_sync_status == "current"
        state_client = TemporalScheduleClient(temporal_client)
        state_dispatcher = ScheduleStateDispatchService(
            authorization,
            SqlScheduleControlStore.from_engine(application_engine),
            SqlScheduleStore.from_engine(application_engine),
            SqlTaskStore.from_engine(application_engine),
            state_client,
            environment="test",
            batch_size=20,
            lease_duration=timedelta(seconds=30),
        )
        enable_key = f"s4-enable-{uuid4().hex}"
        enable = await service.request_state_control(
            subject,
            created.id,
            operation="enable",
            expected_version=1,
            reason="Explicitly authorize the paused Schedule",
            idempotency_key=enable_key,
        )
        assert enable.status == "pending"
        assert enable.requested_version == 1
        assert (await service.get_schedule(subject, created.id)).status == "paused"
        assert (await service.get_control_receipt(subject, created.id, enable.command_id)) == enable
        with pytest.raises(ResourceConflict):
            await service.request_state_control(
                subject,
                created.id,
                operation="pause",
                expected_version=1,
                reason="Cannot race a pending enable",
                idempotency_key=f"s4-racing-pause-{uuid4().hex}",
            )
        with pytest.raises(IdempotencyConflict):
            await service.request_state_control(
                subject,
                created.id,
                operation="enable",
                expected_version=2,
                reason="Changed request with the same key",
                idempotency_key=enable_key,
            )
        async with migration_engine.connect() as connection:
            create_hash = await connection.scalar(
                text(
                    "SELECT payload_hash FROM temporal_dispatch_records "
                    "WHERE target_id = :id AND payload->>'operation' = 'create'"
                ),
                {"id": created.id},
            )
        assert isinstance(create_hash, str)
        await state_client.apply_state(
            temporal_schedule_id=created.temporal_schedule_id,
            tenant_id=str(ids["tenant"]),
            schedule_id=str(created.id),
            revision=1,
            create_payload_hash=create_hash,
            operation="enable",
            request_id=enable.temporal_request_id,
        )
        assert (await service.get_schedule(subject, created.id)).status == "paused"
        enabled_batch = await state_dispatcher.run_once("s4-state-dispatcher")
        assert enabled_batch.acknowledged >= 1
        enabled = await service.get_schedule(subject, created.id)
        assert (enabled.status, enabled.version, enabled.temporal_sync_status) == (
            "enabled",
            2,
            "current",
        )
        assert (
            await service.get_control_receipt(subject, created.id, enable.command_id)
        ).status == ("acknowledged")
        replayed_enable = await service.request_state_control(
            subject,
            created.id,
            operation="enable",
            expected_version=1,
            reason="Explicitly authorize the paused Schedule",
            idempotency_key=enable_key,
        )
        assert replayed_enable.command_id == enable.command_id
        assert replayed_enable.status == "acknowledged"
        pause = await service.request_state_control(
            subject,
            created.id,
            operation="pause",
            expected_version=2,
            reason="Pause only future occurrences",
            idempotency_key=f"s4-pause-{uuid4().hex}",
        )
        assert pause.status == "pending"
        paused_batch = await state_dispatcher.run_once("s4-state-dispatcher")
        assert paused_batch.acknowledged >= 1
        paused = await service.get_schedule(subject, created.id)
        assert (paused.status, paused.version) == ("paused", 3)
        assert (
            await temporal_client.get_schedule_handle(created.temporal_schedule_id).describe()
        ).schedule.state.paused
        resume = await service.request_state_control(
            subject,
            created.id,
            operation="resume",
            expected_version=3,
            reason="Resume future occurrences",
            idempotency_key=f"s4-resume-{uuid4().hex}",
        )
        await state_dispatcher.run_once("s4-state-dispatcher")
        assert (
            await service.get_control_receipt(subject, created.id, resume.command_id)
        ).status == ("acknowledged")
        assert (await service.get_schedule(subject, created.id)).version == 4
        pause_again = await service.request_state_control(
            subject,
            created.id,
            operation="pause",
            expected_version=4,
            reason="Keep daily timer paused during isolated occurrence checks",
            idempotency_key=f"s4-pause-again-{uuid4().hex}",
        )
        await state_dispatcher.run_once("s4-state-dispatcher")
        assert (
            await service.get_control_receipt(subject, created.id, pause_again.command_id)
        ).status == "acknowledged"
        assert (await service.get_schedule(subject, created.id)).status == "paused"
        schedule_handle = temporal_client.get_schedule_handle(created.temporal_schedule_id)
        await schedule_handle.trigger()
        old_action = None
        for _ in range(100):
            actions = (await schedule_handle.describe()).info.recent_actions
            if actions:
                old_action = actions[-1]
                break
            await asyncio.sleep(0.1)
        assert old_action is not None
        assert isinstance(old_action.action, ScheduleActionExecutionStartWorkflow)
        revised_spec = ScheduleSpecInput.model_validate(
            {
                **spec.model_dump(mode="json"),
                "timing": {"kind": "daily", "hour": 10, "minute": 15},
            }
        )
        revised_template = template.model_copy(
            update={"goal": "Verify the fixed artifact after a Schedule revision"}
        )
        revision_key = f"s4-revision-{uuid4().hex}"
        revision = await service.request_revision(
            subject,
            created.id,
            expected_version=5,
            spec=revised_spec,
            task_template=revised_template,
            reason="Change only future Schedule occurrences",
            idempotency_key=revision_key,
        )
        assert revision.status == "pending"
        before_revision = await service.get_schedule(subject, created.id)
        assert (before_revision.version, before_revision.current_revision) == (5, 1)
        with pytest.raises(ResourceConflict):
            await service.request_state_control(
                subject,
                created.id,
                operation="resume",
                expected_version=5,
                reason="Cannot race a pending revision",
                idempotency_key=f"s4-revision-race-{uuid4().hex}",
            )
        await state_client.apply_revision(
            temporal_schedule_id=created.temporal_schedule_id,
            tenant_id=str(ids["tenant"]),
            schedule_id=str(created.id),
            current_revision=1,
            next_revision=2,
            create_payload_hash=create_hash,
            spec=revised_spec,
            source_status="paused",
            request_id=revision.temporal_request_id,
        )
        assert (await service.get_schedule(subject, created.id)).current_revision == 1
        await state_dispatcher.run_once("s4-state-dispatcher")
        revised = await service.get_schedule(subject, created.id)
        assert (revised.version, revised.current_revision, revised.status) == (6, 2, "paused")
        assert revised.spec == revised_spec
        assert revised.task_template == revised_template
        assert (
            await service.get_control_receipt(subject, created.id, revision.command_id)
        ).status == ("acknowledged")
        replayed_revision = await service.request_revision(
            subject,
            created.id,
            expected_version=5,
            spec=revised_spec,
            task_template=revised_template,
            reason="Change only future Schedule occurrences",
            idempotency_key=revision_key,
        )
        assert replayed_revision.command_id == revision.command_id
        deleted_before_start = await service.create_schedule(
            subject,
            business_key=f"s4-delete-running-{uuid4().hex}",
            workspace_id=ids["workspace"],
            employee_release_id=ids["release"],
            service_principal_id=service_id,
            spec=spec,
            task_template=template,
            reason="Verify a running occurrence survives Schedule deletion",
            idempotency_key=f"s4-delete-running-create-{uuid4().hex}",
        )
        deleted_before_start_temporal_schedule_id = deleted_before_start.temporal_schedule_id
        assert (await dispatcher.run_once("s4-delete-running-create")).acknowledged == 1
        late_manual = await service.request_trigger(
            subject,
            deleted_before_start.id,
            expected_version=1,
            reason="Start the wrapper before its Activity worker is available",
            idempotency_key=f"s4-delete-running-trigger-{uuid4().hex}",
        )
        assert (await state_dispatcher.run_once("s4-delete-running-trigger")).acknowledged == 1
        late_action = None
        late_handle = temporal_client.get_schedule_handle(deleted_before_start.temporal_schedule_id)
        for _ in range(100):
            actions = (await late_handle.describe()).info.recent_actions
            if actions:
                late_action = actions[-1].action
                break
            await asyncio.sleep(0.1)
        assert isinstance(late_action, ScheduleActionExecutionStartWorkflow)
        delete_while_running = await service.request_state_control(
            subject,
            deleted_before_start.id,
            operation="delete",
            expected_version=1,
            reason="Stop future actions without canceling the already-started wrapper",
            idempotency_key=f"s4-delete-running-delete-{uuid4().hex}",
        )
        assert (await state_dispatcher.run_once("s4-delete-running-delete")).acknowledged == 1
        assert (
            await service.get_control_receipt(
                subject, deleted_before_start.id, delete_while_running.command_id
            )
        ).status == "acknowledged"
        deleted_before_start_temporal_schedule_id = None
        settings = Settings(
            env=Environment.TEST,
            database_url=SecretStr(application_url),
            temporal_address=os.environ["GRIDCREW_TEST_TEMPORAL_ADDRESS"],
            s3_endpoint=os.environ["GRIDCREW_TEST_S3_ENDPOINT"],
            s3_access_key=SecretStr(os.environ["GRIDCREW_TEST_S3_ACCESS_KEY"]),
            s3_secret_key=SecretStr(os.environ["GRIDCREW_TEST_S3_SECRET_KEY"]),
            s3_bucket="gridcrew-m2-s2-test",
        )
        object_store = S3ObjectStore(settings)
        await asyncio.to_thread(object_store.ensure_bucket)
        await asyncio.to_thread(
            object_store.put_bytes,
            f"test/tenants/{ids['tenant']}/artifacts/{ids['artifact']}/1.txt",
            INPUT_BYTES,
            media_type="text/plain",
            checksum=checksum,
        )
        task_store = SqlTaskStore.from_engine(application_engine)
        task_activity_store = SqlTaskActivityStore.from_engine(application_engine)
        task_activities = TaskControlActivities(
            task_activity_store, SqlTaskCompensationStore.from_engine(application_engine)
        )
        schedule_activities = ScheduleControlActivities(
            SqlScheduleStore.from_engine(application_engine),
            task_store,
            TaskService(authorization, task_store, environment="test"),
            temporal_client,
        )
        artifact_activities = ArtifactActivities(
            object_store,
            "gridcrew-m2-s4-test",
            task_activity_store,
            environment="test",
        )
        task_dispatcher = TemporalDispatchService(
            authorization,
            SqlTemporalDispatchStore.from_engine(application_engine),
            TemporalTaskClient(temporal_client),
            environment="test",
        )
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(
                Worker(
                    temporal_client,
                    task_queue=TASK_WORKFLOW_TASK_QUEUE,
                    workflows=[ScheduledEmployeeWorkflow, DigitalEmployeeTaskWorkflow],
                )
            )
            await stack.enter_async_context(
                Worker(
                    temporal_client,
                    task_queue=TASK_CONTROL_TASK_QUEUE,
                    activities=[
                        schedule_activities.start_occurrence,
                        schedule_activities.check_task,
                        task_activities.prepare_task,
                        task_activities.compensate_result,
                        task_activities.mark_compensation_pending,
                        task_activities.record_result,
                    ],
                )
            )
            await stack.enter_async_context(
                Worker(
                    temporal_client,
                    task_queue=TASK_ARTIFACT_TASK_QUEUE,
                    activities=[artifact_activities.inspect_task_artifact],
                )
            )
            occurrence_task_id = None
            for _ in range(100):
                async with migration_engine.connect() as connection:
                    occurrence_task_id = await connection.scalar(
                        text(
                            "SELECT task_id FROM schedule_occurrences "
                            "WHERE tenant_id = :tenant AND schedule_id = :schedule"
                        ),
                        {"tenant": ids["tenant"], "schedule": created.id},
                    )
                if occurrence_task_id is not None:
                    break
                await asyncio.sleep(0.1)
            assert occurrence_task_id is not None
            late_runs = await service.list_runs(
                subject, deleted_before_start.id, limit=5, cursor=None
            )
            for _ in range(100):
                if late_runs.items:
                    break
                await asyncio.sleep(0.1)
                late_runs = await service.list_runs(
                    subject, deleted_before_start.id, limit=5, cursor=None
                )
            assert len(late_runs.items) == 1
            assert late_runs.items[0].occurrence_key == f"manual:{late_manual.command_id}"
            task_dispatch = await task_dispatcher.run_once("s4-occurrence-dispatcher")
            assert task_dispatch.acknowledged >= 1
            run = temporal_client.get_workflow_handle(
                old_action.action.workflow_id,
                run_id=old_action.action.first_execution_run_id,
                result_type=ScheduledWorkflowResult,
            )
            scheduled_result = await asyncio.wait_for(run.result(), timeout=40)
            assert scheduled_result.task_id == occurrence_task_id
            assert scheduled_result.task_status == "completed"
            task_record = await task_store.get_task(ids["tenant"], occurrence_task_id)
            assert task_record is not None and task_record.deliverables
            assert task_record.goal == template.goal
            late_run = temporal_client.get_workflow_handle(
                late_action.workflow_id,
                run_id=late_action.first_execution_run_id,
                result_type=ScheduledWorkflowResult,
            )
            late_result = await asyncio.wait_for(late_run.result(), timeout=40)
            assert late_result.task_id == late_runs.items[0].task_id
            assert late_result.task_status == "completed"
            manual_key = f"s4-manual-{uuid4().hex}"
            manual_receipt = await service.request_trigger(
                subject,
                created.id,
                expected_version=6,
                reason="Run a distinct manual verification",
                idempotency_key=manual_key,
            )
            assert manual_receipt.status == "pending"
            await state_dispatcher.run_once("s4-state-dispatcher")
            assert (
                await service.get_control_receipt(subject, created.id, manual_receipt.command_id)
            ).status == "acknowledged"
            repeated_manual = await service.request_trigger(
                subject,
                created.id,
                expected_version=6,
                reason="Run a distinct manual verification",
                idempotency_key=manual_key,
            )
            assert repeated_manual.command_id == manual_receipt.command_id
            revised_action = None
            for _ in range(100):
                actions = (await schedule_handle.describe()).info.recent_actions
                if len(actions) >= 2:
                    revised_action = actions[-1]
                    break
                await asyncio.sleep(0.1)
            assert revised_action is not None
            assert isinstance(revised_action.action, ScheduleActionExecutionStartWorkflow)
            revised_task_id = None
            for _ in range(100):
                async with migration_engine.connect() as connection:
                    revised_task_id = await connection.scalar(
                        text(
                            "SELECT task_id FROM schedule_occurrences "
                            "WHERE tenant_id = :tenant AND schedule_id = :schedule "
                            "AND task_id <> :old_task"
                        ),
                        {
                            "tenant": ids["tenant"],
                            "schedule": created.id,
                            "old_task": occurrence_task_id,
                        },
                    )
                if revised_task_id is not None:
                    break
                await asyncio.sleep(0.1)
            assert revised_task_id is not None
            revised_dispatch = await task_dispatcher.run_once("s4-revised-occurrence")
            assert revised_dispatch.acknowledged >= 1
            revised_run = temporal_client.get_workflow_handle(
                revised_action.action.workflow_id,
                run_id=revised_action.action.first_execution_run_id,
                result_type=ScheduledWorkflowResult,
            )
            revised_result = await asyncio.wait_for(revised_run.result(), timeout=40)
            assert revised_result.task_id == revised_task_id
            assert revised_result.task_status == "completed"
            revised_task = await task_store.get_task(ids["tenant"], revised_task_id)
            assert revised_task is not None and revised_task.goal == revised_template.goal
            distinct_manual = await service.request_trigger(
                subject,
                created.id,
                expected_version=6,
                reason="A fresh manual command is not a retry of the previous one",
                idempotency_key=f"s4-second-manual-{uuid4().hex}",
            )
            await state_dispatcher.run_once("s4-state-dispatcher")
            assert (
                await service.get_control_receipt(subject, created.id, distinct_manual.command_id)
            ).status == "acknowledged"
            distinct_action = None
            for _ in range(100):
                actions = (await schedule_handle.describe()).info.recent_actions
                if len(actions) >= 3:
                    distinct_action = actions[-1]
                    break
                await asyncio.sleep(0.1)
            assert distinct_action is not None
            assert isinstance(distinct_action.action, ScheduleActionExecutionStartWorkflow)
            distinct_task_id = None
            for _ in range(100):
                async with migration_engine.connect() as connection:
                    distinct_task_id = await connection.scalar(
                        text(
                            "SELECT task_id FROM schedule_occurrences "
                            "WHERE tenant_id = :tenant AND schedule_id = :schedule "
                            "AND occurrence_key = :occurrence_key"
                        ),
                        {
                            "tenant": ids["tenant"],
                            "schedule": created.id,
                            "occurrence_key": f"manual:{distinct_manual.command_id}",
                        },
                    )
                if distinct_task_id is not None:
                    break
                await asyncio.sleep(0.1)
            assert distinct_task_id is not None
            assert distinct_task_id != revised_task_id
            distinct_dispatch = await task_dispatcher.run_once("s4-distinct-manual")
            assert distinct_dispatch.acknowledged >= 1
            distinct_run = temporal_client.get_workflow_handle(
                distinct_action.action.workflow_id,
                run_id=distinct_action.action.first_execution_run_id,
                result_type=ScheduledWorkflowResult,
            )
            distinct_result = await asyncio.wait_for(distinct_run.result(), timeout=40)
            assert distinct_result.task_id == distinct_task_id
            assert distinct_result.task_status == "completed"
            first_run_page = await service.list_runs(subject, created.id, limit=2, cursor=None)
            assert first_run_page.total == 3
            assert len(first_run_page.items) == 2
            assert first_run_page.next_cursor is not None
            second_run_page = await service.list_runs(
                subject, created.id, limit=2, cursor=first_run_page.next_cursor
            )
            assert second_run_page.total == 3
            assert second_run_page.next_cursor is None
            all_run_items = (*first_run_page.items, *second_run_page.items)
            assert {item.task_id for item in all_run_items} == {
                occurrence_task_id,
                revised_task_id,
                distinct_task_id,
            }
            assert {
                item.occurrence_key for item in all_run_items if item.trigger_kind == "manual"
            } == {
                f"manual:{manual_receipt.command_id}",
                f"manual:{distinct_manual.command_id}",
            }
            assert any(item.trigger_kind == "scheduled" for item in all_run_items)
            other_tenant = AuthorizationSubject(
                principal_id=ids["owner"],
                actor_type=ActorType.HUMAN,
                authentication_method=AuthenticationMethod.BROWSER_SESSION,
                tenant_id=uuid4(),
                source_fingerprint="s4-other-tenant",
                correlation_id="s4-other-tenant",
                trace_id="s4-other-tenant",
            )
            with pytest.raises(ResourceNotFound):
                await service.list_runs(other_tenant, created.id, limit=1, cursor=None)
            nominal_time = datetime.now(UTC).replace(second=0, microsecond=0) - timedelta(
                minutes=30
            )
            backfill_spec = ScheduleSpecInput.model_validate(
                {
                    "timing": {"kind": "interval", "every_seconds": 60},
                    "time_zone": "UTC",
                    "start_at": nominal_time,
                    "end_at": nominal_time + timedelta(minutes=10),
                    "overlap_policy": "skip",
                    "catchup_window_seconds": 300,
                    "max_backfill_occurrences": 5,
                }
            )
            backfill_binding = await service.create_schedule(
                subject,
                business_key=f"s4-backfill-{uuid4().hex}",
                workspace_id=ids["workspace"],
                employee_release_id=ids["release"],
                service_principal_id=service_id,
                spec=backfill_spec,
                task_template=template,
                reason="Test duplicate nominal backfill",
                idempotency_key=f"s4-backfill-{uuid4().hex}",
            )
            backfill_temporal_schedule_id = backfill_binding.temporal_schedule_id
            backfill_create = await dispatcher.run_once("s4-backfill-dispatcher")
            assert backfill_create.acknowledged == 1
            backfill_handle = temporal_client.get_schedule_handle(backfill_temporal_schedule_id)
            mirrored = await service.get_schedule(subject, backfill_binding.id)
            assert (await inspect_schedule_sync(mirrored, temporal_client)).status == "current"
            await backfill_handle.unpause()
            drift = await inspect_schedule_sync(mirrored, temporal_client)
            assert (drift.status, drift.differences) == ("drifted", ["state"])
            await backfill_handle.pause()
            assert (await inspect_schedule_sync(mirrored, temporal_client)).status == "current"
            backfill_task_id = None
            for run_number in (1, 2):
                backfill_key = f"s4-backfill-command-{uuid4().hex}"
                backfill_receipt = await service.request_backfill(
                    subject,
                    backfill_binding.id,
                    expected_version=1,
                    start_at=nominal_time - timedelta(seconds=1),
                    end_at=nominal_time + timedelta(seconds=1),
                    reason="Recover one fixed historical occurrence",
                    idempotency_key=backfill_key,
                )
                assert (await state_dispatcher.run_once("s4-state-dispatcher")).acknowledged == 1
                assert (
                    await service.get_control_receipt(
                        subject, backfill_binding.id, backfill_receipt.command_id
                    )
                ).status == "acknowledged"
                replay = await service.request_backfill(
                    subject,
                    backfill_binding.id,
                    expected_version=1,
                    start_at=nominal_time - timedelta(seconds=1),
                    end_at=nominal_time + timedelta(seconds=1),
                    reason="Recover one fixed historical occurrence",
                    idempotency_key=backfill_key,
                )
                assert replay.command_id == backfill_receipt.command_id
                backfill_action = None
                for _ in range(100):
                    actions = (await backfill_handle.describe()).info.recent_actions
                    if len(actions) >= run_number:
                        backfill_action = actions[-1]
                        break
                    await asyncio.sleep(0.1)
                assert backfill_action is not None
                assert isinstance(backfill_action.action, ScheduleActionExecutionStartWorkflow)
                for _ in range(100):
                    async with migration_engine.connect() as connection:
                        backfill_task_id = await connection.scalar(
                            text(
                                "SELECT task_id FROM schedule_occurrences "
                                "WHERE tenant_id = :tenant AND schedule_id = :schedule"
                            ),
                            {"tenant": ids["tenant"], "schedule": backfill_binding.id},
                        )
                    if backfill_task_id is not None:
                        break
                    await asyncio.sleep(0.1)
                assert backfill_task_id is not None
                if run_number == 1:
                    task_dispatch = await task_dispatcher.run_once("s4-backfill-task")
                    assert task_dispatch.acknowledged >= 1
                backfill_run = temporal_client.get_workflow_handle(
                    backfill_action.action.workflow_id,
                    run_id=backfill_action.action.first_execution_run_id,
                    result_type=ScheduledWorkflowResult,
                )
                backfill_result = await asyncio.wait_for(backfill_run.result(), timeout=40)
                assert backfill_result.task_id == backfill_task_id
                assert backfill_result.task_status == "completed"
            async with migration_engine.connect() as connection:
                backfill_occurrence_count = await connection.scalar(
                    text(
                        "SELECT count(*) FROM schedule_occurrences "
                        "WHERE tenant_id = :tenant AND schedule_id = :schedule"
                    ),
                    {"tenant": ids["tenant"], "schedule": backfill_binding.id},
                )
            assert backfill_occurrence_count == 1
            backfill_runs = await service.list_runs(
                subject, backfill_binding.id, limit=5, cursor=None
            )
            assert len(backfill_runs.items) == 1
            assert backfill_runs.items[0].trigger_kind == "backfill"
            first_overlap = await service.request_trigger(
                subject,
                backfill_binding.id,
                expected_version=1,
                reason="Hold the overlap slot for the real Task lifetime",
                idempotency_key=f"s4-overlap-first-{uuid4().hex}",
            )
            assert (await state_dispatcher.run_once("s4-state-dispatcher")).acknowledged == 1
            first_overlap_action = None
            for _ in range(100):
                info = (await backfill_handle.describe()).info
                if len(info.running_actions) == 1 and info.num_actions == 3:
                    first_overlap_action = info.recent_actions[-1].action
                    break
                await asyncio.sleep(0.1)
            assert isinstance(first_overlap_action, ScheduleActionExecutionStartWorkflow)
            for _ in range(100):
                runs_before_dispatch = await service.list_runs(
                    subject, backfill_binding.id, limit=5, cursor=None
                )
                if len(runs_before_dispatch.items) == 2:
                    break
                await asyncio.sleep(0.1)
            assert len(runs_before_dispatch.items) == 2
            assert any(
                item.occurrence_key == f"manual:{first_overlap.command_id}"
                for item in runs_before_dispatch.items
            )
            second_overlap = await service.request_trigger(
                subject,
                backfill_binding.id,
                expected_version=1,
                reason="Skip while the previous Task has not started",
                idempotency_key=f"s4-overlap-skipped-{uuid4().hex}",
            )
            assert (await state_dispatcher.run_once("s4-state-dispatcher")).acknowledged == 1
            for _ in range(100):
                info = (await backfill_handle.describe()).info
                if info.num_actions_skipped_overlap >= 1:
                    break
                await asyncio.sleep(0.1)
            assert info.num_actions_skipped_overlap >= 1
            assert info.num_actions == 3
            assert (
                await service.get_control_receipt(
                    subject, backfill_binding.id, second_overlap.command_id
                )
            ).status == "acknowledged"
            assert (await task_dispatcher.run_once("s4-overlap-task")).acknowledged >= 1
            first_overlap_run = temporal_client.get_workflow_handle(
                first_overlap_action.workflow_id,
                run_id=first_overlap_action.first_execution_run_id,
                result_type=ScheduledWorkflowResult,
            )
            assert (await asyncio.wait_for(first_overlap_run.result(), timeout=40)).task_status == (
                "completed"
            )
            assert (
                await service.list_runs(subject, backfill_binding.id, limit=5, cursor=None)
            ).total == 2
            buffer_spec = backfill_spec.model_copy(update={"overlap_policy": "buffer_one"})
            buffer_revision = await service.request_revision(
                subject,
                backfill_binding.id,
                expected_version=1,
                spec=buffer_spec,
                task_template=template,
                reason="Bound concurrent employee work to one buffered occurrence",
                idempotency_key=f"s4-buffer-revision-{uuid4().hex}",
            )
            assert (await state_dispatcher.run_once("s4-state-dispatcher")).acknowledged == 1
            assert (
                await service.get_control_receipt(
                    subject, backfill_binding.id, buffer_revision.command_id
                )
            ).status == "acknowledged"
            assert (await service.get_schedule(subject, backfill_binding.id)).current_revision == 2
            buffer_first = await service.request_trigger(
                subject,
                backfill_binding.id,
                expected_version=2,
                reason="Hold BufferOne slot while Task dispatch is delayed",
                idempotency_key=f"s4-buffer-first-{uuid4().hex}",
            )
            assert (await state_dispatcher.run_once("s4-state-dispatcher")).acknowledged == 1
            first_buffer_action = None
            for _ in range(100):
                info = (await backfill_handle.describe()).info
                if len(info.running_actions) == 1 and info.num_actions == 4:
                    first_buffer_action = info.recent_actions[-1].action
                    break
                await asyncio.sleep(0.1)
            assert isinstance(first_buffer_action, ScheduleActionExecutionStartWorkflow)
            for _ in range(100):
                buffered_runs = await service.list_runs(
                    subject, backfill_binding.id, limit=10, cursor=None
                )
                if buffered_runs.total == 3:
                    break
                await asyncio.sleep(0.1)
            assert buffered_runs.total == 3
            assert any(
                item.occurrence_key == f"manual:{buffer_first.command_id}"
                for item in buffered_runs.items
            )
            for number in (2, 3):
                buffered = await service.request_trigger(
                    subject,
                    backfill_binding.id,
                    expected_version=2,
                    reason=f"Keep at most one pending occurrence {number}",
                    idempotency_key=f"s4-buffer-{number}-{uuid4().hex}",
                )
                assert (await state_dispatcher.run_once("s4-state-dispatcher")).acknowledged == 1
                assert (
                    await service.get_control_receipt(
                        subject, backfill_binding.id, buffered.command_id
                    )
                ).status == "acknowledged"
            assert (await backfill_handle.describe()).info.num_actions == 4
            assert (await task_dispatcher.run_once("s4-buffer-first-task")).acknowledged >= 1
            buffer_first_run = temporal_client.get_workflow_handle(
                first_buffer_action.workflow_id,
                run_id=first_buffer_action.first_execution_run_id,
                result_type=ScheduledWorkflowResult,
            )
            assert (await asyncio.wait_for(buffer_first_run.result(), timeout=40)).task_status == (
                "completed"
            )
            second_buffer_action = None
            for _ in range(100):
                info = (await backfill_handle.describe()).info
                if info.num_actions == 5:
                    second_buffer_action = info.recent_actions[-1].action
                    break
                await asyncio.sleep(0.1)
            assert isinstance(second_buffer_action, ScheduleActionExecutionStartWorkflow)
            for _ in range(100):
                buffered_runs = await service.list_runs(
                    subject, backfill_binding.id, limit=10, cursor=None
                )
                if buffered_runs.total == 4:
                    break
                await asyncio.sleep(0.1)
            assert buffered_runs.total == 4
            assert (await task_dispatcher.run_once("s4-buffer-second-task")).acknowledged >= 1
            buffer_second_run = temporal_client.get_workflow_handle(
                second_buffer_action.workflow_id,
                run_id=second_buffer_action.first_execution_run_id,
                result_type=ScheduledWorkflowResult,
            )
            assert (await asyncio.wait_for(buffer_second_run.result(), timeout=40)).task_status == (
                "completed"
            )
            assert (await backfill_handle.describe()).info.num_actions == 5
            too_many = await service.request_backfill(
                subject,
                backfill_binding.id,
                expected_version=2,
                start_at=nominal_time - timedelta(seconds=1),
                end_at=nominal_time + timedelta(minutes=5, seconds=1),
                reason="Reject more than five historical matches",
                idempotency_key=f"s4-backfill-over-limit-{uuid4().hex}",
            )
            assert (await state_dispatcher.run_once("s4-state-dispatcher")).rejected == 1
            rejected = await service.get_control_receipt(
                subject, backfill_binding.id, too_many.command_id
            )
            assert rejected.status == "rejected"
            assert rejected.error_code == "schedule_backfill_limit_exceeded"
            assert (
                await service.get_schedule(subject, backfill_binding.id)
            ).temporal_sync_status == "current"
            delete = await service.request_state_control(
                subject,
                backfill_binding.id,
                operation="delete",
                expected_version=2,
                reason="Stop future actions without deleting Task history",
                idempotency_key=f"s4-delete-{uuid4().hex}",
            )
            await state_dispatcher.run_once("s4-state-dispatcher")
            assert (
                await service.get_control_receipt(subject, backfill_binding.id, delete.command_id)
            ).status == "acknowledged"
            deleted_binding = await service.get_schedule(subject, backfill_binding.id)
            assert (deleted_binding.status, deleted_binding.version) == ("deleted", 3)
            with pytest.raises(RPCError) as missing_schedule:
                await backfill_handle.describe()
            assert missing_schedule.value.status is RPCStatusCode.NOT_FOUND
            backfill_temporal_schedule_id = None
            now = datetime.now(UTC)
            target_minute = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
            if target_minute - now < timedelta(seconds=20):
                target_minute += timedelta(minutes=1)
            automatic_spec = ScheduleSpecInput.model_validate(
                {
                    "timing": {
                        "kind": "daily",
                        "hour": target_minute.hour,
                        "minute": target_minute.minute,
                    },
                    "time_zone": "UTC",
                    "start_at": target_minute - timedelta(seconds=1),
                    "end_at": target_minute + timedelta(seconds=30),
                    "overlap_policy": "skip",
                    "catchup_window_seconds": 60,
                    "max_backfill_occurrences": 1,
                }
            )
            automatic_binding = await service.create_schedule(
                subject,
                business_key=f"s4-automatic-{uuid4().hex}",
                workspace_id=ids["workspace"],
                employee_release_id=ids["release"],
                service_principal_id=service_id,
                spec=automatic_spec,
                task_template=template,
                reason="Verify the clock-driven Temporal Schedule action",
                idempotency_key=f"s4-automatic-{uuid4().hex}",
            )
            auto_temporal_schedule_id = automatic_binding.temporal_schedule_id
            assert (await dispatcher.run_once("s4-auto-create")).acknowledged == 1
            automatic_enable = await service.request_state_control(
                subject,
                automatic_binding.id,
                operation="enable",
                expected_version=1,
                reason="Explicitly allow one future clock occurrence",
                idempotency_key=f"s4-auto-enable-{uuid4().hex}",
            )
            assert (await state_dispatcher.run_once("s4-auto-enable")).acknowledged == 1
            assert (
                await service.get_control_receipt(
                    subject, automatic_binding.id, automatic_enable.command_id
                )
            ).status == "acknowledged"
            automatic_runs = await service.list_runs(
                subject, automatic_binding.id, limit=5, cursor=None
            )
            deadline = datetime.now(UTC) + timedelta(seconds=100)
            while not automatic_runs.items and datetime.now(UTC) < deadline:
                await asyncio.sleep(0.2)
                automatic_runs = await service.list_runs(
                    subject, automatic_binding.id, limit=5, cursor=None
                )
            assert len(automatic_runs.items) == 1
            assert automatic_runs.items[0].trigger_kind == "scheduled"
            assert automatic_runs.items[0].scheduled_at == target_minute
            assert (await task_dispatcher.run_once("s4-auto-task")).acknowledged >= 1
            automatic_handle = temporal_client.get_schedule_handle(auto_temporal_schedule_id)
            automatic_action = (await automatic_handle.describe()).info.recent_actions[-1].action
            assert isinstance(automatic_action, ScheduleActionExecutionStartWorkflow)
            automatic_run = temporal_client.get_workflow_handle(
                automatic_action.workflow_id,
                run_id=automatic_action.first_execution_run_id,
                result_type=ScheduledWorkflowResult,
            )
            assert (await asyncio.wait_for(automatic_run.result(), timeout=40)).task_status == (
                "completed"
            )
            automatic_delete = await service.request_state_control(
                subject,
                automatic_binding.id,
                operation="delete",
                expected_version=2,
                reason="Stop future clock occurrences without canceling the completed Task",
                idempotency_key=f"s4-auto-delete-{uuid4().hex}",
            )
            assert (await state_dispatcher.run_once("s4-auto-delete")).acknowledged == 1
            assert (
                await service.get_control_receipt(
                    subject, automatic_binding.id, automatic_delete.command_id
                )
            ).status == "acknowledged"
            auto_temporal_schedule_id = None
            browser_business_key = f"s4-browser-{uuid4().hex}"
            browser_binding = await service.create_schedule(
                subject,
                business_key=browser_business_key,
                workspace_id=ids["workspace"],
                employee_release_id=ids["release"],
                service_principal_id=service_id,
                spec=spec,
                task_template=template,
                reason="Browser gate for real Schedule management",
                idempotency_key=f"s4-browser-create-{uuid4().hex}",
            )
            browser_temporal_schedule_id = browser_binding.temporal_schedule_id
            assert (await dispatcher.run_once("s4-browser-create")).acknowledged == 1
            admin_subject = await _real_oidc_subject(
                migration_engine,
                application_engine,
                settings,
                ids,
                username="local-admin",
                credential_env_name="GRIDCREW_KEYCLOAK_LOCAL_ADMIN_PASSWORD",
            )
            viewer_subject = await _real_oidc_subject(
                migration_engine,
                application_engine,
                settings,
                ids,
                principal_key="viewer",
            )
            assert admin_subject.principal_id != viewer_subject.principal_id
            await _browser_schedule_round(
                settings,
                browser_binding.id,
                browser_business_key,
                dispatcher,
                state_dispatcher,
                task_dispatcher,
            )
            assert (await service.get_schedule(subject, browser_binding.id)).status == "deleted"
            browser_temporal_schedule_id = None
            async with migration_engine.connect() as connection:
                occurrences_before_employee_disable = await connection.scalar(
                    text(
                        "SELECT count(*) FROM schedule_occurrences "
                        "WHERE tenant_id = :tenant AND schedule_id = :schedule"
                    ),
                    {"tenant": ids["tenant"], "schedule": created.id},
                )
                tasks_before_employee_disable = await connection.scalar(
                    text("SELECT count(*) FROM tasks WHERE tenant_id = :tenant"),
                    {"tenant": ids["tenant"]},
                )
            actions_before_employee_disable = (await schedule_handle.describe()).info.num_actions
            async with migration_engine.begin() as connection:
                await connection.execute(
                    text("UPDATE digital_employees SET status = 'disabled' WHERE id = :id"),
                    {"id": ids["employee"]},
                )
            try:
                await schedule_handle.trigger()
                disabled_employee_action = None
                for _ in range(100):
                    schedule_info = (await schedule_handle.describe()).info
                    if schedule_info.num_actions > actions_before_employee_disable:
                        disabled_employee_action = schedule_info.recent_actions[-1].action
                        break
                    await asyncio.sleep(0.1)
                assert isinstance(disabled_employee_action, ScheduleActionExecutionStartWorkflow)
                disabled_employee_run = temporal_client.get_workflow_handle(
                    disabled_employee_action.workflow_id,
                    run_id=disabled_employee_action.first_execution_run_id,
                    result_type=ScheduledWorkflowResult,
                )
                with pytest.raises(WorkflowFailureError):
                    await asyncio.wait_for(disabled_employee_run.result(), timeout=30)
                async with migration_engine.connect() as connection:
                    assert (
                        await connection.scalar(
                            text(
                                "SELECT count(*) FROM schedule_occurrences "
                                "WHERE tenant_id = :tenant AND schedule_id = :schedule"
                            ),
                            {"tenant": ids["tenant"], "schedule": created.id},
                        )
                        == occurrences_before_employee_disable
                    )
                    assert (
                        await connection.scalar(
                            text("SELECT count(*) FROM tasks WHERE tenant_id = :tenant"),
                            {"tenant": ids["tenant"]},
                        )
                        == tasks_before_employee_disable
                    )
            finally:
                async with migration_engine.begin() as connection:
                    await connection.execute(
                        text("UPDATE digital_employees SET status = 'active' WHERE id = :id"),
                        {"id": ids["employee"]},
                    )
            revoked_before_dispatch = await service.create_schedule(
                subject,
                business_key=f"s4-before-revoke-{uuid4().hex}",
                workspace_id=ids["workspace"],
                employee_release_id=ids["release"],
                service_principal_id=service_id,
                spec=spec,
                task_template=template,
                reason="Verify revocation at dispatch claim",
                idempotency_key=f"s4-before-revoke-{uuid4().hex}",
            )
            pending_resume = await service.request_state_control(
                subject,
                created.id,
                operation="resume",
                expected_version=6,
                reason="Verify service revocation before Temporal unpause",
                idempotency_key=f"s4-revoked-resume-{uuid4().hex}",
            )
            async with migration_engine.begin() as connection:
                await connection.execute(
                    text("UPDATE service_identities SET status = 'disabled' WHERE id = :id"),
                    {"id": service_identity_id},
                )
            await state_dispatcher.run_once("s4-state-dispatcher")
            assert (
                await service.get_control_receipt(subject, created.id, pending_resume.command_id)
            ).status == "rejected"
            assert (await service.get_schedule(subject, created.id)).status == "paused"
            assert (
                await service.get_schedule(subject, created.id)
            ).temporal_sync_status == "current"
            assert (await schedule_handle.describe()).schedule.state.paused
            actions_before_service_revoke = (await schedule_handle.describe()).info.num_actions
            await schedule_handle.trigger()
            revoked_action = None
            for _ in range(100):
                schedule_info = (await schedule_handle.describe()).info
                if schedule_info.num_actions > actions_before_service_revoke:
                    revoked_action = schedule_info.recent_actions[-1]
                    break
                await asyncio.sleep(0.1)
            assert revoked_action is not None
            assert isinstance(revoked_action.action, ScheduleActionExecutionStartWorkflow)
            revoked_run = temporal_client.get_workflow_handle(
                revoked_action.action.workflow_id,
                run_id=revoked_action.action.first_execution_run_id,
                result_type=ScheduledWorkflowResult,
            )
            with pytest.raises(WorkflowFailureError):
                await asyncio.wait_for(revoked_run.result(), timeout=30)
            async with migration_engine.connect() as connection:
                occurrence_count = await connection.scalar(
                    text(
                        "SELECT count(*) FROM schedule_occurrences "
                        "WHERE tenant_id = :tenant AND schedule_id = :schedule"
                    ),
                    {"tenant": ids["tenant"], "schedule": created.id},
                )
            assert occurrence_count == 3
            cleanup_delete = await service.request_state_control(
                subject,
                created.id,
                operation="delete",
                expected_version=6,
                reason="A rejected resume must not prevent stopping future actions",
                idempotency_key=f"s4-delete-after-rejection-{uuid4().hex}",
            )
            await state_dispatcher.run_once("s4-state-dispatcher")
            assert (
                await service.get_control_receipt(subject, created.id, cleanup_delete.command_id)
            ).status == "acknowledged"
            assert (await service.get_schedule(subject, created.id)).status == "deleted"
            created_temporal_schedule_id = None
        revoked_batch = await dispatcher.run_once("s4-test-dispatcher")
        assert revoked_batch.claimed == 0
        async with migration_engine.connect() as connection:
            revoked_status = await connection.scalar(
                text(
                    "SELECT status FROM temporal_dispatch_records "
                    "WHERE kind = 'schedule_control' AND target_id = :id"
                ),
                {"id": revoked_before_dispatch.id},
            )
        assert revoked_status == "rejected"
        with pytest.raises(AuthorizationDenied):
            await service.create_schedule(
                subject,
                business_key=f"s4-denied-{uuid4().hex}",
                workspace_id=ids["workspace"],
                employee_release_id=ids["release"],
                service_principal_id=service_id,
                spec=spec,
                task_template=template,
                reason=values["reason"],
                idempotency_key=f"s4-denied-{uuid4().hex}",
            )
    finally:
        if browser_temporal_schedule_id is not None:
            temporal_client = await Client.connect(os.environ["GRIDCREW_TEST_TEMPORAL_ADDRESS"])
            await temporal_client.get_schedule_handle(browser_temporal_schedule_id).delete()
        if deleted_before_start_temporal_schedule_id is not None:
            temporal_client = await Client.connect(os.environ["GRIDCREW_TEST_TEMPORAL_ADDRESS"])
            await temporal_client.get_schedule_handle(
                deleted_before_start_temporal_schedule_id
            ).delete()
        if auto_temporal_schedule_id is not None:
            temporal_client = await Client.connect(os.environ["GRIDCREW_TEST_TEMPORAL_ADDRESS"])
            await temporal_client.get_schedule_handle(auto_temporal_schedule_id).delete()
        if backfill_temporal_schedule_id is not None:
            temporal_client = await Client.connect(os.environ["GRIDCREW_TEST_TEMPORAL_ADDRESS"])
            await temporal_client.get_schedule_handle(backfill_temporal_schedule_id).delete()
        if created_temporal_schedule_id is not None:
            temporal_client = await Client.connect(os.environ["GRIDCREW_TEST_TEMPORAL_ADDRESS"])
            await temporal_client.get_schedule_handle(created_temporal_schedule_id).delete()
        await application_engine.dispose()
        await migration_engine.dispose()
