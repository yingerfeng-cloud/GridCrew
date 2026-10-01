"""Real S3 approval command, child Workflow, bytes, and receipt agree."""

from __future__ import annotations

import asyncio
import hashlib
import os
import secrets
import tempfile
from collections.abc import Callable, Iterator
from contextlib import AsyncExitStack, contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import httpx2
import pytest
import uvicorn
from alembic import command
from alembic.config import Config
from botocore.exceptions import ClientError  # type: ignore[import-untyped]
from gridcrew_api import create_app
from gridcrew_api.runtime import ApiRuntime, InfrastructureRuntime
from gridcrew_application import (
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationService,
    AuthorizationSubject,
    IdempotencyConflict,
    ResourceConflict,
    ResourceNotFound,
    TaskCommandService,
    TaskService,
    TemporalCommandDispatchService,
    TemporalDispatchService,
    UpdateDeliveryResult,
    UpdateDispatch,
    task_workflow_id,
)
from gridcrew_config import Environment, Settings
from gridcrew_contracts import ApprovalWorkflowOutcome, TaskWorkflowResult
from gridcrew_dispatcher.main import TemporalCommandClient, TemporalTaskClient
from gridcrew_domain import ActorType
from gridcrew_object_store import S3ObjectStore, build_object_key
from gridcrew_persistence import (
    AuthenticationStore,
    SqlApprovalActivityStore,
    SqlAuthorizationReader,
    SqlInputActivityStore,
    SqlSecurityAuditWriter,
    SqlTaskActivityStore,
    SqlTaskCommandStore,
    SqlTaskCompensationStore,
    SqlTaskLifecycleStore,
    SqlTaskStore,
    SqlTemporalDispatchStore,
)
from gridcrew_temporal_workflows import (
    DATA_CONVERTER,
    TASK_ARTIFACT_TASK_QUEUE,
    TASK_CONTROL_TASK_QUEUE,
    TASK_WORKFLOW_TASK_QUEUE,
    DigitalEmployeeTaskWorkflow,
    HumanApprovalWorkflow,
)
from gridcrew_worker_artifact.activities import ArtifactActivities
from gridcrew_worker_tool.approval_activities import ApprovalControlActivities
from gridcrew_worker_tool.input_activities import InputControlActivities
from gridcrew_worker_tool.task_activities import TaskControlActivities
from gridcrew_worker_tool.task_lifecycle import TaskLifecycleActivities
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from temporalio.api.enums.v1 import EventType
from temporalio.client import Client, WorkflowFailureError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

from scripts.m2_verification_results import playwright_result
from tests.integration.test_m1_role_matrix import seed_baseline_role
from tests.integration.test_m2_task_delivery import (
    INPUT_BYTES,
    _database_urls,
    _real_oidc_subject,
    _seed_task_source,
)

ROOT = Path(__file__).resolve().parents[2]


def _subject(ids: dict[str, UUID], principal: str) -> AuthorizationSubject:
    return AuthorizationSubject(
        principal_id=ids[principal],
        actor_type=ActorType.HUMAN,
        authentication_method=AuthenticationMethod.BROWSER_SESSION,
        tenant_id=ids["tenant"],
        source_fingerprint=f"m2-s3-{principal}",
        correlation_id=f"m2-s3-{principal}",
        trace_id="d" * 32,
    )


async def _wait_for_round(engine: AsyncEngine, task_id: UUID, round: int) -> tuple[UUID, str]:
    async def read() -> tuple[UUID, str]:
        for _ in range(200):
            async with engine.connect() as connection:
                row = (
                    await connection.execute(
                        text(
                            "SELECT ar.approval_id, ar.subject_digest FROM approval_rounds ar "
                            "JOIN approvals a ON a.tenant_id = ar.tenant_id "
                            "AND a.id = ar.approval_id WHERE a.task_id = :task "
                            "AND ar.round = :round"
                        ),
                        {"task": task_id, "round": round},
                    )
                ).one_or_none()
            if row is not None:
                return row.approval_id, row.subject_digest
            await asyncio.sleep(0.05)
        raise AssertionError("approval round was not durably opened")

    return await asyncio.wait_for(read(), timeout=20)


async def _wait_for_input_request(
    commands: TaskCommandService, owner: AuthorizationSubject, task_id: UUID
) -> int:
    async def read() -> int:
        for _ in range(200):
            requests = await commands.list_input_requests(owner, task_id)
            if requests and requests[-1].request.close_reason is None:
                return requests[-1].request.round
            await asyncio.sleep(0.05)
        raise AssertionError("input request was not durably opened")

    return await asyncio.wait_for(read(), timeout=20)


async def _start_workers(
    stack: AsyncExitStack,
    client: Client,
    control: TaskControlActivities,
    approval_control: ApprovalControlActivities,
    input_control: InputControlActivities,
    artifact: ArtifactActivities,
    *,
    include_artifact: bool = True,
    lifecycle: TaskLifecycleActivities | None = None,
) -> None:
    await stack.enter_async_context(
        Worker(
            client,
            task_queue=TASK_WORKFLOW_TASK_QUEUE,
            workflows=[DigitalEmployeeTaskWorkflow, HumanApprovalWorkflow],
        )
    )
    control_activities: list[Callable[..., Any]] = [
        control.prepare_task,
        control.record_result,
        control.compensate_result,
        control.mark_compensation_pending,
        approval_control.begin_approval,
        approval_control.decide_approval,
        approval_control.timeout_approval,
        input_control.open_input,
        input_control.accept_input,
        input_control.timeout_input,
    ]
    if lifecycle is not None:
        control_activities.extend(
            [lifecycle.request_cancel, lifecycle.accept_recovery, lifecycle.complete_recovery]
        )
    await stack.enter_async_context(
        Worker(client, task_queue=TASK_CONTROL_TASK_QUEUE, activities=control_activities)
    )
    if include_artifact:
        await stack.enter_async_context(
            Worker(
                client,
                task_queue=TASK_ARTIFACT_TASK_QUEUE,
                activities=[
                    artifact.inspect_task_artifact,
                    artifact.stage_task_artifact,
                    artifact.commit_approved_task,
                ],
            )
        )


class _LostAckCommandClient:
    def __init__(self, client: Client) -> None:
        self._delegate = TemporalCommandClient(client)
        self.sent_ids: list[UUID] = []

    async def execute_update(self, dispatch: UpdateDispatch) -> UpdateDeliveryResult:
        await self._delegate.execute_update(dispatch)
        self.sent_ids.append(dispatch.command_id)
        raise TimeoutError("the reply was lost after Temporal accepted the Update")


async def _browser_session_token(engine: AsyncEngine, subject: AuthorizationSubject) -> str:
    issuer_and_subject = subject.source_fingerprint.removeprefix("oidc:")
    issuer, external_subject = issuer_and_subject.rsplit(":", 1)
    store = AuthenticationStore.from_engine(engine)
    identity = await store.resolve_human_identity(
        issuer=issuer, subject=external_subject, now=datetime.now(UTC)
    )
    assert identity is not None
    assert identity.principal_id == subject.principal_id
    token = secrets.token_urlsafe(48)
    csrf = secrets.token_urlsafe(32)
    now = datetime.now(UTC)
    await store.create_browser_session(
        session_hash=hashlib.sha256(token.encode()).digest(),
        identity=identity,
        csrf_hash=hashlib.sha256(csrf.encode()).digest(),
        idle_expires_at=now + timedelta(minutes=30),
        absolute_expires_at=now + timedelta(hours=1),
        now=now,
    )
    return token


async def _http_approval_round(
    settings: Settings,
    engine: AsyncEngine,
    owner: AuthorizationSubject,
    approver: AuthorizationSubject,
    approval_id: UUID,
    task_id: UUID,
    update_dispatcher: TemporalCommandDispatchService,
) -> UUID:
    owner_token = await _browser_session_token(engine, owner)
    approver_token = await _browser_session_token(engine, approver)
    runtime = InfrastructureRuntime(settings)
    app = create_app(settings, runtime_override=cast(ApiRuntime, runtime))
    try:
        async with app.router.lifespan_context(app):
            transport = httpx2.ASGITransport(app=app)
            async with httpx2.AsyncClient(
                transport=transport, base_url="http://127.0.0.1:8000"
            ) as client:
                client.cookies.set(settings.session_cookie_name, owner_token)
                owner_me = await client.get("/api/v1/me")
                assert owner_me.status_code == 200
                assert owner_me.json()["principal_id"] == str(owner.principal_id)
                owner_inbox = await client.get("/api/v1/approvals")
                assert owner_inbox.status_code == 200
                assert owner_inbox.json()["items"] == []

                client.cookies.set(settings.session_cookie_name, approver_token)
                approver_me = await client.get("/api/v1/me")
                assert approver_me.status_code == 200
                assert approver_me.json()["principal_id"] == str(approver.principal_id)
                inbox = await client.get("/api/v1/approvals")
                assert inbox.status_code == 200
                assert inbox.json()["items"][0]["rounds"][0]["status_view"] == "pending"
                command_id = uuid4()
                path = f"/api/v1/approvals/{approval_id}/rounds/1/decisions"
                body = {
                    "command_id": str(command_id),
                    "decision": "approved",
                    "reason": "Second human verified the result",
                }
                missing_csrf = await client.post(
                    path, json=body, headers={"Origin": "http://127.0.0.1:5173"}
                )
                assert missing_csrf.status_code == 403
                accepted = await client.post(
                    path,
                    json=body,
                    headers={
                        "Origin": "http://127.0.0.1:5173",
                        "X-CSRF-Token": approver_me.json()["csrf_token"],
                    },
                )
                assert accepted.status_code == 202, accepted.text
                assert accepted.json()["phase"] == "persisted"
                assert (await update_dispatcher.run_once("s3-http-approval")).acknowledged == 1
                receipt = await client.get(f"/api/v1/tasks/{task_id}/commands/{command_id}/receipt")
                assert receipt.status_code == 200
                assert receipt.json()["phase"] == "completed"
                assert receipt.json()["result_code"] == "approved"

            # A new HTTP client with the same server-side session sees durable facts.
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app),
                base_url="http://127.0.0.1:8000",
            ) as refreshed:
                refreshed.cookies.set(settings.session_cookie_name, approver_token)
                assert (await refreshed.get("/api/v1/me")).status_code == 200
                after_reload = await refreshed.get("/api/v1/approvals")
                assert after_reload.status_code == 200
                assert after_reload.json()["items"][0]["rounds"][0]["decision"] == "approved"
            return command_id
    finally:
        await runtime.close()


@contextmanager
def _retained_browser_directory() -> Iterator[str]:
    directory = Path(tempfile.mkdtemp(prefix="gridcrew-m2-s3-playwright-"))
    directory.chmod(0o700)
    print(f"Actual browser report/media retained: {directory}", flush=True)
    yield str(directory)


async def _browser_approval_round(
    settings: Settings,
    task_id: UUID,
    update_dispatcher: TemporalCommandDispatchService,
    *,
    business_key: str = "",
    start_dispatcher: TemporalDispatchService | None = None,
    cancel: bool = False,
    supplement: bool = False,
) -> None:
    keycloak_url = os.environ.get("GRIDCREW_TEST_KEYCLOAK_URL")
    client_secret = os.environ.get("GRIDCREW_OIDC_CLIENT_SECRET")
    temporal_address = os.environ.get("GRIDCREW_TEST_TEMPORAL_ADDRESS")
    if not keycloak_url or not client_secret or not temporal_address:
        pytest.fail("S3 browser gate requires the isolated real OIDC and Temporal services")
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
            "temporal_address": temporal_address,
            "temporal_namespace": os.environ.get("GRIDCREW_TEMPORAL_NAMESPACE", "default"),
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
            await update_dispatcher.run_once("s3-browser-dispatch")
            if cancel:
                assert start_dispatcher is not None
                await start_dispatcher.reconcile_closed()
            await asyncio.sleep(0.1)

    pump_task = asyncio.create_task(pump())
    try:
        for _ in range(200):
            if server.started:
                break
            if server_task.done():
                raise AssertionError("S3 browser API server exited during startup")
            await asyncio.sleep(0.05)
        assert server.started
        with _retained_browser_directory() as output_dir:
            report_path = Path(output_dir) / "report.json"
            environment = dict(os.environ)
            environment.update(
                {
                    "GRIDCREW_E2E_M2_S3": "true",
                    "GRIDCREW_E2E_M2_S3_TASK_ID": str(task_id),
                    "GRIDCREW_E2E_M2_S3_BUSINESS_KEY": business_key,
                    "GRIDCREW_E2E_M2_S7_CANCEL": "true" if cancel else "false",
                    "GRIDCREW_E2E_M2_S7_INPUT": "true" if supplement else "false",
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
                "m2-s7-task-cancel.spec.ts" if cancel else "m2-s3-approval.spec.ts",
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
                stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=150)
            except TimeoutError:
                process.terminate()
                await process.wait()
                raise
            for name, content in (("stdout.log", stdout), ("stderr.log", stderr)):
                descriptor = os.open(
                    Path(output_dir) / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
                )
                with os.fdopen(descriptor, "wb") as stream:
                    stream.write(content)
            assert process.returncode == 0, "S3 browser failed; no success receipt"
            spec = "m2-s7-task-cancel.spec.ts" if cancel else "m2-s3-approval.spec.ts"
            assert playwright_result(report_path, [spec])["passed"] == 1
    finally:
        pump_stop.set()
        await pump_task
        server.should_exit = True
        await server_task
        await runtime.close()


@pytest.mark.integration
@pytest.mark.parametrize(
    "decision_kind,restart_workers,competing_decision",
    [
        ("approved", False, False),
        ("conditionally_approved", False, False),
        ("changes_requested", False, False),
        ("rejected", False, False),
        ("approved", True, False),
        ("timeout_escalated", False, False),
        ("cancelled", False, False),
        ("cancel_vs_decision", False, False),
        ("approved", False, True),
        ("approval_revoked", False, False),
        ("requester_revoked_before_commit", False, False),
        ("approved_oidc", False, False),
        ("approved_lost_ack", False, False),
        ("input_timeout", False, False),
        ("input_timeout_race", False, False),
        ("approved_browser", False, False),
        ("cancelled_browser", False, False),
    ],
)
async def test_approved_result_has_real_child_history_receipt_and_verified_bytes(
    monkeypatch: pytest.MonkeyPatch,
    decision_kind: str,
    restart_workers: bool,
    competing_decision: bool,
) -> None:
    migration_url, application_url = _database_urls()
    endpoint = os.environ.get("GRIDCREW_TEST_S3_ENDPOINT")
    access_key = os.environ.get("GRIDCREW_TEST_S3_ACCESS_KEY")
    secret_key = os.environ.get("GRIDCREW_TEST_S3_SECRET_KEY")
    if not endpoint or not access_key or not secret_key:
        pytest.skip("isolated S3-compatible test settings are required")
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
        s3_bucket="gridcrew-m2-s3-test",
    )
    object_store = S3ObjectStore(settings)
    await asyncio.to_thread(object_store.ensure_bucket)
    try:
        ids, checksum = await _seed_task_source(migration_engine)
        ids["approver"] = uuid4()
        ids["approver_membership"] = uuid4()
        ids["escalator"] = uuid4()
        ids["escalator_membership"] = uuid4()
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
                    "INSERT INTO principals (id, actor_type, status, display_name, version) "
                    "VALUES (:escalator, 'human', 'active', 'M2 S3 escalator', 1)"
                ),
                ids,
            )
            await connection.execute(
                text(
                    "INSERT INTO tenant_memberships "
                    "(id, tenant_id, principal_id, status, version, created_by, updated_by) "
                    "VALUES (:approver_membership, :tenant, :approver, 'active', 1, "
                    ":system, :system)"
                ),
                ids,
            )
            await connection.execute(
                text(
                    "INSERT INTO tenant_memberships "
                    "(id, tenant_id, principal_id, status, version, created_by, updated_by) "
                    "VALUES (:escalator_membership, :tenant, :escalator, 'active', 1, "
                    ":system, :system)"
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
                    "(id, tenant_id, principal_id, role_id, scope_type, organization_id, "
                    "workspace_id, status, version, created_by, updated_by) "
                    "SELECT :id, :tenant, :approver, r.id, 'workspace', NULL, :workspace, "
                    "'active', 1, :system, :system FROM access_roles r "
                    "WHERE r.tenant_id = :tenant AND r.business_key = 'tenant_admin'"
                ),
                {**ids, "id": uuid4()},
            )
            await connection.execute(
                text(
                    "INSERT INTO role_assignments "
                    "(id, tenant_id, principal_id, role_id, scope_type, organization_id, "
                    "workspace_id, status, version, created_by, updated_by) "
                    "SELECT :id, :tenant, :escalator, r.id, 'workspace', NULL, :workspace, "
                    "'active', 1, :system, :system FROM access_roles r "
                    "WHERE r.tenant_id = :tenant AND r.business_key = 'tenant_admin'"
                ),
                {**ids, "id": uuid4()},
            )
        source_key = f"test/tenants/{ids['tenant']}/artifacts/{ids['artifact']}/1.txt"
        await asyncio.to_thread(
            object_store.put_bytes,
            source_key,
            INPUT_BYTES,
            media_type="text/plain",
            checksum=checksum,
        )
        authorization = AuthorizationService(
            SqlAuthorizationReader.from_engine(application_engine),
            SqlSecurityAuditWriter.from_engine(application_engine),
        )
        task_store = SqlTaskStore.from_engine(application_engine)
        tasks = TaskService(authorization, task_store, environment="test")
        if decision_kind in {"approved_oidc", "approved_browser", "cancelled_browser"}:
            owner = await _real_oidc_subject(migration_engine, application_engine, settings, ids)
            approver = await _real_oidc_subject(
                migration_engine,
                application_engine,
                settings,
                ids,
                principal_key="approver",
                username="local-admin",
                credential_env_name="GRIDCREW_KEYCLOAK_LOCAL_ADMIN_PASSWORD",
            )
            assert owner.principal_id != approver.principal_id
        else:
            owner = _subject(ids, "owner")
            approver = _subject(ids, "approver")
        escalator = _subject(ids, "escalator")
        task = await tasks.create_task(
            owner,
            business_key=f"s3-approval-{uuid4().hex}",
            workspace_id=ids["workspace"],
            employee_release_id=ids["release"],
            goal="Inspect real bytes with a second-person approval",
            risk_level="high",
            artifact_id=ids["artifact"],
            artifact_version=1,
            expected_checksum=checksum,
            require_approval=True,
            approver_principal_id=ids["approver"],
            escalation_principal_id=ids["escalator"]
            if decision_kind == "timeout_escalated"
            else None,
            reason="S3 integration",
            idempotency_key=f"s3-task-{uuid4().hex}",
        )
        temporal_address = (
            None
            if decision_kind in {"timeout_escalated", "input_timeout", "input_timeout_race"}
            else os.environ.get("GRIDCREW_TEST_TEMPORAL_ADDRESS")
        )
        environment_factory = (
            WorkflowEnvironment.from_client(
                await Client.connect(
                    temporal_address,
                    data_converter=DATA_CONVERTER,
                    namespace=os.environ.get("GRIDCREW_TEMPORAL_NAMESPACE", "default"),
                )
            )
            if temporal_address
            else await WorkflowEnvironment.start_time_skipping(
                data_converter=DATA_CONVERTER,
                download_dest_dir=str(ROOT / ".tools/temporal-test-server"),
            )
        )
        async with environment_factory as environment:
            task_activities = SqlTaskActivityStore.from_engine(application_engine)
            control = TaskControlActivities(
                task_activities, SqlTaskCompensationStore.from_engine(application_engine)
            )
            approval_control = ApprovalControlActivities(
                SqlApprovalActivityStore.from_engine(application_engine)
            )
            input_control = InputControlActivities(
                SqlInputActivityStore.from_engine(application_engine)
            )
            artifact = ArtifactActivities(
                object_store, "gridcrew-m2-s3-test", task_activities, environment="test"
            )
            lifecycle = TaskLifecycleActivities(
                SqlTaskLifecycleStore.from_engine(application_engine), environment.client
            )
            async with AsyncExitStack() as stack:
                workers = await stack.enter_async_context(AsyncExitStack())
                await _start_workers(
                    workers,
                    environment.client,
                    control,
                    approval_control,
                    input_control,
                    artifact,
                    lifecycle=lifecycle,
                )
                start_dispatcher = TemporalDispatchService(
                    authorization,
                    SqlTemporalDispatchStore.from_engine(application_engine),
                    TemporalTaskClient(environment.client),
                    environment="test",
                )
                command_store = SqlTaskCommandStore.from_engine(application_engine)
                commands = TaskCommandService(authorization, task_store, command_store)
                lost_ack_client = _LostAckCommandClient(environment.client)
                update_dispatcher = TemporalCommandDispatchService(
                    command_store,
                    lost_ack_client
                    if decision_kind == "approved_lost_ack"
                    else TemporalCommandClient(environment.client),
                )
                with environment.auto_time_skipping_disabled():
                    started = await start_dispatcher.run_once("s3-start")
                    assert started.acknowledged >= 1
                    workflow_id = task_workflow_id(ids["tenant"], task.id)
                    task_handle = environment.client.get_workflow_handle(
                        workflow_id, result_type=TaskWorkflowResult
                    )
                    approval_id, subject_digest = await _wait_for_round(
                        application_engine, task.id, 1
                    )
                    child_id = f"gc-approval-v1-{ids['tenant'].hex}-{task.id.hex}-r1"
                    child_handle = environment.client.get_workflow_handle(
                        child_id, result_type=ApprovalWorkflowOutcome
                    )
                    before_query = await task_handle.fetch_history()
                    assert (await child_handle.query(HumanApprovalWorkflow.state))[
                        "status"
                    ] == "waiting"
                    after_query = await task_handle.fetch_history()
                    assert len(before_query.events) == len(after_query.events)
                    with pytest.raises(AuthorizationDenied, match="own task"):
                        await commands.submit_approval_decision(
                            owner,
                            approval_id=approval_id,
                            round=1,
                            command_id=uuid4(),
                            decision_kind="approved",
                            conditions=None,
                            reason="Self decision is forbidden",
                        )
                    with pytest.raises(ResourceNotFound):
                        await commands.submit_approval_decision(
                            replace(approver, tenant_id=uuid4()),
                            approval_id=approval_id,
                            round=1,
                            command_id=uuid4(),
                            decision_kind="approved",
                            conditions=None,
                            reason="Cross-tenant decision is forbidden",
                        )
                    if restart_workers:
                        await workers.aclose()
                        workers = await stack.enter_async_context(AsyncExitStack())
                        await _start_workers(
                            workers,
                            environment.client,
                            control,
                            approval_control,
                            input_control,
                            artifact,
                            lifecycle=lifecycle,
                        )
                        assert (await child_handle.query(HumanApprovalWorkflow.state))[
                            "status"
                        ] == "waiting"
                    if decision_kind == "requester_revoked_before_commit":
                        await workers.aclose()
                        workers = await stack.enter_async_context(AsyncExitStack())
                        await _start_workers(
                            workers,
                            environment.client,
                            control,
                            approval_control,
                            input_control,
                            artifact,
                            include_artifact=False,
                            lifecycle=lifecycle,
                        )
                    if decision_kind in {"cancelled", "cancelled_browser"}:
                        if decision_kind == "cancelled_browser":
                            await _browser_approval_round(
                                settings,
                                task.id,
                                update_dispatcher,
                                business_key=task.business_key,
                                start_dispatcher=start_dispatcher,
                                cancel=True,
                            )
                        else:
                            await task_handle.cancel()
                        with pytest.raises(WorkflowFailureError):
                            await asyncio.wait_for(task_handle.result(), timeout=20)
                        with pytest.raises(WorkflowFailureError):
                            await asyncio.wait_for(child_handle.result(), timeout=20)
                        reconciled = await start_dispatcher.reconcile_closed()
                        if decision_kind == "cancelled":
                            assert reconciled >= 1
                        cancelled_task = await tasks.get_task(owner, task.id)
                        assert cancelled_task.deliverables == ()
                        assert cancelled_task.execution is not None
                        assert cancelled_task.execution.state == "cancelled"
                        assert (await task_handle.fetch_history()).events[
                            -1
                        ].event_type == EventType.Value("EVENT_TYPE_WORKFLOW_EXECUTION_CANCELED")
                        assert (await child_handle.fetch_history()).events[
                            -1
                        ].event_type == EventType.Value("EVENT_TYPE_WORKFLOW_EXECUTION_CANCELED")
                        if decision_kind == "cancelled_browser":
                            async with application_engine.connect() as connection:
                                command_row = (
                                    await connection.execute(
                                        text(
                                            "SELECT command_id, actor_id FROM task_commands "
                                            "WHERE tenant_id=:tenant AND task_id=:task "
                                            "AND command_type='cancel'"
                                        ),
                                        {"tenant": ids["tenant"], "task": task.id},
                                    )
                                ).one()
                            assert command_row.actor_id == owner.principal_id
                            receipt = await commands.get_receipt(
                                owner, task_id=task.id, command_id=command_row.command_id
                            )
                            assert (
                                receipt.phase == "completed"
                                and receipt.result_code == "cancel_requested"
                            )
                        cancelled_approval = await commands.get_approval(approver, approval_id)
                        assert cancelled_approval.rounds[0].status_view == "cancelled"
                        await Replayer(
                            workflows=[DigitalEmployeeTaskWorkflow, HumanApprovalWorkflow],
                            data_converter=DATA_CONVERTER,
                        ).replay_workflow(await task_handle.fetch_history())
                        await Replayer(
                            workflows=[DigitalEmployeeTaskWorkflow, HumanApprovalWorkflow],
                            data_converter=DATA_CONVERTER,
                        ).replay_workflow(await child_handle.fetch_history())
                        with pytest.raises(ResourceConflict):
                            await commands.submit_approval_decision(
                                approver,
                                approval_id=approval_id,
                                round=1,
                                command_id=uuid4(),
                                decision_kind="approved",
                                conditions=None,
                                reason="Too late after cancellation",
                            )
                        async with application_engine.connect() as connection:
                            winner_count = await connection.scalar(
                                text(
                                    "SELECT count(*) FROM approval_decisions "
                                    "WHERE tenant_id = :tenant AND approval_id = :approval"
                                ),
                                {"tenant": ids["tenant"], "approval": approval_id},
                            )
                        assert winner_count == 0
                        return
                    if decision_kind == "cancel_vs_decision":
                        # Keep the parent from completing an artifact while cancel and
                        # approval Update are delivered concurrently.
                        await workers.aclose()
                        workers = await stack.enter_async_context(AsyncExitStack())
                        await _start_workers(
                            workers,
                            environment.client,
                            control,
                            approval_control,
                            input_control,
                            artifact,
                            include_artifact=False,
                            lifecycle=lifecycle,
                        )
                        racing_command_id = uuid4()
                        await commands.submit_approval_decision(
                            approver,
                            approval_id=approval_id,
                            round=1,
                            command_id=racing_command_id,
                            decision_kind="approved",
                            conditions=None,
                            reason="Racing with parent cancellation",
                        )
                        _, racing_dispatch = await asyncio.gather(
                            task_handle.cancel(),
                            update_dispatcher.run_once("s3-cancel-decision-race"),
                        )
                        assert racing_dispatch.claimed == 1
                        with pytest.raises(WorkflowFailureError):
                            await asyncio.wait_for(task_handle.result(), timeout=20)
                        assert await start_dispatcher.reconcile_closed() >= 1
                        for _ in range(5):
                            receipt = await commands.get_receipt(
                                approver, task_id=task.id, command_id=racing_command_id
                            )
                            if receipt.phase in {"completed", "rejected"}:
                                break
                            # The first send can lose its reply while the parent
                            # closes. The next durable dispatcher pass reconciles
                            # against the Temporal-close-derived round projection.
                            await asyncio.sleep(1.1)
                            await update_dispatcher.run_once("s3-after-cancel-race")
                        receipt = await commands.get_receipt(
                            approver, task_id=task.id, command_id=racing_command_id
                        )
                        assert receipt.phase in {"completed", "rejected"}
                        cancelled_task = await tasks.get_task(owner, task.id)
                        assert cancelled_task.deliverables == ()
                        assert cancelled_task.execution is not None
                        assert cancelled_task.execution.state == "cancelled"
                        async with application_engine.connect() as connection:
                            count = await connection.scalar(
                                text(
                                    "SELECT count(*) FROM approval_decisions "
                                    "WHERE tenant_id = :tenant AND approval_id = :approval"
                                ),
                                {"tenant": ids["tenant"], "approval": approval_id},
                            )
                        assert count in {0, 1}
                        assert (count == 1) == (receipt.phase == "completed")
                        return
                    if decision_kind == "timeout_escalated":
                        assert environment.supports_time_skipping
                        await environment.sleep(timedelta(days=1, seconds=1))
                        first_result = await asyncio.wait_for(child_handle.result(), timeout=20)
                        assert first_result.decision == "timed_out"
                        first_visible = await commands.list_approvals(approver)
                        assert first_visible[0].rounds[0].decision == "timed_out"
                        final_approval_id, final_subject_digest = await _wait_for_round(
                            application_engine, task.id, 2
                        )
                        assert final_approval_id == approval_id
                        final_child_handle = environment.client.get_workflow_handle(
                            f"gc-approval-v1-{ids['tenant'].hex}-{task.id.hex}-r2",
                            result_type=ApprovalWorkflowOutcome,
                        )
                        final_command_id = uuid4()
                        await commands.submit_approval_decision(
                            escalator,
                            approval_id=approval_id,
                            round=2,
                            command_id=final_command_id,
                            decision_kind="approved",
                            conditions=None,
                            reason="Escalated verification",
                        )
                        assert (
                            await update_dispatcher.run_once("s3-escalation-approval")
                        ).acknowledged == 1
                        assert (
                            await commands.get_receipt(
                                escalator, task_id=task.id, command_id=final_command_id
                            )
                        ).result_code == "approved"
                    else:
                        if decision_kind == "approved_browser":
                            assert temporal_address is not None
                            await _browser_approval_round(
                                settings,
                                task.id,
                                update_dispatcher,
                                business_key=task.business_key,
                                start_dispatcher=start_dispatcher,
                                supplement=True,
                            )
                            browser_result = await asyncio.wait_for(
                                task_handle.result(), timeout=20
                            )
                            await Replayer(
                                workflows=[DigitalEmployeeTaskWorkflow, HumanApprovalWorkflow],
                                data_converter=DATA_CONVERTER,
                            ).replay_workflow(await task_handle.fetch_history())
                            assert await start_dispatcher.reconcile_closed() >= 1
                            browser_task = await tasks.get_task(owner, task.id)
                            assert len(browser_task.deliverables) == 1
                            assert browser_task.deliverables[0].checksum == (
                                browser_result.output_checksum
                            )
                            revisions = await commands.list_input_requests(owner, task.id)
                            assert (
                                len(revisions) == 1
                                and revisions[0].request.close_reason == "provided"
                            )
                            assert len(revisions[0].revisions) == 1
                            assert (
                                revisions[0].revisions[0].values["review_context"]
                                == "Browser field inspection confirms source integrity"
                            )
                            approval = await commands.get_approval(approver, approval_id)
                            assert [round.decision for round in approval.rounds] == [
                                "changes_requested",
                                "approved",
                            ]
                            return
                        if decision_kind == "approved_oidc":
                            http_command_id = await _http_approval_round(
                                settings,
                                application_engine,
                                owner,
                                approver,
                                approval_id,
                                task.id,
                                update_dispatcher,
                            )
                            http_result = await asyncio.wait_for(task_handle.result(), timeout=20)
                            assert (await child_handle.result()).command_id == http_command_id
                            await Replayer(
                                workflows=[DigitalEmployeeTaskWorkflow, HumanApprovalWorkflow],
                                data_converter=DATA_CONVERTER,
                            ).replay_workflow(await task_handle.fetch_history())
                            assert await start_dispatcher.reconcile_closed() >= 1
                            http_task = await tasks.get_task(owner, task.id)
                            assert len(http_task.deliverables) == 1
                            assert http_task.deliverables[0].checksum == http_result.output_checksum
                            return
                        command_id = uuid4()
                        persisted = await commands.submit_approval_decision(
                            approver,
                            approval_id=approval_id,
                            round=1,
                            command_id=command_id,
                            decision_kind=(
                                "changes_requested"
                                if decision_kind in {"input_timeout", "input_timeout_race"}
                                else "approved"
                                if decision_kind
                                in {
                                    "approval_revoked",
                                    "requester_revoked_before_commit",
                                    "approved_lost_ack",
                                }
                                else decision_kind
                            ),
                            conditions={"max_output_bytes": 10485760}
                            if decision_kind == "conditionally_approved"
                            else None,
                            reason="Verified the source and summary",
                        )
                        assert persisted.phase == "persisted"
                        repeated = await commands.submit_approval_decision(
                            approver,
                            approval_id=approval_id,
                            round=1,
                            command_id=command_id,
                            decision_kind=(
                                "changes_requested"
                                if decision_kind in {"input_timeout", "input_timeout_race"}
                                else "approved"
                                if decision_kind
                                in {
                                    "approval_revoked",
                                    "requester_revoked_before_commit",
                                    "approved_lost_ack",
                                }
                                else decision_kind
                            ),
                            conditions={"max_output_bytes": 10485760}
                            if decision_kind == "conditionally_approved"
                            else None,
                            reason="Verified the source and summary",
                        )
                        assert repeated.command_id == persisted.command_id
                        assert repeated.phase == "persisted"
                        with pytest.raises(IdempotencyConflict):
                            await commands.submit_approval_decision(
                                approver,
                                approval_id=approval_id,
                                round=1,
                                command_id=command_id,
                                decision_kind="rejected",
                                conditions=None,
                                reason="Same ID with a different payload",
                            )
                        competing_command_id = None
                        if competing_decision:
                            competing_command_id = uuid4()
                            other = await commands.submit_approval_decision(
                                approver,
                                approval_id=approval_id,
                                round=1,
                                command_id=competing_command_id,
                                decision_kind="rejected",
                                conditions=None,
                                reason="Concurrent contrary decision",
                            )
                            assert other.phase == "persisted"
                        if decision_kind == "approval_revoked":
                            async with migration_engine.begin() as connection:
                                await connection.execute(
                                    text(
                                        "UPDATE role_assignments SET status = 'disabled', "
                                        "version = version + 1, updated_by = :system "
                                        "WHERE tenant_id = :tenant AND principal_id = :approver"
                                    ),
                                    ids,
                                )
                            denied = await update_dispatcher.run_once("s3-revoked-approval")
                            assert denied.rejected == 1
                            rejected_receipt = await commands.get_receipt(
                                owner, task_id=task.id, command_id=command_id
                            )
                            assert rejected_receipt.phase == "rejected"
                            assert rejected_receipt.result_code == "authorization_revoked"
                            assert (await child_handle.query(HumanApprovalWorkflow.state))[
                                "status"
                            ] == "waiting"
                            await task_handle.cancel()
                            with pytest.raises(WorkflowFailureError):
                                await asyncio.wait_for(task_handle.result(), timeout=20)
                            assert await start_dispatcher.reconcile_closed() >= 1
                            assert (await tasks.get_task(owner, task.id)).deliverables == ()
                            return
                        dispatched = await update_dispatcher.run_once("s3-update")
                        if decision_kind == "approved_lost_ack":
                            assert dispatched.outcome_unknown == 1
                            assert lost_ack_client.sent_ids == [command_id]
                            assert (
                                await update_dispatcher.run_once("s3-after-lost-ack")
                            ).claimed == 0
                        else:
                            assert dispatched.acknowledged == 1
                        if decision_kind == "requester_revoked_before_commit":
                            assert (await child_handle.result()).decision == "approved"
                            async with migration_engine.begin() as connection:
                                await connection.execute(
                                    text(
                                        "UPDATE role_assignments SET status = 'disabled', "
                                        "version = version + 1, updated_by = :system "
                                        "WHERE tenant_id = :tenant AND principal_id = :owner"
                                    ),
                                    ids,
                                )
                            await workers.enter_async_context(
                                Worker(
                                    environment.client,
                                    task_queue=TASK_ARTIFACT_TASK_QUEUE,
                                    activities=[
                                        artifact.inspect_task_artifact,
                                        artifact.stage_task_artifact,
                                        artifact.commit_approved_task,
                                    ],
                                )
                            )
                            with pytest.raises(WorkflowFailureError):
                                await asyncio.wait_for(task_handle.result(), timeout=20)
                            assert await start_dispatcher.reconcile_closed() >= 1
                            failed_task = await tasks.get_task(approver, task.id)
                            assert failed_task.deliverables == ()
                            assert failed_task.execution is not None
                            assert failed_task.execution.state == "failed"
                            output_key = build_object_key(
                                f"artifacts/task-{task.id.hex}/verification-result-v1.json",
                                environment="test",
                                tenant_id=str(ids["tenant"]),
                            )
                            with pytest.raises(ClientError):
                                await asyncio.to_thread(object_store.head, output_key)
                            return
                        if competing_command_id is not None:
                            loser = await commands.get_receipt(
                                approver, task_id=task.id, command_id=competing_command_id
                            )
                            assert loser.phase == "rejected"
                            assert loser.result_code == "approval_round_closed"
                        receipt = await commands.get_receipt(
                            approver, task_id=task.id, command_id=command_id
                        )
                        assert receipt.phase == "completed"
                        assert receipt.result_code == (
                            "approved"
                            if decision_kind in {"approved_oidc", "approved_lost_ack"}
                            else "changes_requested"
                            if decision_kind in {"input_timeout", "input_timeout_race"}
                            else decision_kind
                        )
                    if decision_kind not in {
                        "changes_requested",
                        "input_timeout",
                        "input_timeout_race",
                    }:
                        assert await commands.list_input_requests(owner, task.id) == ()
                    visible = await commands.list_approvals(approver)
                    assert len(visible) == 1
                    assert visible[0].id == approval_id
                    assert visible[0].rounds[0].decision == (
                        "timed_out"
                        if decision_kind == "timeout_escalated"
                        else "approved"
                        if decision_kind in {"approved_oidc", "approved_lost_ack"}
                        else "changes_requested"
                        if decision_kind in {"input_timeout", "input_timeout_race"}
                        else decision_kind
                    )
                    with pytest.raises(ResourceConflict):
                        await commands.submit_approval_decision(
                            approver,
                            approval_id=approval_id,
                            round=1,
                            command_id=uuid4(),
                            decision_kind="approved",
                            conditions=None,
                            reason="Too late after round closure",
                        )
                    assert await commands.list_approvals(owner) == ()
                    if decision_kind != "timeout_escalated":
                        final_command_id = command_id
                        final_child_handle = child_handle
                        final_subject_digest = subject_digest
                    if decision_kind in {
                        "changes_requested",
                        "input_timeout",
                        "input_timeout_race",
                    }:
                        first_result = await asyncio.wait_for(child_handle.result(), timeout=20)
                        assert first_result.decision == "changes_requested"
                        await Replayer(
                            workflows=[DigitalEmployeeTaskWorkflow, HumanApprovalWorkflow],
                            data_converter=DATA_CONVERTER,
                        ).replay_workflow(await child_handle.fetch_history())
                        input_round = await _wait_for_input_request(commands, owner, task.id)
                        if decision_kind == "input_timeout_race":
                            assert environment.supports_time_skipping
                            await environment.sleep(timedelta(hours=23, minutes=59, seconds=50))
                            assert (await commands.list_input_requests(owner, task.id))[
                                -1
                            ].request.close_reason is None
                        if decision_kind == "input_timeout":
                            assert environment.supports_time_skipping
                            await environment.sleep(timedelta(days=1, seconds=1))
                            with pytest.raises(WorkflowFailureError):
                                await asyncio.wait_for(task_handle.result(), timeout=20)
                            requests = await commands.list_input_requests(owner, task.id)
                            assert requests[-1].request.close_reason == "timed_out"
                            with pytest.raises(ResourceConflict):
                                await commands.submit_input_revision(
                                    owner,
                                    task_id=task.id,
                                    round=input_round,
                                    command_id=uuid4(),
                                    review_context="Arrived after Temporal timer",
                                    reason="Too late",
                                )
                            assert await start_dispatcher.reconcile_closed() >= 1
                            failed_task = await tasks.get_task(owner, task.id)
                            assert failed_task.deliverables == ()
                            assert failed_task.execution is not None
                            assert failed_task.execution.state == "failed"
                            return
                        input_command_id = uuid4()
                        input_command = await commands.submit_input_revision(
                            owner,
                            task_id=task.id,
                            round=input_round,
                            command_id=input_command_id,
                            review_context="Field inspection confirms source integrity",
                            reason="Requested by first approval round",
                        )
                        assert input_command.phase == "persisted"
                        if decision_kind == "input_timeout_race":
                            delivery, _ = await asyncio.gather(
                                update_dispatcher.run_once("s3-input-timeout-race"),
                                environment.sleep(timedelta(seconds=20)),
                            )
                            assert delivery.claimed == 1
                        else:
                            assert (await update_dispatcher.run_once("s3-input")).acknowledged == 1
                        input_receipt = await commands.get_receipt(
                            owner, task_id=task.id, command_id=input_command_id
                        )
                        if decision_kind == "input_timeout_race":
                            for _ in range(5):
                                if input_receipt.phase in {"completed", "rejected"}:
                                    break
                                await asyncio.sleep(1.1)
                                await update_dispatcher.run_once("s3-input-race-reconcile")
                                input_receipt = await commands.get_receipt(
                                    owner, task_id=task.id, command_id=input_command_id
                                )
                            assert input_receipt.phase in {"completed", "rejected"}
                            if input_receipt.phase == "rejected":
                                with pytest.raises(WorkflowFailureError):
                                    await asyncio.wait_for(task_handle.result(), timeout=20)
                                requests = await commands.list_input_requests(owner, task.id)
                                assert requests[-1].request.close_reason == "timed_out"
                                assert requests[-1].revisions == ()
                                assert await start_dispatcher.reconcile_closed() >= 1
                                assert (await tasks.get_task(owner, task.id)).deliverables == ()
                                return
                        assert input_receipt.result_code == "input_revision_added"
                        revised = await commands.list_input_requests(owner, task.id)
                        assert revised[-1].request.close_reason == "provided"
                        assert len(revised[-1].revisions) == 1
                        assert revised[-1].revisions[0].values["review_context"] == (
                            "Field inspection confirms source integrity"
                        )
                        final_approval_id, final_subject_digest = await _wait_for_round(
                            application_engine, task.id, 2
                        )
                        assert final_approval_id == approval_id
                        assert final_subject_digest != subject_digest
                        final_child_handle = environment.client.get_workflow_handle_for(
                            HumanApprovalWorkflow.run,
                            f"gc-approval-v1-{ids['tenant'].hex}-{task.id.hex}-r2",
                        )
                        final_command_id = uuid4()
                        await commands.submit_approval_decision(
                            approver,
                            approval_id=approval_id,
                            round=2,
                            command_id=final_command_id,
                            decision_kind="approved",
                            conditions=None,
                            reason="Revision verified",
                        )
                        assert (
                            await update_dispatcher.run_once("s3-second-approval")
                        ).acknowledged == 1
                        assert (
                            await commands.get_receipt(
                                approver, task_id=task.id, command_id=final_command_id
                            )
                        ).result_code == "approved"
                    if decision_kind == "rejected":
                        with pytest.raises(WorkflowFailureError):
                            await asyncio.wait_for(task_handle.result(), timeout=20)
                        result = None
                    else:
                        result = await asyncio.wait_for(task_handle.result(), timeout=20)
                    child_result = await asyncio.wait_for(final_child_handle.result(), timeout=20)
                    assert child_result.subject_digest == final_subject_digest
                    assert child_result.command_id == final_command_id
                    history = await task_handle.fetch_history()
                    child_history = await final_child_handle.fetch_history()
                    assert history.events[-1].event_type == EventType.Value(
                        "EVENT_TYPE_WORKFLOW_EXECUTION_FAILED"
                        if decision_kind == "rejected"
                        else "EVENT_TYPE_WORKFLOW_EXECUTION_COMPLETED"
                    )
                    assert child_history.events[-1].event_type == EventType.Value(
                        "EVENT_TYPE_WORKFLOW_EXECUTION_COMPLETED"
                    )
                    await Replayer(
                        workflows=[DigitalEmployeeTaskWorkflow, HumanApprovalWorkflow],
                        data_converter=DATA_CONVERTER,
                    ).replay_workflow(history)
                    await Replayer(
                        workflows=[DigitalEmployeeTaskWorkflow, HumanApprovalWorkflow],
                        data_converter=DATA_CONVERTER,
                    ).replay_workflow(child_history)
                    assert await start_dispatcher.reconcile_closed() >= 1
        persisted_task = await tasks.get_task(owner, task.id)
        assert persisted_task.execution is not None
        if decision_kind == "rejected":
            assert persisted_task.deliverables == ()
            assert persisted_task.execution.state == "failed"
        else:
            assert result is not None
            assert len(persisted_task.deliverables) == 1
            assert persisted_task.deliverables[0].checksum == result.output_checksum
            assert persisted_task.execution.state == "completed"
        async with application_engine.connect() as connection:
            counts = (
                await connection.execute(
                    text(
                        "SELECT (SELECT count(*) FROM approval_decisions "
                        "WHERE tenant_id = :tenant AND approval_id = :approval), "
                        "(SELECT count(*) FROM task_deliverables "
                        "WHERE tenant_id = :tenant AND task_id = :task), "
                        "(SELECT count(*) FROM command_receipts "
                        "WHERE tenant_id = :tenant AND command_id = :command "
                        "AND phase = 'completed'), "
                        "(SELECT count(*) FROM audit_events WHERE tenant_id = :tenant "
                        "AND action = 'approval:decide' AND object_id = :approval), "
                        "(SELECT count(*) FROM outbox_events WHERE tenant_id = :tenant "
                        "AND event_type = 'gridcrew.approval.decision.v1' "
                        "AND aggregate_id = :approval), "
                        "(SELECT count(*) FROM audit_events WHERE tenant_id = :tenant "
                        "AND action = 'task:provide_input' AND object_id IN "
                        "(SELECT id FROM input_revisions WHERE tenant_id = :tenant "
                        "AND task_id = :task)), "
                        "(SELECT count(*) FROM outbox_events WHERE tenant_id = :tenant "
                        "AND event_type = 'gridcrew.task.input_revision.v1' "
                        "AND aggregate_id = :task)"
                    ),
                    {
                        "tenant": ids["tenant"],
                        "task": task.id,
                        "approval": approval_id,
                        "command": final_command_id,
                    },
                )
            ).one()
        approval_count = (
            2
            if decision_kind in {"changes_requested", "timeout_escalated", "input_timeout_race"}
            else 1
        )
        input_count = 1 if decision_kind in {"changes_requested", "input_timeout_race"} else 0
        assert tuple(counts) == (
            approval_count,
            0 if decision_kind == "rejected" else 1,
            1,
            approval_count,
            approval_count,
            input_count,
            input_count,
        )
    finally:
        await application_engine.dispose()
        await migration_engine.dispose()
