"""API/persisted transport -> three real Worker processes -> actual OTLP facts."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import Any, cast
from uuid import UUID, uuid4

import httpx
import httpx2
import pytest
from alembic import command
from alembic.config import Config
from google.protobuf.duration_pb2 import Duration
from gridcrew_api import create_app
from gridcrew_api.runtime import ApiRuntime, InfrastructureRuntime
from gridcrew_application import TemporalCommandDispatchService, TemporalDispatchService
from gridcrew_config import Environment, Settings
from gridcrew_contracts import (
    ScheduledWorkflowResult,
    ScheduleSpecInput,
    ScheduleTaskTemplate,
    TaskWorkflowResult,
)
from gridcrew_dispatcher.main import TemporalCommandClient, TemporalTaskClient
from gridcrew_dispatcher.observation import COMPONENTS, ExecutionMetrics, ExecutionObserver
from gridcrew_dispatcher.schedule_client import TemporalScheduleClient
from gridcrew_dispatcher.schedule_dispatch import ScheduleCreateDispatchService
from gridcrew_object_store import S3ObjectStore, build_object_key
from gridcrew_observability.runtime import _configure_logging
from gridcrew_persistence import (
    SqlScheduleControlStore,
    SqlTaskCommandStore,
    SqlTemporalDispatchStore,
)
from gridcrew_persistence.observation import SqlExecutionObservationReader
from gridcrew_temporal_workflows import (
    DATA_CONVERTER,
    DigitalEmployeeTaskWorkflow,
    HumanApprovalWorkflow,
    ScheduledEmployeeWorkflow,
)
from gridcrew_temporal_workflows.tracing import GridCrewTracingInterceptor
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.api.workflowservice.v1 import RegisterNamespaceRequest
from temporalio.client import Client, WorkflowFailureError
from temporalio.worker import Replayer

from tests.integration.m2_execution_observation import export_snapshot, point_value, read_snapshot
from tests.integration.m2_s8_scope_support import grant_role
from tests.integration.test_m1_role_matrix import seed_baseline_role
from tests.integration.test_m2_approval_delivery import (
    _browser_approval_round,
    _browser_session_token,
    _wait_for_input_request,
    _wait_for_round,
)
from tests.integration.test_m2_s6_migrations import CONTAINER, PROJECT, _docker, _sql
from tests.integration.test_m2_task_delivery import (
    INPUT_BYTES,
    ROOT,
    _database_urls,
    _real_oidc_subject,
    _seed_task_source,
)
from tests.integration.test_m2_worker_health import ROLES, _ready, _start


async def _trace(trace_id: str, required: str | frozenset[str]) -> dict[str, Any]:
    required_names = frozenset({required}) if isinstance(required, str) else required
    async with httpx.AsyncClient(timeout=3, trust_env=False) as client:
        for _ in range(100):
            response = await client.get(
                os.environ["GRIDCREW_TEST_JAEGER_URL"] + "/api/traces/" + trace_id
            )
            if response.status_code == 200:
                values = response.json().get("data", [])
                if values and required_names <= {
                    span["operationName"] for span in values[0]["spans"]
                }:
                    return cast(dict[str, Any], values[0])
            await asyncio.sleep(0.1)
    raise AssertionError(
        "Actual Jaeger trace is missing completed spans: " + str(sorted(required_names))
    )


def _tags(span: dict[str, Any]) -> dict[str, Any]:
    return {tag["key"]: tag["value"] for tag in span.get("tags", [])}


async def _headerless_workflow_trace(workflow_id: str, run_id: str) -> dict[str, Any]:
    """Find actual SDK markers by execution references, never invent a root ID."""
    async with httpx.AsyncClient(timeout=3, trust_env=False) as client:
        for _ in range(100):
            now = datetime.now(UTC)
            response = await client.get(
                os.environ["GRIDCREW_TEST_JAEGER_URL"] + "/api/v3/traces",
                params={
                    "query.service_name": "gridcrew-worker-agent",
                    "query.operation_name": "RunWorkflow:ScheduledEmployeeWorkflow",
                    "query.attributes": json.dumps(
                        {"temporalWorkflowID": workflow_id, "temporalRunID": run_id}
                    ),
                    "query.start_time_min": (now - timedelta(minutes=10)).isoformat(),
                    "query.start_time_max": now.isoformat(),
                    "query.search_depth": "20",
                    "query.raw_traces": "true",
                },
            )
            response.raise_for_status()
            assert len(response.content) <= 1024 * 1024
            # v3 is a stream of OTLP JSON results. Resolve the actual stored
            # trace ID first, then read the same legacy UI trace representation
            # used by the other gates; v1 search is not available in this build.
            for line in response.text.splitlines():
                for resource in json.loads(line).get("result", {}).get("resourceSpans", []):
                    for scope in resource.get("scopeSpans", []):
                        for span in scope.get("spans", []):
                            if span["name"] == "RunWorkflow:ScheduledEmployeeWorkflow":
                                return await _trace(
                                    span["traceId"], "RunWorkflow:ScheduledEmployeeWorkflow"
                                )
            await asyncio.sleep(0.1)
    raise AssertionError("Actual headerless Schedule Workflow marker is missing")


@pytest.mark.integration
@pytest.mark.parametrize(
    "real_browser,checkpoint_rounds,scheduled,service_revoked",
    [
        (False, 0, False, False),
        (True, 0, False, False),
        (False, 8, False, False),
        (False, 0, True, False),
        (False, 0, True, True),
    ],
    ids=[
        "api-session",
        "real-browser",
        "continue-as-new",
        "native-schedule",
        "native-schedule-revoked",
    ],
)
async def test_real_api_transport_wait_command_and_worker_trace_facts(
    monkeypatch: pytest.MonkeyPatch,
    real_browser: bool,
    checkpoint_rounds: int,
    scheduled: bool,
    service_revoked: bool,
    capsys: pytest.CaptureFixture[str],
) -> None:
    for name in (
        "GRIDCREW_TEST_OTLP_ENDPOINT",
        "GRIDCREW_TEST_JAEGER_URL",
        "GRIDCREW_TEST_OTEL_METRICS_URL",
        "GRIDCREW_TEST_TEMPORAL_ADDRESS",
        "GRIDCREW_TEST_KEYCLOAK_URL",
    ):
        if not os.environ.get(name):
            pytest.fail(f"Trace gate requires actual {name}; not skipped")
    migration_url, application_url = _database_urls()
    source = make_url(migration_url)
    inspected = json.loads(await _docker("inspect", CONTAINER))[0]
    binding = inspected["NetworkSettings"]["Ports"]["5432/tcp"]
    if (
        inspected["Name"] != "/" + CONTAINER
        or inspected["Config"]["Labels"].get("com.docker.compose.project") != PROJECT
        or inspected["Config"]["Labels"].get("com.docker.compose.service") != "postgres"
        or not inspected["State"]["Running"]
        or inspected["State"]["Paused"]
        or inspected["State"].get("Health", {}).get("Status") != "healthy"
        or source.host != "127.0.0.1"
        or len(binding) != 1
        or binding[0]["HostIp"] != "127.0.0.1"
        or int(binding[0]["HostPort"]) != source.port
    ):
        raise RuntimeError("Trace gate refuses an unverified database service")
    # Own empty UUID database: global canonical dispatch/reconciliation scans
    # cannot start, close or mark unknown any preserved regression Task.
    database = "gridcrew_test_s6_trace_" + uuid4().hex
    await _sql(f'CREATE DATABASE "{database}" OWNER gridcrew_migrator')
    await _sql(
        f'REVOKE CONNECT ON DATABASE "{database}" FROM PUBLIC; '
        f'GRANT CONNECT ON DATABASE "{database}" TO gridcrew, gridcrew_migrator'
    )
    # Exactly the pre-migration bootstrap policy in 001-create-databases.sh.
    # Later migration REVOKEs remain effective; never GRANT ALL afterwards.
    await _docker(
        "exec",
        CONTAINER,
        "psql",
        "-U",
        "postgres",
        "-d",
        database,
        "-v",
        "ON_ERROR_STOP=1",
        "-c",
        "REVOKE CREATE ON SCHEMA public FROM PUBLIC; "
        "GRANT USAGE ON SCHEMA public TO gridcrew; "
        "ALTER DEFAULT PRIVILEGES FOR ROLE gridcrew_migrator IN SCHEMA public "
        "GRANT SELECT, INSERT, UPDATE ON TABLES TO gridcrew",
    )
    migration_url = source.set(database=database).render_as_string(hide_password=False)
    application_url = (
        make_url(application_url).set(database=database).render_as_string(hide_password=False)
    )
    monkeypatch.setenv("GRIDCREW_DATABASE_URL", migration_url)
    monkeypatch.setenv("GRIDCREW_TEST_APP_DATABASE_URL", application_url)
    await asyncio.to_thread(command.upgrade, Config(ROOT / "migrations/alembic.ini"), "head")
    migration_engine = create_async_engine(migration_url)
    issuer = os.environ["GRIDCREW_TEST_KEYCLOAK_URL"].rstrip("/") + "/realms/gridcrew-local"
    namespace = "s6-trace-" + uuid4().hex
    admin = await Client.connect(os.environ["GRIDCREW_TEST_TEMPORAL_ADDRESS"])
    await admin.workflow_service.register_namespace(
        RegisterNamespaceRequest(
            namespace=namespace, workflow_execution_retention_period=Duration(seconds=86400)
        )
    )
    settings = Settings(
        env=Environment.TEST,
        service_name="gridcrew-api",
        database_url=SecretStr(application_url),
        temporal_address=os.environ["GRIDCREW_TEST_TEMPORAL_ADDRESS"],
        temporal_namespace=namespace,
        s3_endpoint=os.environ["GRIDCREW_TEST_S3_ENDPOINT"],
        s3_access_key=SecretStr(os.environ["GRIDCREW_TEST_S3_ACCESS_KEY"]),
        s3_secret_key=SecretStr(os.environ["GRIDCREW_TEST_S3_SECRET_KEY"]),
        s3_bucket="gridcrew-m2-s3-test",
        otel_exporter_otlp_endpoint=os.environ["GRIDCREW_TEST_OTLP_ENDPOINT"],
        otel_prometheus_metrics_url=os.environ["GRIDCREW_TEST_OTEL_METRICS_URL"],
        oidc_issuer=issuer,
        oidc_authorization_endpoint=issuer + "/protocol/openid-connect/auth",
        oidc_token_endpoint=issuer + "/protocol/openid-connect/token",
        oidc_jwks_uri=issuer + "/protocol/openid-connect/certs",
        oidc_client_secret=SecretStr(os.environ["GRIDCREW_OIDC_CLIENT_SECRET"]),
        api_public_base_url="http://127.0.0.1:8000",
    )
    runtime = InfrastructureRuntime(settings)
    app = create_app(settings, runtime_override=cast(ApiRuntime, runtime))
    try:
        ids, checksum = await _seed_task_source(migration_engine)
        ids["approver"], ids["approver_membership"] = uuid4(), uuid4()
        async with migration_engine.begin() as connection:
            await connection.execute(
                text(
                    "INSERT INTO principals (id, actor_type, status, display_name, version) "
                    "VALUES (:approver, 'human', 'active', 'M2 S3 approver', 1)"
                ),
                ids,
            )
            await connection.execute(
                text(
                    "INSERT INTO tenant_memberships (id, tenant_id, principal_id, status, "
                    "version, created_by, updated_by) VALUES "
                    "(:approver_membership, :tenant, :approver, 'active', 1, :system, :system)"
                ),
                ids,
            )
            await seed_baseline_role(
                connection,
                tenant_id=ids["tenant"],
                system_id=ids["system"],
                principal_id=ids["owner"],
                role_key="tenant_admin",
                scope_type="workspace",
                workspace_id=ids["workspace"],
            )
            await connection.execute(
                text(
                    "INSERT INTO role_assignments "
                    "(id, tenant_id, principal_id, role_id, scope_type, workspace_id, "
                    "status, version, created_by, updated_by) "
                    "SELECT :id, :tenant, :approver, r.id, 'workspace', :workspace, "
                    "'active', 1, :system, :system FROM access_roles r "
                    "WHERE r.tenant_id=:tenant AND r.business_key='tenant_admin'"
                ),
                {**ids, "id": uuid4()},
            )
        owner = await _real_oidc_subject(migration_engine, runtime.engine, settings, ids)
        approver = await _real_oidc_subject(
            migration_engine,
            runtime.engine,
            settings,
            ids,
            principal_key="approver",
            username="local-admin",
            credential_env_name="GRIDCREW_KEYCLOAK_LOCAL_ADMIN_PASSWORD",
        )
        assert owner.principal_id != approver.principal_id
        storage = S3ObjectStore(settings)
        await asyncio.to_thread(storage.ensure_bucket)
        await asyncio.to_thread(
            storage.put_bytes,
            f"test/tenants/{ids['tenant']}/artifacts/{ids['artifact']}/1.txt",
            INPUT_BYTES,
            media_type="text/plain",
            checksum=checksum,
        )
        client = await Client.connect(
            settings.temporal_address,
            namespace=namespace,
            data_converter=DATA_CONVERTER,
            interceptors=[GridCrewTracingInterceptor(runtime.observability.tracer)],
        )
        observer = ExecutionObserver(SqlExecutionObservationReader(runtime.engine), client)
        execution_metrics = ExecutionMetrics(runtime.observability.meter, freshness_seconds=90)
        observation_evidence: list[dict[str, Any]] = []
        empty_snapshot = await observer.observe()
        assert empty_snapshot.available == frozenset(COMPONENTS)
        observation_evidence.append(
            await export_snapshot(
                empty_snapshot,
                execution_metrics,
                runtime.observability.meter_provider,
                "gridcrew_m2_observation_available",
                1,
                component="transport",
            )
        )
        start_client = TemporalTaskClient(client, tracer=runtime.observability.tracer)
        starter = TemporalDispatchService(
            runtime.authorization,
            SqlTemporalDispatchStore.from_engine(runtime.engine),
            start_client,
            environment="test",
        )
        updater = TemporalCommandDispatchService(
            SqlTaskCommandStore.from_engine(runtime.engine),
            TemporalCommandClient(client, tracer=runtime.observability.tracer),
        )
        processes = []
        schedule_handle = None
        scheduled_handle = None
        scheduled_binding = None
        schedule_run_id = None
        schedule_marker_trace_id = None
        checkpoint_commands: list[tuple[UUID, str]] = []
        service_id = None
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(app.router.lifespan_context(app))
            for role in ROLES:
                owned = await _start(role, namespace)
                processes.append(owned)
                stack.push_async_callback(owned.stop)
            await asyncio.gather(*(_ready(owned) for owned in processes))
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url="http://127.0.0.1:8000"
            ) as browser:
                browser.cookies.set(
                    settings.session_cookie_name,
                    await _browser_session_token(runtime.engine, owner),
                )
                me = await browser.get("/api/v1/me")
                assert me.status_code == 200
                headers = {
                    "Origin": "http://127.0.0.1:5173",
                    "X-CSRF-Token": me.json()["csrf_token"],
                    "Idempotency-Key": "s6-trace-" + uuid4().hex,
                }
                body = {
                    "business_key": "s6-trace-" + uuid4().hex,
                    "workspace_id": str(ids["workspace"]),
                    "employee_release_id": str(ids["release"]),
                    "goal": "protected-body-marker",
                    "risk_level": "high",
                    "artifact_id": str(ids["artifact"]),
                    "artifact_version": 1,
                    "expected_checksum": checksum,
                    "require_approval": True,
                    "approver_principal_id": str(ids["approver"]),
                    "reason": "protected-body-marker",
                }
                if scheduled:
                    service_id = uuid4()
                    async with migration_engine.begin() as connection:
                        values = {**ids, "service": service_id}
                        await connection.execute(
                            text(
                                "INSERT INTO principals "
                                "(id, actor_type, status, display_name, version) "
                                "VALUES (:service, 'service', 'active', 'S6 Schedule service', 1)"
                            ),
                            values,
                        )
                        await connection.execute(
                            text(
                                "INSERT INTO tenant_memberships "
                                "(id, tenant_id, principal_id, status, version, "
                                "created_by, updated_by) VALUES "
                                "(:id, :tenant, :service, 'active', 1, :system, :system)"
                            ),
                            {**values, "id": uuid4()},
                        )
                        await connection.execute(
                            text(
                                "INSERT INTO service_identities "
                                "(id, tenant_id, principal_id, business_key, credential_ref, "
                                "purpose, status, version, created_by, updated_by) VALUES "
                                "(:id, :tenant, :service, :key, 'keycloak:s6-trace', "
                                "'S6 actual Schedule trace', 'active', 1, :system, :system)"
                            ),
                            {**values, "id": uuid4(), "key": "s6-service-" + service_id.hex},
                        )
                        await connection.execute(
                            text(
                                "INSERT INTO role_assignments "
                                "(id, tenant_id, principal_id, role_id, scope_type, workspace_id, "
                                "status, version, created_by, updated_by) "
                                "SELECT :id, :tenant, :service, r.id, 'workspace', :workspace, "
                                "'active', 1, :system, :system FROM access_roles r "
                                "WHERE r.tenant_id=:tenant AND r.business_key='member'"
                            ),
                            {**values, "id": uuid4()},
                        )
                    scheduled_binding = await runtime.schedules.create_schedule(
                        owner,
                        business_key="s6-trace-schedule-" + uuid4().hex,
                        workspace_id=ids["workspace"],
                        employee_release_id=ids["release"],
                        service_principal_id=service_id,
                        spec=ScheduleSpecInput.model_validate(
                            {
                                "timing": {"kind": "daily", "hour": 9, "minute": 30},
                                "time_zone": "Asia/Shanghai",
                                "overlap_policy": "skip",
                                "catchup_window_seconds": 300,
                                "max_backfill_occurrences": 5,
                            }
                        ),
                        task_template=ScheduleTaskTemplate.model_validate(
                            {
                                key: value
                                for key, value in body.items()
                                if key
                                in {
                                    "goal",
                                    "risk_level",
                                    "artifact_id",
                                    "artifact_version",
                                    "expected_checksum",
                                    "require_approval",
                                    "approver_principal_id",
                                }
                            }
                        ),
                        reason="Observe an actual headerless Schedule occurrence",
                        idempotency_key="s6-trace-schedule-create-" + uuid4().hex,
                    )
                    schedule_dispatcher = ScheduleCreateDispatchService(
                        runtime.authorization,
                        SqlScheduleControlStore.from_engine(runtime.engine),
                        TemporalScheduleClient(client),
                        batch_size=10,
                        lease_duration=timedelta(seconds=30),
                    )
                    assert (
                        await schedule_dispatcher.run_once("s6-trace-schedule")
                    ).acknowledged == 1
                    schedule_handle = client.get_schedule_handle(
                        scheduled_binding.temporal_schedule_id
                    )
                    assert (await schedule_handle.describe()).schedule.state.paused
                    # Exact owned paused Schedule, native trigger as in the S4
                    # gate. A real past nominal time measures native start
                    # lateness, not client-network latency or a fabricated age.
                    await TemporalScheduleClient(client).trigger(
                        temporal_schedule_id=scheduled_binding.temporal_schedule_id,
                        tenant_id=str(scheduled_binding.tenant_id),
                        schedule_id=str(scheduled_binding.id),
                        revision=scheduled_binding.current_revision,
                        create_payload_hash=scheduled_binding.create_payload_hash,
                        source_status=scheduled_binding.status,
                        spec=scheduled_binding.spec,
                        nominal_at=(datetime.now(UTC) - timedelta(seconds=40)).replace(
                            microsecond=0
                        ),
                        request_id="s6-observe-nominal-" + uuid4().hex,
                    )
                    occurrence = None
                    for _ in range(100):
                        async with runtime.engine.connect() as connection:
                            occurrence = (
                                await connection.execute(
                                    text(
                                        "SELECT task_id, workflow_id, run_id "
                                        "FROM schedule_occurrences "
                                        "WHERE tenant_id=:tenant AND schedule_id=:schedule"
                                    ),
                                    {"tenant": ids["tenant"], "schedule": scheduled_binding.id},
                                )
                            ).one_or_none()
                        if occurrence is not None:
                            break
                        await asyncio.sleep(0.1)
                    assert occurrence is not None
                    task_id = occurrence.task_id
                    schedule_run_id = occurrence.run_id
                    scheduled_handle = client.get_workflow_handle(
                        occurrence.workflow_id,
                        run_id=schedule_run_id,
                        result_type=ScheduledWorkflowResult,
                    )
                    scheduled_history = await scheduled_handle.fetch_history()
                    started = scheduled_history.events[
                        0
                    ].workflow_execution_started_event_attributes
                    assert "_tracer-data" not in started.header.fields
                    async with runtime.engine.connect() as connection:
                        start_trace_id = (
                            await connection.execute(
                                text(
                                    "SELECT payload->>'trace_id' FROM temporal_dispatch_records "
                                    "WHERE tenant_id=:tenant AND kind='start' AND target_id=:task"
                                ),
                                {"tenant": ids["tenant"], "task": task_id},
                            )
                        ).scalar_one()
                    assert len(start_trace_id) == 32 and start_trace_id != schedule_run_id
                else:
                    created = await browser.post("/api/v1/tasks", json=body, headers=headers)
                    assert created.status_code == 202, created.text
                    task_id = UUID(created.json()["id"])
                    start_trace_id = created.headers["x-trace-id"]
                    repeated = await browser.post("/api/v1/tasks", json=body, headers=headers)
                    assert repeated.status_code == 202 and repeated.json()["id"] == str(task_id)
                    assert repeated.headers["x-trace-id"] != start_trace_id
                if not real_browser and not checkpoint_rounds and not scheduled:
                    # Hold the actual accepted command pending, measure its DB
                    # age. No backdating row or fabricated elapsed time.
                    pending = await read_snapshot(
                        observer,
                        lambda snapshot: (
                            point_value(
                                snapshot, "dispatch.count", transport_kind="start", status="pending"
                            )
                            == 1
                        ),
                    )
                    assert pending.available == frozenset(COMPONENTS)
                    pending_age = point_value(
                        pending, "dispatch.oldest.age", transport_kind="start", status="pending"
                    )
                    assert pending_age is not None
                    async with asyncio.timeout(75):
                        while pending_age <= 60:
                            execution_metrics.update(pending)
                            await asyncio.sleep(1)
                            pending = await observer.observe()
                            pending_age = point_value(
                                pending,
                                "dispatch.oldest.age",
                                transport_kind="start",
                                status="pending",
                            )
                            assert pending_age is not None
                    observation_evidence.append(
                        await export_snapshot(
                            pending,
                            execution_metrics,
                            runtime.observability.meter_provider,
                            "gridcrew_m2_alert_active",
                            1,
                            alert_code="dispatch_pending_age",
                        )
                    )
                    observation_evidence[-1]["measured_pending_age_seconds"] = pending_age
                assert (await starter.run_once("s6-trace-start")).acknowledged == 1
                initial = await runtime.tasks.get_execution(owner, task_id)
                for round_number in range(1, checkpoint_rounds + 1):
                    approval_id, _ = await _wait_for_round(runtime.engine, task_id, round_number)
                    browser.cookies.set(
                        settings.session_cookie_name,
                        await _browser_session_token(runtime.engine, approver),
                    )
                    approver_me = await browser.get("/api/v1/me")
                    checkpoint_command = uuid4()
                    changed = await browser.post(
                        f"/api/v1/approvals/{approval_id}/rounds/{round_number}/decisions",
                        json={
                            "command_id": str(checkpoint_command),
                            "decision": "changes_requested",
                            "reason": "protected-body-marker",
                        },
                        headers={
                            "Origin": "http://127.0.0.1:5173",
                            "X-CSRF-Token": approver_me.json()["csrf_token"],
                        },
                    )
                    assert changed.status_code == 202, changed.text
                    checkpoint_commands.append((checkpoint_command, changed.headers["x-trace-id"]))
                    assert (await updater.run_once("s6-trace-changes")).acknowledged == 1
                    input_round = await _wait_for_input_request(
                        runtime.task_commands, owner, task_id
                    )
                    if round_number == 1:
                        observed_input = await read_snapshot(
                            observer,
                            lambda snapshot: (
                                snapshot.available == frozenset(COMPONENTS)
                                and point_value(snapshot, "workflow.phase", phase="waiting_input")
                                == 1
                            ),
                        )
                        observation_evidence.append(
                            await export_snapshot(
                                observed_input,
                                execution_metrics,
                                runtime.observability.meter_provider,
                                "gridcrew_m2_workflow_phase",
                                1,
                                phase="waiting_input",
                            )
                        )
                    browser.cookies.set(
                        settings.session_cookie_name,
                        await _browser_session_token(runtime.engine, owner),
                    )
                    owner_me = await browser.get("/api/v1/me")
                    checkpoint_command = uuid4()
                    revised = await browser.post(
                        f"/api/v1/tasks/{task_id}/input-requests/{input_round}/revisions",
                        json={
                            "command_id": str(checkpoint_command),
                            "values": {"review_context": "protected-body-marker"},
                            "reason": "protected-body-marker",
                        },
                        headers={
                            "Origin": "http://127.0.0.1:5173",
                            "X-CSRF-Token": owner_me.json()["csrf_token"],
                        },
                    )
                    assert revised.status_code == 202, revised.text
                    checkpoint_commands.append((checkpoint_command, revised.headers["x-trace-id"]))
                    assert (await updater.run_once("s6-trace-input")).acknowledged == 1
                approval_round = checkpoint_rounds + 1
                approval_id, _ = await _wait_for_round(runtime.engine, task_id, approval_round)
                waiting = await runtime.tasks.get_task(owner, task_id)
                assert waiting.execution is not None
                assert waiting.deliverables == ()
                handle = client.get_workflow_handle(
                    waiting.execution.workflow_id, result_type=TaskWorkflowResult
                )
                assert (await handle.describe()).close_time is None
                # Waiting is the actual Workflow Query plus durable child round,
                # not a fabricated SQL state. Its last parent Activity fact can
                # legitimately still be `validated` while the child waits.
                assert (await handle.query(DigitalEmployeeTaskWorkflow.state))[
                    "phase"
                ] == "waiting_approval"
                observed_wait = await read_snapshot(
                    observer,
                    lambda snapshot: (
                        snapshot.available == frozenset(COMPONENTS)
                        and point_value(snapshot, "workflow.phase", phase="waiting_approval") == 1
                    ),
                )
                observation_evidence.append(
                    await export_snapshot(
                        observed_wait,
                        execution_metrics,
                        runtime.observability.meter_provider,
                        "gridcrew_m2_workflow_phase",
                        1,
                        phase="waiting_approval",
                    )
                )
                if scheduled:
                    assert schedule_handle is not None
                    await schedule_handle.trigger()
                    overlap = await read_snapshot(
                        observer,
                        lambda snapshot: (
                            point_value(snapshot, "schedule.overlap.skipped") == 1
                            and (point_value(snapshot, "schedule.recent.delay") or 0) > 30
                        ),
                    )
                    assert point_value(overlap, "schedule.actions") == 1
                    observation_evidence.append(
                        await export_snapshot(
                            overlap,
                            execution_metrics,
                            runtime.observability.meter_provider,
                            "gridcrew_m2_alert_active",
                            1,
                            alert_code="schedule_overlap_skip",
                        )
                    )
                    observation_evidence[-1]["measured_native_nominal_delay_seconds"] = point_value(
                        overlap, "schedule.recent.delay"
                    )
                    observation_evidence.append(
                        await export_snapshot(
                            overlap,
                            execution_metrics,
                            runtime.observability.meter_provider,
                            "gridcrew_m2_alert_active",
                            1,
                            alert_code="schedule_delay",
                        )
                    )
                if not scheduled and not checkpoint_rounds and not real_browser:
                    # Only this UUID namespace's sole Agent poller stops. The
                    # original waiting Task/Run stays live and resumes unchanged.
                    await processes[0].stop()
                    unavailable_started = monotonic()
                    unknown = await observer.observe()
                    assert unknown.available == frozenset({"transport", "schedule"})
                    assert not any(
                        point.name.startswith(("workflow.", "projection."))
                        for point in unknown.points
                    )
                    observation_evidence.append(
                        await export_snapshot(
                            unknown,
                            execution_metrics,
                            runtime.observability.meter_provider,
                            "gridcrew_m2_observation_available",
                            0,
                            component="native",
                        )
                    )
                    observation_evidence[-1]["measured_failed_read_seconds"] = (
                        monotonic() - unavailable_started
                    )
                    replacement = await _start("agent", namespace)
                    processes.append(replacement)
                    stack.push_async_callback(replacement.stop)
                    await _ready(replacement)
                    resumed = await read_snapshot(
                        observer,
                        lambda snapshot: (
                            snapshot.available == frozenset(COMPONENTS)
                            and point_value(snapshot, "workflow.phase", phase="waiting_approval")
                            == 1
                        ),
                    )
                    assert (await handle.describe()).run_id == waiting.execution.run_id
                    observation_evidence.append(
                        await export_snapshot(
                            resumed,
                            execution_metrics,
                            runtime.observability.meter_provider,
                            "gridcrew_m2_observation_available",
                            1,
                            component="native",
                        )
                    )
                assert runtime.observability.trace_provider.force_flush(timeout_millis=5000)
                # Exported delivery/API spans already ended while the real Task waits.
                before = await _trace(start_trace_id, "gridcrew.temporal.dispatch.start")
                assert all(span["duration"] < 30_000_000 for span in before["spans"])
                if service_revoked:
                    assert scheduled and service_id is not None
                    # Owned security fixture: disable identity, never alter a
                    # Task/Run/projection/approval fact to manufacture refusal.
                    async with migration_engine.begin() as connection:
                        await connection.execute(
                            text(
                                "UPDATE service_identities SET status='disabled', "
                                "version=version+1 "
                                "WHERE tenant_id=:tenant AND principal_id=:service"
                            ),
                            {"tenant": ids["tenant"], "service": service_id},
                        )
                if real_browser:
                    # Existing real two-user UI: login, approval, reload and
                    # re-login; it uses this exact DB/namespace/OTLP endpoint.
                    await _browser_approval_round(settings, task_id, updater)
                    async with runtime.engine.connect() as connection:
                        row = (
                            await connection.execute(
                                text(
                                    "SELECT command_id, trace_id FROM task_commands "
                                    "WHERE tenant_id=:tenant AND task_id=:task "
                                    "AND command_type='approval_decide'"
                                ),
                                {"tenant": ids["tenant"], "task": task_id},
                            )
                        ).one()
                    command_id, command_trace_id = row.command_id, row.trace_id
                else:
                    browser.cookies.set(
                        settings.session_cookie_name,
                        await _browser_session_token(runtime.engine, approver),
                    )
                    approver_me = await browser.get("/api/v1/me")
                    command_id = uuid4()
                    accepted = await browser.post(
                        f"/api/v1/approvals/{approval_id}/rounds/{approval_round}/decisions",
                        json={
                            "command_id": str(command_id),
                            "decision": "approved",
                            "reason": "protected-body-marker",
                        },
                        headers={
                            "Origin": "http://127.0.0.1:5173",
                            "X-CSRF-Token": approver_me.json()["csrf_token"],
                        },
                    )
                    assert accepted.status_code == 202, accepted.text
                    command_trace_id = accepted.headers["x-trace-id"]
                    assert (await updater.run_once("s6-trace-approval")).acknowledged == 1
                assert command_trace_id != start_trace_id
                if service_revoked:
                    with pytest.raises(WorkflowFailureError):
                        await asyncio.wait_for(handle.result(), 30)
                    assert (await handle.describe()).close_time is not None
                    assert await starter.reconcile_closed() == 1
                    observed_failure = await read_snapshot(
                        observer,
                        lambda snapshot: (
                            snapshot.available == frozenset(COMPONENTS)
                            and point_value(snapshot, "workflow.runs", status="failed") == 1
                        ),
                    )
                    observation_evidence.append(
                        await export_snapshot(
                            observed_failure,
                            execution_metrics,
                            runtime.observability.meter_provider,
                            "gridcrew_m2_alert_active",
                            1,
                            alert_code="workflow_failure",
                        )
                    )
                    failed = await runtime.tasks.get_task(owner, task_id)
                    assert failed.execution is not None and failed.execution.state == "failed"
                    assert not failed.deliverables
                    async with runtime.engine.connect() as connection:
                        assert await connection.scalar(text("SELECT count(*) FROM evidence")) == 0
                        assert (
                            await connection.scalar(text("SELECT count(*) FROM artifact_versions"))
                            == 1
                        )
                        denied = await connection.scalar(
                            text(
                                "SELECT count(*) FROM security_audit_events "
                                "WHERE trace_id=:trace "
                                "AND source_fingerprint='internal:approved-delivery' "
                                "AND category='authorization:membership_not_enabled' "
                                "AND tenant_id IS NULL AND principal_id IS NULL AND result='denied'"
                            ),
                            {"trace": start_trace_id},
                        )
                        assert denied is not None and denied >= 1
                    output_key = build_object_key(
                        f"artifacts/task-{task_id.hex}/verification-result-v1.json",
                        environment="test",
                        tenant_id=str(ids["tenant"]),
                    )
                    with pytest.raises(Exception) as absent:
                        await asyncio.to_thread(storage.head, output_key)
                    # Only a real S3 not-found response qualifies, not an
                    # arbitrary network/credential failure caught as absence.
                    absent_response = getattr(absent.value, "response", None)
                    assert isinstance(absent_response, dict)
                    assert absent_response["ResponseMetadata"]["HTTPStatusCode"] == 404
                    assert absent_response["Error"]["Code"] in {
                        "404",
                        "NoSuchKey",
                        "NotFound",
                    }
                    assert scheduled_handle is not None and schedule_handle is not None
                    scheduled_result = await asyncio.wait_for(scheduled_handle.result(), 30)
                    assert scheduled_result.task_id == task_id
                    assert scheduled_result.task_status == "failed"
                    assert (await scheduled_handle.describe()).close_time is not None
                    assert (await schedule_handle.describe()).schedule.state.paused
                    replayer = Replayer(
                        workflows=[
                            DigitalEmployeeTaskWorkflow,
                            HumanApprovalWorkflow,
                            ScheduledEmployeeWorkflow,
                        ],
                        data_converter=DATA_CONVERTER,
                    )
                    await replayer.replay_workflow(await handle.fetch_history())
                    await replayer.replay_workflow(await scheduled_handle.fetch_history())
                    await asyncio.gather(*(owned.stop() for owned in processes))
                    assert all(owned.process.returncode == 0 for owned in processes)
                    refused_trace = await _trace(
                        start_trace_id, "gridcrew.activity.artifact.commit"
                    )
                    refused = next(
                        span
                        for span in refused_trace["spans"]
                        if span["operationName"] == "gridcrew.activity.artifact.commit"
                    )
                    assert _tags(refused)["gridcrew.activity.outcome"] == "failed"
                    assert not refused.get("logs")
                    output = capsys.readouterr()
                    actual_output = (
                        output.out
                        + output.err
                        + json.dumps(refused_trace)
                        + b"".join(owned.output for owned in processes).decode(errors="replace")
                    )
                    assert settings.oidc_client_secret is not None
                    assert all(
                        value not in actual_output
                        for value in (
                            "protected-body-marker",
                            "session_code=",
                            "code_challenge=",
                            "nonce=",
                            settings.s3_secret_key.get_secret_value(),
                            settings.oidc_client_secret.get_secret_value(),
                        )
                    )
                    print(
                        "S6_TRACE_DENIAL_EVIDENCE "
                        + json.dumps(
                            {
                                "database": database,
                                "namespace": namespace,
                                "task_id": str(task_id),
                                "workflow_id": failed.execution.workflow_id,
                                "run_id": failed.execution.run_id,
                                "schedule_workflow_id": scheduled_handle.id,
                                "schedule_run_id": schedule_run_id,
                                "start_trace_id": start_trace_id,
                                "command_trace_id": command_trace_id,
                                "state": "failed",
                                "service_disabled_before_delivery": True,
                                "output_object_absent": True,
                                "evidence_count": 0,
                                "execution_observation": observation_evidence,
                                "worker_exit_codes": [
                                    owned.process.returncode for owned in processes
                                ],
                            }
                        )
                    )
                    return
                result = await asyncio.wait_for(handle.result(), 30)
                unmirrored = await read_snapshot(
                    observer,
                    lambda snapshot: (
                        point_value(snapshot, "workflow.runs", status="completed") == 1
                        and point_value(snapshot, "projection.lag.runs") == 1
                    ),
                )
                close_age = point_value(unmirrored, "projection.lag.close.age")
                assert close_age is not None and close_age >= 0
                observation_evidence.append(
                    await export_snapshot(
                        unmirrored,
                        execution_metrics,
                        runtime.observability.meter_provider,
                        "gridcrew_m2_alert_active",
                        1,
                        alert_code="projection_lag",
                    )
                )
                observation_evidence[-1]["measured_unmirrored_close_age_seconds"] = close_age
                assert await starter.reconcile_closed() == 1
                mirrored = await read_snapshot(
                    observer, lambda snapshot: point_value(snapshot, "projection.lag.runs") == 0
                )
                observation_evidence.append(
                    await export_snapshot(
                        mirrored,
                        execution_metrics,
                        runtime.observability.meter_provider,
                        "gridcrew_m2_alert_active",
                        0,
                        alert_code="projection_lag",
                    )
                )
                completed = await runtime.tasks.get_task(owner, task_id)
                assert completed.execution is not None and completed.execution.state == "completed"
                assert len(completed.deliverables) == 1
                execution_chain = await runtime.tasks.get_execution(owner, task_id)
                assert execution_chain.first_run_id == initial.first_run_id
                assert execution_chain.current_generation == 1 + checkpoint_rounds // 8
                assert len(execution_chain.runs) == execution_chain.current_generation
                assert execution_chain.current_run_id == completed.execution.run_id
                for previous, current in zip(
                    execution_chain.runs, execution_chain.runs[1:], strict=False
                ):
                    assert previous.close_status == "continued_as_new"
                    assert current.parent_run_id == previous.run_id
                deliverable = completed.deliverables[0]
                assert deliverable.artifact_id == result.output_artifact_id
                assert deliverable.evidence_id == result.evidence_id
                async with runtime.engine.connect() as connection:
                    assert await connection.scalar(text("SELECT count(*) FROM tasks")) == 1
                    persisted = (
                        await connection.execute(
                            text(
                                "SELECT payload FROM temporal_dispatch_records "
                                "WHERE tenant_id=:tenant AND kind='start'"
                            ),
                            {"tenant": ids["tenant"]},
                        )
                    ).scalar_one()
                    assert persisted["trace_id"] == start_trace_id
                    assert persisted["trace_parent"].split("-")[1] == start_trace_id
                    operation = (
                        await connection.execute(
                            text(
                                "SELECT operation_id, completed_run_id, state "
                                "FROM activity_operations "
                                "WHERE tenant_id=:tenant AND task_id=:task"
                            ),
                            {"tenant": ids["tenant"], "task": task_id},
                        )
                    ).one()
                    assert (
                        operation.state == "applied"
                        and operation.completed_run_id == completed.execution.run_id
                    )
                    key = (
                        await connection.execute(
                            text(
                                "SELECT object_key FROM artifact_versions "
                                "WHERE tenant_id=:tenant AND artifact_id=:artifact AND version=1"
                            ),
                            {"tenant": ids["tenant"], "artifact": deliverable.artifact_id},
                        )
                    ).scalar_one()
                    audits = (
                        await connection.execute(
                            text(
                                "SELECT id, trace_id FROM audit_events "
                                "WHERE tenant_id=:tenant AND trace_id IN (:start, :command)"
                            ),
                            {
                                "tenant": ids["tenant"],
                                "start": start_trace_id,
                                "command": command_trace_id,
                            },
                        )
                    ).all()
                    events = (
                        await connection.execute(
                            text(
                                "SELECT event_id, trace_id FROM outbox_events "
                                "WHERE tenant_id=:tenant AND trace_id IN (:start, :command)"
                            ),
                            {
                                "tenant": ids["tenant"],
                                "start": start_trace_id,
                                "command": command_trace_id,
                            },
                        )
                    ).all()
                actual_bytes = await asyncio.to_thread(storage.get_bytes, key)
                assert (
                    hashlib.sha256(actual_bytes).hexdigest()
                    == deliverable.checksum
                    == result.output_checksum
                )
                assert {row.trace_id for row in audits} == {start_trace_id, command_trace_id}
                assert {row.trace_id for row in events} == {start_trace_id, command_trace_id}
                replayer = Replayer(
                    workflows=[
                        DigitalEmployeeTaskWorkflow,
                        HumanApprovalWorkflow,
                        ScheduledEmployeeWorkflow,
                    ],
                    data_converter=DATA_CONVERTER,
                )
                for run in execution_chain.runs:
                    history = await client.get_workflow_handle(
                        completed.execution.workflow_id, run_id=run.run_id
                    ).fetch_history()
                    carrier = json.loads(
                        history.events[0]
                        .workflow_execution_started_event_attributes.header.fields["_tracer-data"]
                        .data
                    )
                    assert carrier["traceparent"].split("-")[1] == start_trace_id
                    assert "baggage" not in carrier and "tracestate" not in carrier
                    await replayer.replay_workflow(history)
                if scheduled_handle is not None:
                    scheduled_result = await asyncio.wait_for(scheduled_handle.result(), 30)
                    assert scheduled_result.task_id == task_id
                    assert scheduled_result.task_status == "completed"
                    assert (await scheduled_handle.describe()).close_time is not None
                    await replayer.replay_workflow(await scheduled_handle.fetch_history())
                    assert schedule_handle is not None
                    description = await schedule_handle.describe()
                    assert description.schedule.state.paused
                    assert len(description.info.recent_actions) == 1
            await asyncio.gather(*(owned.stop() for owned in processes))
            assert all(owned.process.returncode == 0 for owned in processes)
            assert runtime.observability.trace_provider.force_flush(timeout_millis=5000)
            trace = await _trace(
                start_trace_id,
                frozenset(
                    {
                        "gridcrew.activity.artifact.commit",
                        "gridcrew.activity.task.record",
                        "gridcrew.activity.task.prepare",
                        "gridcrew.activity.artifact.stage",
                        "RunWorkflow:DigitalEmployeeTaskWorkflow",
                    }
                ),
            )
            command_trace = await _trace(command_trace_id, "gridcrew.temporal.dispatch.update")
            spans = trace["spans"]
            span_names = {span["operationName"] for span in spans}
            assert {
                "RunWorkflow:DigitalEmployeeTaskWorkflow",
                "gridcrew.activity.task.prepare",
                "gridcrew.activity.artifact.stage",
                "gridcrew.activity.task.record",
            } <= span_names
            delivered = next(
                span
                for span in spans
                if span["operationName"] == "gridcrew.temporal.dispatch.start"
            )
            assert any(
                reference["spanID"] == persisted["trace_parent"].split("-")[2]
                for reference in delivered["references"]
            )
            scheduled_trace = None
            if not scheduled:
                assert "POST /api/v1/tasks" in span_names
            else:
                assert scheduled_binding is not None and scheduled_handle is not None
                scheduled_span = next(
                    span
                    for span in spans
                    if span["operationName"] == "gridcrew.activity.schedule.start"
                )
                schedule_tags = _tags(scheduled_span)
                assert schedule_tags["gridcrew.schedule_id"] == str(scheduled_binding.id)
                assert schedule_tags["gridcrew.task_id"] == str(task_id)
                assert schedule_tags["temporalRunID"] == schedule_run_id
                assert scheduled_span["spanID"] == persisted["trace_parent"].split("-")[2]
                scheduled_trace = await _headerless_workflow_trace(
                    scheduled_handle.id, str(schedule_run_id)
                )
                marker = next(
                    span
                    for span in scheduled_trace["spans"]
                    if span["operationName"] == "RunWorkflow:ScheduledEmployeeWorkflow"
                )
                assert marker["duration"] == 0 and not marker.get("references")
                schedule_marker_trace_id = marker["traceID"]
                assert schedule_marker_trace_id != start_trace_id
                # Independent finite roots are correlated by the true native
                # Schedule execution, not forced into an invented parent.
                assert _tags(marker)["temporalWorkflowID"] == scheduled_handle.id
            assert {
                _tags(span)["temporalRunID"]
                for span in spans
                if span["operationName"] == "RunWorkflow:DigitalEmployeeTaskWorkflow"
            } == {run.run_id for run in execution_chain.runs}
            if checkpoint_rounds:
                assert "gridcrew.activity.task.register_run" in span_names
            committed = next(
                span
                for span in spans
                if span["operationName"] == "gridcrew.activity.artifact.commit"
            )
            tags = _tags(committed)
            assert tags["gridcrew.operation_id"] == str(operation.operation_id)
            assert tags["gridcrew.output_artifact_id"] == str(deliverable.artifact_id)
            assert tags["gridcrew.evidence_id"] == str(deliverable.evidence_id)
            assert tags["temporalRunID"] == completed.execution.run_id
            assert any(
                reference["traceID"] == command_trace_id
                for span in spans
                for reference in span.get("references", [])
            )
            checkpoint_traces = []
            for checkpoint_command, checkpoint_trace_id in checkpoint_commands:
                observed = await _trace(checkpoint_trace_id, "gridcrew.temporal.dispatch.update")
                assert any(
                    _tags(span).get("gridcrew.command_id") == str(checkpoint_command)
                    for span in observed["spans"]
                )
                assert any(
                    reference["traceID"] == checkpoint_trace_id
                    for span in spans
                    for reference in span.get("references", [])
                )
                checkpoint_traces.append(observed)
            serialized = json.dumps([trace, command_trace, scheduled_trace, *checkpoint_traces])
            assert "protected-body-marker" not in serialized
            assert settings.oidc_client_secret is not None
            for secret in (
                settings.s3_secret_key.get_secret_value(),
                settings.oidc_client_secret.get_secret_value(),
            ):
                assert secret not in serialized
            async with httpx.AsyncClient(trust_env=False) as metrics:
                response = await metrics.get(os.environ["GRIDCREW_TEST_OTEL_METRICS_URL"])
                response.raise_for_status()
                assert 'operation="artifact.commit"' in response.text
                for line in response.text.splitlines():
                    if line.startswith("gridcrew_activity_"):
                        assert all(
                            value not in line
                            for value in (
                                str(task_id),
                                completed.execution.run_id,
                                str(operation.operation_id),
                                str(ids["tenant"]),
                            )
                        )
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url="http://127.0.0.1:8000"
            ) as authenticated:
                authenticated.cookies.set(
                    settings.session_cookie_name,
                    await _browser_session_token(runtime.engine, approver),
                )
                # A workspace assignment cannot authorize system-wide metrics.
                # Grant only the separate tenant-level diagnostic capability;
                # do not promote the approver's task or approval permissions.
                denied_metrics = await authenticated.get("/api/v1/system/observability/metrics")
                assert denied_metrics.status_code == 403
                async with migration_engine.begin() as connection:
                    diagnostic_assignment = await grant_role(
                        connection,
                        ids,
                        ids["approver"],
                        scope_type="tenant",
                        conditions={},
                        actions=("system:diagnose",),
                    )
                metrics_view = await authenticated.get("/api/v1/system/observability/metrics")
                assert metrics_view.status_code == 200
                assert "gridcrew_activity_" in metrics_view.text
                async with migration_engine.begin() as connection:
                    await connection.execute(
                        text(
                            "UPDATE role_assignments SET status = 'disabled', "
                            "version = version + 1 WHERE tenant_id = :tenant AND id = :assignment"
                        ),
                        {"tenant": ids["tenant"], "assignment": diagnostic_assignment},
                    )
                revoked_metrics = await authenticated.get("/api/v1/system/observability/metrics")
                assert revoked_metrics.status_code == 403
            output = capsys.readouterr()
            worker_output = b"".join(owned.output for owned in processes).decode(errors="replace")
            assert all(
                marker not in output.out + output.err + worker_output + serialized
                for marker in (
                    "protected-body-marker",
                    "session_code=",
                    "code_challenge=",
                    "nonce=",
                    settings.s3_secret_key.get_secret_value(),
                    settings.oidc_client_secret.get_secret_value(),
                )
            )
            print(
                "S6_TRACE_EVIDENCE "
                + json.dumps(
                    {
                        "database": database,
                        "approval_channel": "real_browser_ui" if real_browser else "api_session",
                        "start_channel": "native_schedule" if scheduled else "api_session",
                        "command_id": str(command_id),
                        "namespace": namespace,
                        "task_id": str(task_id),
                        "workflow_id": completed.execution.workflow_id,
                        "run_id": completed.execution.run_id,
                        "run_ids": [run.run_id for run in execution_chain.runs],
                        "generation": execution_chain.current_generation,
                        "checkpoint_command_trace_ids": [value for _, value in checkpoint_commands],
                        "schedule_id": str(scheduled_binding.id) if scheduled_binding else None,
                        "schedule_workflow_id": scheduled_handle.id if scheduled_handle else None,
                        "schedule_run_id": schedule_run_id,
                        "schedule_marker_trace_id": schedule_marker_trace_id,
                        "start_trace_id": start_trace_id,
                        "command_trace_id": command_trace_id,
                        "operation_id": str(operation.operation_id),
                        "artifact_id": str(deliverable.artifact_id),
                        "evidence_id": str(deliverable.evidence_id),
                        "output_checksum": deliverable.checksum,
                        "audit_count": len(audits),
                        "outbox_count": len(events),
                        "start_trace_spans": len(spans),
                        "command_trace_spans": len(command_trace["spans"]),
                        "worker_exit_codes": [owned.process.returncode for owned in processes],
                        "execution_observation": observation_evidence,
                    }
                )
            )
    finally:
        await migration_engine.dispose()
        await runtime.close()
        # This fixture owns its temporary capture, not the next test's logging
        # sink. Restore a live stream after inspecting the exact captured bytes.
        with capsys.disabled():
            _configure_logging(settings.log_level)
    # Deliberately retain the owned real Task/Run/Audit/Outbox DB as native evidence;
    # no downgrade, drop, Workflow cancel or replacement completion is performed.
