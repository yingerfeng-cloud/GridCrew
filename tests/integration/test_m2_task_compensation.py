"""Real Temporal cancellation after a verified delivery, with a lost cleanup reply."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from contextlib import AsyncExitStack
from typing import Any, cast
from uuid import UUID, uuid4

import httpx2
import pytest
from alembic import command
from alembic.config import Config
from google.protobuf.duration_pb2 import Duration
from gridcrew_api import create_app
from gridcrew_api.runtime import ApiRuntime, InfrastructureRuntime
from gridcrew_application import (
    AuthenticationMethod,
    AuthorizationService,
    AuthorizationSubject,
    ResourceConflict,
    TaskService,
    TemporalCommandDispatchService,
    TemporalDispatchService,
    UpdateDeliveryResult,
    UpdateDispatch,
    task_workflow_id,
)
from gridcrew_config import Environment, Settings
from gridcrew_contracts import (
    CommandProcessingResult,
    CompensateTaskResult,
    CompleteTaskRecoveryCommandInput,
    PrepareTaskActivityResult,
    RecordTaskResultInput,
    TaskLifecycleCommandMessage,
    TaskWorkflowInput,
)
from gridcrew_dispatcher.main import TemporalCommandClient, TemporalTaskClient
from gridcrew_dispatcher.observation import COMPONENTS, ExecutionMetrics, ExecutionObserver
from gridcrew_domain import ActorType
from gridcrew_object_store import S3ObjectStore
from gridcrew_observability.privacy import error_type
from gridcrew_persistence import (
    SqlAuthorizationReader,
    SqlSecurityAuditWriter,
    SqlTaskActivityStore,
    SqlTaskCommandStore,
    SqlTaskCompensationStore,
    SqlTaskLifecycleStore,
    SqlTaskStore,
    SqlTemporalDispatchStore,
)
from gridcrew_persistence.dispatch import _append_execution_event
from gridcrew_persistence.models import AuditEvent
from gridcrew_persistence.observation import SqlExecutionObservationReader
from gridcrew_temporal_workflows import (
    DATA_CONVERTER,
    TASK_ARTIFACT_TASK_QUEUE,
    TASK_COMPENSATE_ACTIVITY_NAME,
    TASK_CONTROL_TASK_QUEUE,
    TASK_RECORD_RESULT_ACTIVITY_NAME,
    TASK_WORKFLOW_TASK_QUEUE,
    DigitalEmployeeTaskWorkflow,
)
from gridcrew_temporal_workflows.runtime_logging import safe_temporal_runtime
from gridcrew_worker_artifact.activities import ArtifactActivities
from gridcrew_worker_tool.task_activities import TaskControlActivities
from gridcrew_worker_tool.task_lifecycle import TaskLifecycleActivities
from pydantic import SecretStr
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from temporalio import activity
from temporalio.api.enums.v1 import EventType
from temporalio.api.workflowservice.v1 import RegisterNamespaceRequest
from temporalio.client import Client, WorkflowFailureError
from temporalio.exceptions import CancelledError
from temporalio.worker import Replayer, Worker

from tests.integration.m2_execution_observation import (
    export_snapshot,
    owned_empty_observation_database,
    point_value,
    read_snapshot,
)
from tests.integration.m2_s5_owned_outbox import verify_owned_task_outbox
from tests.integration.test_m1_role_matrix import seed_baseline_role
from tests.integration.test_m2_approval_delivery import _browser_session_token
from tests.integration.test_m2_task_delivery import (
    INPUT_BYTES,
    ROOT,
    _database_urls,
    _real_oidc_subject,
    _seed_task_source,
)
from tests.m2_history_archive import capture_fixture_history


class _LostCompensationReply(SqlTaskCompensationStore):
    calls = 0
    owned_task_id: UUID | None = None

    async def compensate_inspection(
        self,
        request: TaskWorkflowInput,
        *,
        namespace: str,
        workflow_id: str,
        run_id: str,
        native_activity_id: str | None = None,
    ) -> CompensateTaskResult:
        if self.owned_task_id is not None and request.task_id != self.owned_task_id:
            return await SqlTaskCompensationStore.compensate_inspection(
                self,
                request,
                namespace=namespace,
                workflow_id=workflow_id,
                run_id=run_id,
                native_activity_id=native_activity_id,
            )
        self.calls += 1
        result = await super().compensate_inspection(
            request,
            namespace=namespace,
            workflow_id=workflow_id,
            run_id=run_id,
            native_activity_id=native_activity_id,
        )
        if self.calls == 1:
            raise OSError("injected lost completion reply after compensation committed")
        return result


class _PausedRecordControl(TaskControlActivities):
    def __init__(
        self,
        store: SqlTaskActivityStore,
        compensation: SqlTaskCompensationStore,
        owned_task_id: UUID,
    ) -> None:
        super().__init__(store, compensation)
        self.record_started = asyncio.Event()
        self.owned_task_id = owned_task_id

    @activity.defn(name=TASK_RECORD_RESULT_ACTIVITY_NAME)
    async def record_result(self, request: RecordTaskResultInput) -> PrepareTaskActivityResult:
        if request.request.task_id != self.owned_task_id:
            return await super().record_result(request)
        # Actual Artifact/Evidence have already committed. Hold the next Activity
        # until native Temporal cancellation arrives through the real heartbeat.
        self.record_started.set()
        while True:
            activity.heartbeat({"phase": "s5-post-delivery-cancel-window"})
            await asyncio.sleep(0.1)


class _FailedUntilReleased(_LostCompensationReply):
    released = False
    failed_calls = 0

    async def compensate_inspection(
        self,
        request: TaskWorkflowInput,
        *,
        namespace: str,
        workflow_id: str,
        run_id: str,
        native_activity_id: str | None = None,
    ) -> CompensateTaskResult:
        if self.owned_task_id is not None and request.task_id != self.owned_task_id:
            return await SqlTaskCompensationStore.compensate_inspection(
                self,
                request,
                namespace=namespace,
                workflow_id=workflow_id,
                run_id=run_id,
                native_activity_id=native_activity_id,
            )
        if not self.released:
            self.failed_calls += 1
            raise OSError("injected unavailable compensation persistence")
        return await super().compensate_inspection(
            request,
            namespace=namespace,
            workflow_id=workflow_id,
            run_id=run_id,
            native_activity_id=native_activity_id,
        )


class _LostCancelReceipt(SqlTaskLifecycleStore):
    calls = 0
    recovery_finish_calls = 0
    fail_recovery_completion = False
    owned_task_id: UUID | None = None

    async def finish_recovery(
        self,
        request: CompleteTaskRecoveryCommandInput,
        *,
        namespace: str,
        workflow_id: str,
        run_id: str,
    ) -> CommandProcessingResult:
        owned = self.owned_task_id is None or request.message.task_id == self.owned_task_id
        if owned:
            self.recovery_finish_calls += 1
        if owned and self.fail_recovery_completion:
            raise OSError("injected unavailable final recovery receipt")
        return await super().finish_recovery(
            request, namespace=namespace, workflow_id=workflow_id, run_id=run_id
        )

    async def finish_cancel(
        self,
        message: TaskLifecycleCommandMessage,
        *,
        namespace: str,
        workflow_id: str,
        run_id: str,
        cancel_event_id: int,
    ) -> CommandProcessingResult:
        owned = self.owned_task_id is None or message.task_id == self.owned_task_id
        if owned:
            self.calls += 1
        if owned and self.calls == 1:
            raise OSError("injected lost cancellation acknowledgement before durable completion")
        return await super().finish_cancel(
            message,
            namespace=namespace,
            workflow_id=workflow_id,
            run_id=run_id,
            cancel_event_id=cancel_event_id,
        )


async def _wait_phase(handle: object, phase: str) -> None:
    # Typed handle is resolved below; bounded polling observes a live Workflow Query,
    # never changes a database row to choose recovery.
    from temporalio.client import WorkflowHandle

    assert isinstance(handle, WorkflowHandle)

    async def wait() -> None:
        for _ in range(500):
            if (await handle.query("state"))["phase"] == phase:
                return
            await asyncio.sleep(0.1)
        raise AssertionError("Workflow did not enter its expected live phase")

    await asyncio.wait_for(wait(), timeout=50)


async def _http_command(
    settings: Settings,
    subject: AuthorizationSubject,
    engine: object,
    path: str,
    body: dict[str, object],
    *,
    status: int = 202,
    http: httpx2.AsyncClient | None = None,
) -> dict[str, object]:
    from sqlalchemy.ext.asyncio import AsyncEngine

    assert isinstance(engine, AsyncEngine)
    token = await _browser_session_token(engine, subject)
    if http is not None:
        http.cookies.set(settings.session_cookie_name, token)
        me = await http.get("/api/v1/me")
        assert me.status_code == 200
        response = await http.post(
            path,
            json=body,
            headers={
                "Origin": "http://127.0.0.1:5173",
                "X-CSRF-Token": me.json()["csrf_token"],
            },
        )
        assert response.status_code == status, response.text
        return cast(dict[str, object], response.json())
    runtime = InfrastructureRuntime(settings)
    app = create_app(settings, runtime_override=cast(ApiRuntime, runtime))
    try:
        async with app.router.lifespan_context(app):
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url="http://127.0.0.1:8000"
            ) as http:
                http.cookies.set(settings.session_cookie_name, token)
                me = await http.get("/api/v1/me")
                assert me.status_code == 200
                response = await http.post(
                    path,
                    json=body,
                    headers={
                        "Origin": "http://127.0.0.1:5173",
                        "X-CSRF-Token": me.json()["csrf_token"],
                    },
                )
                assert response.status_code == status, response.text
                return cast(dict[str, object], response.json())
    finally:
        await runtime.close()


@pytest.mark.integration
@pytest.mark.parametrize(
    "cancel_mode",
    [
        "native",
        "command",
        "command_pending",
        "command_revoked",
        "command_recovery_receipt_lost",
        "command_recovery_retry_failed",
    ],
)
async def test_real_cancel_compensates_delivery_once_and_fences_late_attempt(
    monkeypatch: pytest.MonkeyPatch,
    cancel_mode: str,
) -> None:
    needs_recovery = cancel_mode in {
        "command_pending",
        "command_recovery_receipt_lost",
        "command_recovery_retry_failed",
    }
    migration_url, application_url = _database_urls()
    address = os.environ.get("GRIDCREW_TEST_TEMPORAL_ADDRESS")
    endpoint = os.environ.get("GRIDCREW_TEST_S3_ENDPOINT")
    access_key = os.environ.get("GRIDCREW_TEST_S3_ACCESS_KEY")
    secret_key = os.environ.get("GRIDCREW_TEST_S3_SECRET_KEY")
    if not all((address, endpoint, access_key, secret_key)):
        pytest.skip("isolated real Temporal and S3 settings are required")
    assert address and endpoint and access_key and secret_key
    metrics_enabled = bool(os.environ.get("GRIDCREW_TEST_OTLP_ENDPOINT"))
    namespace = "default"
    database: str | None = None
    if metrics_enabled:
        assert os.environ.get("GRIDCREW_TEST_OTEL_METRICS_URL")
        database, migration_url, application_url = await owned_empty_observation_database(
            "gridcrew_test_s6_comp_observe"
        )
        namespace = "s6-comp-observe-" + uuid4().hex
        admin = await Client.connect(address, runtime=safe_temporal_runtime())
        await admin.workflow_service.register_namespace(
            RegisterNamespaceRequest(
                namespace=namespace, workflow_execution_retention_period=Duration(seconds=86400)
            )
        )
    monkeypatch.setenv("GRIDCREW_DATABASE_URL", migration_url)
    await asyncio.to_thread(command.upgrade, Config(ROOT / "migrations/alembic.ini"), "head")
    migration_engine = create_async_engine(migration_url)
    application_engine = create_async_engine(application_url)
    settings = Settings(
        env=Environment.TEST,
        database_url=SecretStr(application_url),
        s3_endpoint=endpoint,
        s3_access_key=SecretStr(access_key),
        s3_secret_key=SecretStr(secret_key),
        s3_bucket="gridcrew-m2-s5-test",
        temporal_address=address,
        temporal_namespace=namespace,
        otel_exporter_otlp_endpoint=os.environ.get(
            "GRIDCREW_TEST_OTLP_ENDPOINT", "http://127.0.0.1:4317"
        ),
        otel_prometheus_metrics_url=os.environ.get(
            "GRIDCREW_TEST_OTEL_METRICS_URL", "http://127.0.0.1:8889/metrics"
        ),
    )
    object_store = S3ObjectStore(settings)
    await asyncio.to_thread(object_store.ensure_bucket)
    try:
        ids, checksum = await _seed_task_source(migration_engine)
        await asyncio.to_thread(
            object_store.put_bytes,
            f"test/tenants/{ids['tenant']}/artifacts/{ids['artifact']}/1.txt",
            INPUT_BYTES,
            media_type="text/plain",
            checksum=checksum,
        )
        authorization = AuthorizationService(
            SqlAuthorizationReader.from_engine(application_engine),
            SqlSecurityAuditWriter.from_engine(application_engine),
        )
        tasks = TaskService(
            authorization, SqlTaskStore.from_engine(application_engine), environment="test"
        )
        subject = AuthorizationSubject(
            principal_id=ids["owner"],
            actor_type=ActorType.HUMAN,
            authentication_method=AuthenticationMethod.BROWSER_SESSION,
            tenant_id=ids["tenant"],
            source_fingerprint="s5-compensation-test",
            correlation_id="s5-compensation-test",
            trace_id="a" * 32,
        )
        if cancel_mode != "native":
            subject = await _real_oidc_subject(migration_engine, application_engine, settings, ids)
        task = await tasks.create_task(
            subject,
            business_key=f"s5-cancel-{uuid4().hex}",
            workspace_id=ids["workspace"],
            employee_release_id=ids["release"],
            goal="Verify actual bytes then cancel the delivered result",
            risk_level="low",
            artifact_id=ids["artifact"],
            artifact_version=1,
            expected_checksum=checksum,
            require_approval=False,
            reason="M2 S5 isolated native cancellation",
            idempotency_key=f"s5-cancel-{uuid4().hex}",
        )
        client = await Client.connect(
            address,
            namespace=namespace,
            data_converter=DATA_CONVERTER,
            runtime=safe_temporal_runtime(),
        )
        activity_store = SqlTaskActivityStore.from_engine(application_engine)
        compensation = (
            _FailedUntilReleased.from_engine(application_engine)
            if needs_recovery
            else _LostCompensationReply.from_engine(application_engine)
        )
        lifecycle_store = _LostCancelReceipt.from_engine(application_engine)
        lifecycle_store.owned_task_id = task.id
        compensation.owned_task_id = task.id
        lifecycle = TaskLifecycleActivities(lifecycle_store, client)
        command_store = SqlTaskCommandStore.from_engine(application_engine)

        class _ReportUpdateFailure(TemporalCommandClient):
            async def execute_update(self, dispatch: UpdateDispatch) -> UpdateDeliveryResult:
                try:
                    return await super().execute_update(dispatch)
                except Exception as error:
                    print("S5 Update failure type:", error_type(error))
                    raise

        update_dispatcher = TemporalCommandDispatchService(
            command_store, _ReportUpdateFailure(client, lifecycle_store)
        )
        control = _PausedRecordControl(activity_store, compensation, task.id)
        artifact = ArtifactActivities(object_store, "s5-test", activity_store, environment="test")
        dispatcher = TemporalDispatchService(
            authorization,
            SqlTemporalDispatchStore.from_engine(application_engine),
            TemporalTaskClient(client),
            environment="test",
        )
        async with AsyncExitStack() as stack:
            # Initialize once before the finite Activity window opens. A real browser
            # also reuses its running API rather than stopping telemetry per click.
            runtime = InfrastructureRuntime(settings)
            app = create_app(settings, runtime_override=cast(ApiRuntime, runtime))
            await stack.enter_async_context(app.router.lifespan_context(app))
            observer = (
                ExecutionObserver(SqlExecutionObservationReader(runtime.engine), client)
                if metrics_enabled
                else None
            )
            execution_metrics = (
                ExecutionMetrics(runtime.observability.meter, freshness_seconds=90)
                if metrics_enabled
                else None
            )
            observation_evidence: list[dict[str, Any]] = []
            http = await stack.enter_async_context(
                httpx2.AsyncClient(
                    transport=httpx2.ASGITransport(app=app), base_url="http://127.0.0.1:8000"
                )
            )
            for worker in (
                Worker(
                    client,
                    task_queue=TASK_WORKFLOW_TASK_QUEUE,
                    workflows=[DigitalEmployeeTaskWorkflow],
                    build_id="gridcrew-m2-s6-compensation-history-v1",
                ),
                Worker(
                    client,
                    task_queue=TASK_CONTROL_TASK_QUEUE,
                    activities=[
                        control.prepare_task,
                        control.record_result,
                        control.compensate_result,
                        control.mark_compensation_pending,
                        lifecycle.request_cancel,
                        lifecycle.accept_recovery,
                        lifecycle.complete_recovery,
                    ],
                ),
                Worker(
                    client,
                    task_queue=TASK_ARTIFACT_TASK_QUEUE,
                    activities=[artifact.inspect_task_artifact],
                ),
            ):
                await stack.enter_async_context(worker)
            assert (await dispatcher.run_once("s5-cancel-dispatch")).acknowledged >= 1
            await asyncio.wait_for(control.record_started.wait(), timeout=30)
            workflow_id = task_workflow_id(ids["tenant"], task.id)
            handle = client.get_workflow_handle(workflow_id)
            description = await handle.describe()
            request = TaskWorkflowInput(
                tenant_id=ids["tenant"],
                task_id=task.id,
                correlation_id="s5-compensation-test",
                trace_id="a" * 32,
            )
            late_source = await activity_store.load_inspection(
                request, namespace=namespace, workflow_id=workflow_id, run_id=description.run_id
            )
            assert late_source.existing_result is not None
            delivered = late_source.existing_result
            async with application_engine.connect() as connection:
                original = (
                    await connection.execute(
                        text(
                            "SELECT v.object_key, v.checksum, e.verification_details, "
                            "a.version AS artifact_version FROM artifact_versions v "
                            "JOIN artifacts a ON a.tenant_id = v.tenant_id "
                            "AND a.id = v.artifact_id JOIN evidence e ON e.id = :evidence "
                            "AND e.tenant_id = v.tenant_id WHERE v.tenant_id = :tenant "
                            "AND v.artifact_id = :artifact AND v.version = 1"
                        ),
                        {
                            "tenant": ids["tenant"],
                            "artifact": delivered.output_artifact_id,
                            "evidence": delivered.evidence_id,
                        },
                    )
                ).one()
            original_bytes = await asyncio.to_thread(object_store.get_bytes, original.object_key)
            assert hashlib.sha256(original_bytes).hexdigest() == delivered.output_checksum
            if cancel_mode == "native":
                await handle.cancel()
            else:
                detail = await tasks.get_task(subject, task.id)
                assert detail.execution is not None
                command_id = uuid4()
                body: dict[str, object] = {
                    "command_id": str(command_id),
                    "expected_projection_version": detail.execution.chain_sequence,
                    "reason": "M2 S5 actual authenticated cancellation",
                }
                path = f"/api/v1/tasks/{task.id}/cancel-requests"
                await _http_command(
                    settings,
                    subject,
                    application_engine,
                    path,
                    {
                        **body,
                        "command_id": str(uuid4()),
                        "expected_projection_version": detail.execution.chain_sequence + 1,
                    },
                    status=409,
                    http=http,
                )
                assert (await handle.describe()).close_time is None
                first = await _http_command(
                    settings, subject, application_engine, path, body, http=http
                )
                assert first["phase"] == "persisted"
                assert (await handle.describe()).close_time is None
                if cancel_mode == "command_revoked":
                    async with migration_engine.begin() as connection:
                        await connection.execute(
                            text(
                                "UPDATE role_assignments SET status='disabled', version=version+1 "
                                "WHERE tenant_id=:tenant AND principal_id=:owner "
                                "AND status='active'"
                            ),
                            ids,
                        )
                result = await update_dispatcher.run_once("s5-cancel-update")
                receipt = await command_store.get_receipt(ids["tenant"], task.id, command_id)
                assert receipt is not None
                if cancel_mode == "command_revoked":
                    assert result.rejected >= 1
                    assert (
                        receipt.phase == "rejected"
                        and receipt.result_code == "authorization_revoked"
                    )
                    assert lifecycle_store.calls == 0
                    pre_cleanup_history = await handle.fetch_history()
                    assert not any(
                        event.event_type
                        == EventType.Value("EVENT_TYPE_WORKFLOW_EXECUTION_CANCEL_REQUESTED")
                        for event in pre_cleanup_history.events
                    )
                    async with migration_engine.begin() as connection:
                        await connection.execute(
                            text(
                                "UPDATE role_assignments SET status='active', version=version+1 "
                                "WHERE tenant_id=:tenant AND principal_id=:owner "
                                "AND status='disabled'"
                            ),
                            ids,
                        )
                    await handle.cancel(reason="only this denied-command test cleanup")
                else:
                    assert result.acknowledged >= 1
                    assert (
                        receipt.phase == "completed" and receipt.result_code == "cancel_requested"
                    )
                    assert lifecycle_store.calls == 2
                if needs_recovery:
                    if observer is not None and execution_metrics is not None:
                        retrying = await read_snapshot(
                            observer,
                            lambda snapshot: (
                                snapshot.available == frozenset(COMPONENTS)
                                and point_value(snapshot, "activity.retrying") == 1
                            ),
                        )
                        observation_evidence.append(
                            await export_snapshot(
                                retrying,
                                execution_metrics,
                                runtime.observability.meter_provider,
                                "gridcrew_m2_alert_active",
                                1,
                                alert_code="activity_retrying",
                            )
                        )
                    await _wait_phase(handle, "compensation_pending")
                    assert isinstance(compensation, _FailedUntilReleased)
                    assert compensation.failed_calls == 6
                    detail = await tasks.get_task(subject, task.id)
                    assert detail.execution is not None
                    assert detail.execution.state == "compensation_pending"
                    assert (await handle.describe()).close_time is None
                    if observer is not None and execution_metrics is not None:
                        pending = await read_snapshot(
                            observer,
                            lambda snapshot: (
                                snapshot.available == frozenset(COMPONENTS)
                                and point_value(snapshot, "compensation.pending") == 1
                            ),
                        )
                        observation_evidence.append(
                            await export_snapshot(
                                pending,
                                execution_metrics,
                                runtime.observability.meter_provider,
                                "gridcrew_m2_alert_active",
                                1,
                                alert_code="compensation_pending",
                            )
                        )
                    recovery_path = f"/api/v1/tasks/{task.id}/recovery-commands"
                    recovery_body: dict[str, object] = {
                        "command_id": str(uuid4()),
                        "action": "resume_compensation",
                        "expected_projection_version": detail.execution.chain_sequence,
                        "reason": "Storage verified available; retry only fixed compensation",
                    }
                    await _http_command(
                        settings,
                        subject,
                        application_engine,
                        recovery_path,
                        {**recovery_body, "action": "mark_completed"},
                        status=422,
                        http=http,
                    )
                    await _http_command(
                        settings,
                        subject,
                        application_engine,
                        recovery_path,
                        recovery_body,
                        status=403,
                        http=http,
                    )
                    async with migration_engine.begin() as connection:
                        await seed_baseline_role(
                            connection,
                            tenant_id=ids["tenant"],
                            system_id=ids["system"],
                            principal_id=ids["owner"],
                            role_key="tenant_admin",
                            scope_type="workspace",
                            workspace_id=ids["workspace"],
                        )
                    recovery = await _http_command(
                        settings,
                        subject,
                        application_engine,
                        recovery_path,
                        recovery_body,
                        http=http,
                    )
                    assert recovery["phase"] == "persisted"
                    compensation.released = cancel_mode != "command_recovery_retry_failed"
                    lifecycle_store.fail_recovery_completion = (
                        cancel_mode == "command_recovery_receipt_lost"
                    )
                    recovered = await update_dispatcher.run_once("s5-recovery-update")
                    if cancel_mode == "command_recovery_retry_failed":
                        assert recovered.outcome_unknown == 1  # fixed six attempts exceed RPC wait
                        if observer is not None and execution_metrics is not None:
                            unknown = await read_snapshot(
                                observer,
                                lambda snapshot: (
                                    snapshot.available == frozenset(COMPONENTS)
                                    and point_value(
                                        snapshot,
                                        "dispatch.count",
                                        transport_kind="update",
                                        status="outcome_unknown",
                                    )
                                    == 1
                                ),
                            )
                            observation_evidence.append(
                                await export_snapshot(
                                    unknown,
                                    execution_metrics,
                                    runtime.observability.meter_provider,
                                    "gridcrew_m2_alert_active",
                                    1,
                                    alert_code="dispatch_unknown",
                                )
                            )
                            unknown_age = point_value(
                                unknown,
                                "dispatch.oldest.age",
                                transport_kind="update",
                                status="outcome_unknown",
                            )
                            assert unknown_age is not None and unknown_age > 0
                            observation_evidence.append(
                                await export_snapshot(
                                    unknown,
                                    execution_metrics,
                                    runtime.observability.meter_provider,
                                    "gridcrew_m2_dispatch_oldest_age_seconds",
                                    unknown_age,
                                    transport_kind="update",
                                    status="outcome_unknown",
                                )
                            )
                        await _wait_phase(handle, "compensation_pending")
                        assert compensation.failed_calls == 12
                        # Observe the durable negative receipt, not just the query phase.
                        for _ in range(100):
                            first_recovery = await command_store.get_receipt(
                                ids["tenant"], task.id, UUID(str(recovery_body["command_id"]))
                            )
                            if first_recovery is not None and first_recovery.phase == "completed":
                                break
                            await asyncio.sleep(0.1)
                        assert first_recovery is not None
                        assert first_recovery.result_code == "compensation_retry_failed"
                        assert (await handle.describe()).close_time is None
                        await update_dispatcher.run_once("s5-negative-recovery-receipt")
                        fresh = await tasks.get_task(subject, task.id)
                        assert fresh.execution is not None
                        recovery_body = {
                            **recovery_body,
                            "command_id": str(uuid4()),
                            "expected_projection_version": fresh.execution.chain_sequence,
                        }
                        await _http_command(
                            settings,
                            subject,
                            application_engine,
                            recovery_path,
                            recovery_body,
                            http=http,
                        )
                        compensation.released = True
                        recovered = await update_dispatcher.run_once("s5-second-recovery-update")
                        assert recovered.acknowledged == 1
                    elif cancel_mode == "command_recovery_receipt_lost":
                        # Native Update has a known handler failure. Its already applied
                        # business effect still needs exact History/receipt repair.
                        assert recovered.retried == 1
                        assert recovered.acknowledged == recovered.rejected == 0
                        assert lifecycle_store.recovery_finish_calls == 5
                        with pytest.raises(WorkflowFailureError) as closed_after_lost_receipt:
                            await asyncio.wait_for(handle.result(), timeout=30)
                        assert isinstance(closed_after_lost_receipt.value.cause, CancelledError)
                        assert (await handle.describe()).close_time is not None
                        lifecycle_store.fail_recovery_completion = False
                        await asyncio.sleep(
                            1.1
                        )  # bounded transport retry eligibility, not a business timer
                        repaired = await update_dispatcher.run_once("s5-closed-recovery-repair")
                        assert repaired.acknowledged == 1
                        assert lifecycle_store.recovery_finish_calls == 6
                    else:
                        assert recovered.acknowledged == 1
                    recovery_receipt = await command_store.get_receipt(
                        ids["tenant"], task.id, UUID(str(recovery_body["command_id"]))
                    )
                    assert recovery_receipt is not None
                    assert recovery_receipt.result_code == "compensation_resumed"
            with pytest.raises(WorkflowFailureError) as failed:
                await asyncio.wait_for(handle.result(), timeout=60)
            assert isinstance(failed.value.cause, CancelledError)
            history = await handle.fetch_history()
            compensation_schedules = [
                event.activity_task_scheduled_event_attributes
                for event in history.events
                if event.event_type == EventType.Value("EVENT_TYPE_ACTIVITY_TASK_SCHEDULED")
                and event.activity_task_scheduled_event_attributes.activity_type.name
                == TASK_COMPENSATE_ACTIVITY_NAME
            ]
            assert compensation_schedules
            assert all(
                (
                    item.start_to_close_timeout.seconds,
                    item.schedule_to_close_timeout.seconds,
                    item.retry_policy.maximum_attempts,
                    item.heartbeat_timeout.seconds,
                )
                == (60, 600, 6, 10)
                for item in compensation_schedules
            )
            if cancel_mode not in {"native", "command_revoked"}:
                native_requests = [
                    event
                    for event in history.events
                    if event.event_type
                    == EventType.Value("EVENT_TYPE_WORKFLOW_EXECUTION_CANCEL_REQUESTED")
                ]
                assert len(native_requests) == 1
                assert native_requests[
                    0
                ].workflow_execution_cancel_requested_event_attributes.identity == (
                    f"gridcrew-command:{command_id}"
                )
                repeated = await _http_command(
                    settings, subject, application_engine, path, body, http=http
                )
                assert repeated["phase"] == "completed"
                await _http_command(
                    settings,
                    subject,
                    application_engine,
                    path,
                    {**body, "actor_id": str(ids["system"])},
                    status=422,
                    http=http,
                )
                await _http_command(
                    settings,
                    subject,
                    application_engine,
                    path,
                    {**body, "expected_projection_version": 999999},
                    status=409,
                    http=http,
                )
                await _http_command(
                    settings,
                    subject,
                    application_engine,
                    path,
                    {**body, "reason": "changed reason"},
                    status=409,
                    http=http,
                )
            assert history.events[-1].event_type == EventType.Value(
                "EVENT_TYPE_WORKFLOW_EXECUTION_CANCELED"
            )
            assert compensation.calls == 2
            assert await dispatcher.reconcile_closed(limit=500) >= 1
            await Replayer(
                workflows=[DigitalEmployeeTaskWorkflow], data_converter=DATA_CONVERTER
            ).replay_workflow(history)
            if observer is not None and execution_metrics is not None:
                closed = await read_snapshot(
                    observer,
                    lambda snapshot: (
                        snapshot.available == frozenset(COMPONENTS)
                        and point_value(snapshot, "compensation.pending") == 0
                        and point_value(snapshot, "workflow.runs", status="canceled") == 1
                    ),
                )
                observation_evidence.append(
                    await export_snapshot(
                        closed,
                        execution_metrics,
                        runtime.observability.meter_provider,
                        "gridcrew_m2_alert_active",
                        0,
                        alert_code="compensation_pending",
                    )
                )
                observation_evidence.append(
                    await export_snapshot(
                        closed,
                        execution_metrics,
                        runtime.observability.meter_provider,
                        "gridcrew_m2_alert_active",
                        0,
                        alert_code="activity_retrying",
                    )
                )
                if cancel_mode == "command_recovery_retry_failed":
                    assert (
                        point_value(
                            closed,
                            "dispatch.count",
                            transport_kind="update",
                            status="outcome_unknown",
                        )
                        == 0
                    )
                    observation_evidence.append(
                        await export_snapshot(
                            closed,
                            execution_metrics,
                            runtime.observability.meter_provider,
                            "gridcrew_m2_alert_active",
                            0,
                            alert_code="dispatch_unknown",
                        )
                    )
            if cancel_mode == "command":
                await capture_fixture_history(
                    case="cancel_compensation",
                    client=client,
                    histories=[history],
                    tenant_id=ids["tenant"],
                    task_id=task.id,
                    observed_phase=(await handle.query("state"))["phase"],
                    producer="tests/integration/test_m2_task_compensation.py",
                )
        duplicate = await compensation.compensate_inspection(
            request, namespace=namespace, workflow_id=workflow_id, run_id=description.run_id
        )
        assert duplicate.outcome == "abandoned"
        with pytest.raises(ResourceConflict, match="closed Run"):
            await activity_store.load_inspection(
                request, namespace=namespace, workflow_id=workflow_id, run_id=description.run_id
            )
        with pytest.raises(ResourceConflict, match="closed Run"):
            await activity_store.commit_inspection(
                request,
                namespace=namespace,
                workflow_id=workflow_id,
                run_id=description.run_id,
                source=late_source,
                output_object_key=original.object_key,
                output_checksum=delivered.output_checksum,
                output_size_bytes=len(original_bytes),
                content_summary=delivered.content_summary,
            )
        async with application_engine.connect() as connection:
            actual = (
                await connection.execute(
                    text(
                        "SELECT a.status, a.version, v.checksum, e.verification_details, "
                        "(SELECT count(*) FROM compensation_receipts "
                        "WHERE tenant_id = :tenant AND task_id = :task), "
                        "(SELECT count(*) FROM audit_events WHERE tenant_id = :tenant "
                        "AND object_id = :task AND action = 'task:compensate_result'), "
                        "(SELECT count(*) FROM outbox_events WHERE tenant_id = :tenant "
                        "AND aggregate_id = :task "
                        "AND event_type = 'gridcrew.task.result_abandoned.v1'), "
                        "(SELECT state FROM activity_operations WHERE tenant_id = :tenant "
                        "AND task_id = :task) FROM artifacts a JOIN artifact_versions v "
                        "ON v.tenant_id = a.tenant_id AND v.artifact_id = a.id AND v.version = 1 "
                        "JOIN evidence e ON e.id = :evidence AND e.tenant_id = a.tenant_id "
                        "WHERE a.tenant_id = :tenant AND a.id = :artifact"
                    ),
                    {
                        "tenant": ids["tenant"],
                        "task": task.id,
                        "artifact": delivered.output_artifact_id,
                        "evidence": delivered.evidence_id,
                    },
                )
            ).one()
        assert tuple(actual) == (
            "disabled",
            original.artifact_version + 1,
            original.checksum,
            original.verification_details,
            1,
            1,
            1,
            "compensated",
        )
        assert (
            await asyncio.to_thread(object_store.get_bytes, original.object_key) == original_bytes
        )
        detail = await tasks.get_task(subject, task.id)
        assert detail.execution is not None and detail.execution.state == "cancelled"
        assert len(detail.deliverables) == 1  # Historical delivery is retained, not erased.
        assert detail.deliverables[0].delivery_status == "abandoned"
        assert (
            detail.deliverables[0].compensation_operation_id == duplicate.compensation_operation_id
        )
        if cancel_mode == "native":
            sequence = detail.execution.chain_sequence
            close_source = f"temporal:close:{description.run_id}:{history.events[-1].event_id}"
            sessions = async_sessionmaker(application_engine, expire_on_commit=False)

            async def append_event(state: str, progress: int, source: str, event_id: str) -> None:
                async with sessions() as session, session.begin():
                    await _append_execution_event(
                        session,
                        tenant_id=ids["tenant"],
                        task_id=task.id,
                        namespace=namespace,
                        workflow_id=workflow_id,
                        run_id=description.run_id,
                        state=state,
                        progress=progress,
                        source=source,
                        source_event_id=event_id,
                        observed_at=description.start_time,
                        actor_id=ids["owner"],
                        correlation_id=request.correlation_id,
                        trace_id=request.trace_id,
                        detail_code=None,
                    )

            await append_event("cancelled", 95, "temporal_history", close_source)
            with pytest.raises(ResourceConflict, match="different contents"):
                await append_event("completed", 100, "temporal_history", close_source)
            for _ in range(2):
                await append_event(
                    "result_committed",
                    90,
                    "workflow_activity",
                    f"s5-late-record:{description.run_id}",
                )
            async with sessions() as session:
                assert (
                    await session.scalar(
                        select(func.count())
                        .select_from(AuditEvent)
                        .where(
                            AuditEvent.tenant_id == ids["tenant"],
                            AuditEvent.object_id == task.id,
                            AuditEvent.action == "execution:late_event",
                        )
                    )
                    == 1
                )
            after = await tasks.get_task(subject, task.id)
            assert after.execution is not None and after.execution.state == "cancelled"
            assert after.execution.chain_sequence == sequence
            await verify_owned_task_outbox(application_engine, ids["tenant"], task.id)
        if metrics_enabled:
            print(
                "S6_COMPENSATION_OBSERVATION_EVIDENCE "
                + json.dumps(
                    {
                        "case": cancel_mode,
                        "database": database,
                        "namespace": namespace,
                        "task_id": str(task.id),
                        "workflow_id": workflow_id,
                        "run_id": description.run_id,
                        "output_artifact_id": str(delivered.output_artifact_id),
                        "evidence_id": str(delivered.evidence_id),
                        "output_checksum": delivered.output_checksum,
                        "failed_calls": getattr(compensation, "failed_calls", 0),
                        "compensation_calls": compensation.calls,
                        "compensation_calls_includes_duplicate_check": True,
                        "compensation_receipts": 1,
                        "audit_events": 1,
                        "abandoned_outbox_events": 1,
                        "native_close_status": "cancelled",
                        "strict_replay": "passed",
                        "execution_observation": observation_evidence,
                    },
                    sort_keys=True,
                )
            )
    finally:
        await application_engine.dispose()
        await migration_engine.dispose()
