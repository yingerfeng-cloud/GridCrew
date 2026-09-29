"""Owned four-state DR fixture: real API/OIDC, stores and three SDK queues.

The source fault is restricted to one actual Task after its real delivery. No
Task/Run lifecycle row is synthesized. Target stores are unmodified production
adapters; HTTP uses the production ASGI app, not a browser/E2E substitute.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import timedelta
from typing import Any, cast
from urllib.parse import urljoin, urlparse
from uuid import UUID, uuid4

import httpx2
from fastapi import FastAPI
from gridcrew_api import create_app
from gridcrew_api.runtime import ApiRuntime, InfrastructureRuntime
from gridcrew_application import (
    AuthorizationService,
    TaskService,
    TemporalCommandDispatchService,
    TemporalDispatchService,
)
from gridcrew_config import Environment, Settings
from gridcrew_dispatcher.main import TemporalCommandClient, TemporalTaskClient
from gridcrew_dispatcher.schedule_client import TemporalScheduleClient
from gridcrew_dispatcher.schedule_dispatch import (
    ScheduleCreateDispatchService,
    ScheduleStateDispatchService,
)
from gridcrew_object_store import S3ObjectStore
from gridcrew_persistence import (
    SqlApprovalActivityStore,
    SqlAuthorizationReader,
    SqlInputActivityStore,
    SqlScheduleControlStore,
    SqlScheduleStore,
    SqlSecurityAuditWriter,
    SqlTaskActivityStore,
    SqlTaskCommandStore,
    SqlTaskCompensationStore,
    SqlTaskLifecycleStore,
    SqlTaskStore,
    SqlTemporalDispatchStore,
)
from gridcrew_temporal_workflows import (
    TASK_ARTIFACT_TASK_QUEUE,
    TASK_CONTROL_TASK_QUEUE,
    TASK_WORKFLOW_TASK_QUEUE,
    DigitalEmployeeTaskWorkflow,
    HumanApprovalWorkflow,
    ScheduledEmployeeWorkflow,
)
from gridcrew_worker_artifact.activities import ArtifactActivities
from gridcrew_worker_tool.approval_activities import ApprovalControlActivities
from gridcrew_worker_tool.input_activities import InputControlActivities
from gridcrew_worker_tool.schedule_activities import ScheduleControlActivities
from gridcrew_worker_tool.task_activities import TaskControlActivities
from gridcrew_worker_tool.task_lifecycle import TaskLifecycleActivities
from gridcrew_worker_tool.task_runs import TaskRunActivities
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from temporalio.client import Client
from temporalio.worker import Worker

from scripts.verification_support import jwt_subject, service_access_token
from tests.integration.test_m1_privilege_escalation import seed_role
from tests.integration.test_m1_role_matrix import seed_baseline_role
from tests.integration.test_m2_task_compensation import _FailedUntilReleased, _PausedRecordControl
from tests.integration.test_m2_task_delivery import INPUT_BYTES, _seed_task_source
from tests.integration.test_oidc_human_login import LoginFormParser

BUILD_ID = "gridcrew-m2-s6-compatible-v1"


def settings_for(configured: dict[str, str]) -> Settings:
    issuer = configured["GRIDCREW_OIDC_ISSUER"]
    return Settings(
        env=Environment.TEST,
        database_url=SecretStr(
            "postgresql+asyncpg://gridcrew:"
            + configured["GRIDCREW_POSTGRES_PASSWORD"]
            + "@127.0.0.1:"
            + configured["GRIDCREW_POSTGRES_PORT"]
            + "/gridcrew"
        ),
        temporal_address="127.0.0.1:" + configured["GRIDCREW_M2_DR_TEMPORAL_PORT"],
        temporal_namespace=configured["GRIDCREW_TEMPORAL_NAMESPACE"],
        temporal_worker_build_id=BUILD_ID,
        s3_endpoint="http://127.0.0.1:" + configured["GRIDCREW_S3_PORT"],
        s3_access_key=SecretStr(configured["GRIDCREW_S3_ACCESS_KEY"]),
        s3_secret_key=SecretStr(configured["GRIDCREW_S3_SECRET_KEY"]),
        s3_bucket=configured["GRIDCREW_S3_BUCKET"],
        oidc_issuer=issuer,
        oidc_authorization_endpoint=issuer + "/protocol/openid-connect/auth",
        oidc_token_endpoint=issuer + "/protocol/openid-connect/token",
        oidc_jwks_uri=issuer + "/protocol/openid-connect/certs",
        oidc_end_session_endpoint=issuer + "/protocol/openid-connect/logout",
        oidc_client_secret=SecretStr(configured["GRIDCREW_OIDC_CLIENT_SECRET"]),
        # Approved local realm callback. ASGI transport owns this logical address;
        # no existing machine API port is bound, restarted or contacted.
        api_public_base_url="http://127.0.0.1:8000",
        web_base_url="http://127.0.0.1:5173",
    )


async def seed_owned_source(
    migration: AsyncEngine, settings: Settings, configured: dict[str, str]
) -> tuple[dict[str, UUID], str]:
    ids, checksum = await _seed_task_source(migration)
    ids["approver"], ids["service"] = uuid4(), uuid4()
    service_subject = jwt_subject(await asyncio.to_thread(service_access_token, configured))
    async with migration.begin() as connection:
        for principal, actor_type in ((ids["approver"], "human"), (ids["service"], "service")):
            await connection.execute(
                text(
                    "INSERT INTO principals (id,actor_type,status,display_name,version) "
                    "VALUES (:id,:type,'active','Owned DR fixture',1)"
                ),
                {"id": principal, "type": actor_type},
            )
            await connection.execute(
                text(
                    "INSERT INTO tenant_memberships (id,tenant_id,principal_id,status,version,"
                    "created_by,updated_by) "
                    "VALUES (:id,:tenant,:principal,'active',1,:system,:system)"
                ),
                {
                    "id": uuid4(),
                    "tenant": ids["tenant"],
                    "principal": principal,
                    "system": ids["system"],
                },
            )
        for key, subject in (
            ("owner", "22000000-0000-4000-8000-000000000002"),
            ("approver", "22000000-0000-4000-8000-000000000001"),
            ("service", service_subject),
        ):
            await connection.execute(
                text(
                    "INSERT INTO external_identities (id,issuer,subject,principal_id) "
                    "VALUES (:id,:issuer,:subject,:principal)"
                ),
                {
                    "id": uuid4(),
                    "issuer": settings.oidc_issuer,
                    "subject": subject,
                    "principal": ids[key],
                },
            )
        await connection.execute(
            text(
                "INSERT INTO user_profiles (principal_id,email,display_name) "
                "VALUES (:id,'dr-approver@gridcrew.invalid','Owned DR approver')"
            ),
            {"id": ids["approver"]},
        )
        for key, role in (("approver", "tenant_admin"), ("service", "service_subject")):
            await seed_baseline_role(
                connection,
                tenant_id=ids["tenant"],
                system_id=ids["system"],
                principal_id=ids[key],
                role_key=role,
                scope_type="workspace",
                workspace_id=ids["workspace"],
            )
        # service_subject intentionally does not grant task:create. Like the
        # approved S4 fixture, explicitly assign the existing member baseline
        # within this one owned workspace; never widen a baseline policy.
        await connection.execute(
            text(
                "INSERT INTO role_assignments (id,tenant_id,principal_id,role_id,scope_type,"
                "workspace_id,status,version,created_by,updated_by) "
                "SELECT :id,:tenant,:principal,id,'workspace',:workspace,"
                "'active',1,:system,:system "
                "FROM access_roles WHERE tenant_id=:tenant AND business_key='member'"
            ),
            {
                "id": uuid4(),
                "tenant": ids["tenant"],
                "principal": ids["service"],
                "workspace": ids["workspace"],
                "system": ids["system"],
            },
        )
        input_role, input_policy = uuid4(), uuid4()
        await seed_role(
            connection,
            tenant_id=ids["tenant"],
            actor_id=ids["system"],
            role_id=input_role,
            role_key="owned-dr-input-provider",
            policy_id=input_policy,
            policy_key="owned-dr-input-provider-v1",
            actions=("task:provide_input",),
        )
        await connection.execute(
            text(
                "INSERT INTO role_assignments (id,tenant_id,principal_id,role_id,scope_type,"
                "workspace_id,status,version,created_by,updated_by) "
                "VALUES (:id,:tenant,:principal,:role,'workspace',:workspace,'active',1,"
                ":system,:system)"
            ),
            {
                "id": uuid4(),
                "tenant": ids["tenant"],
                "principal": ids["owner"],
                "role": input_role,
                "workspace": ids["workspace"],
                "system": ids["system"],
            },
        )
        await connection.execute(
            text(
                "INSERT INTO service_identities (id,tenant_id,principal_id,business_key,"
                "credential_ref,purpose,status,version,created_by,updated_by) "
                "VALUES (:id,:tenant,:principal,'owned-dr-service',"
                "'keycloak:gridcrew-local-service','Owned DR Schedule', 'active',1,:system,:system)"
            ),
            {
                "id": uuid4(),
                "tenant": ids["tenant"],
                "principal": ids["service"],
                "system": ids["system"],
            },
        )
    objects = S3ObjectStore(settings)
    await asyncio.to_thread(objects.ensure_bucket)
    await asyncio.to_thread(
        objects.put_bytes,
        f"test/tenants/{ids['tenant']}/artifacts/{ids['artifact']}/1.txt",
        INPUT_BYTES,
        media_type="text/plain",
        checksum=checksum,
    )
    return ids, checksum


class HumanHttp:
    def __init__(
        self, http: httpx2.AsyncClient, csrf: str, principal: str, cookie_hash: str
    ) -> None:
        self.http, self.csrf, self.principal, self.cookie_hash = http, csrf, principal, cookie_hash

    async def post(
        self, path: str, body: dict[str, Any], *, status: int = 202, idempotency: str | None = None
    ) -> dict[str, Any]:
        headers = {"Origin": "http://127.0.0.1:5173", "X-CSRF-Token": self.csrf}
        if idempotency:
            headers["Idempotency-Key"] = idempotency
        response = await self.http.post(path, json=body, headers=headers)
        assert response.status_code == status, (path, response.status_code)
        return cast(dict[str, Any], response.json())

    async def get(self, path: str) -> dict[str, Any]:
        response = await self.http.get(path)
        assert response.status_code == 200, (path, response.status_code)
        return cast(dict[str, Any], response.json())


async def login_human(
    stack: AsyncExitStack,
    app: FastAPI,
    settings: Settings,
    configured: dict[str, str],
    *,
    admin: bool,
) -> HumanHttp:
    http = await stack.enter_async_context(
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url=settings.api_public_base_url,
            follow_redirects=False,
        )
    )
    start = await http.get("/auth/login")
    assert start.status_code == 302
    async with httpx2.AsyncClient(timeout=10, follow_redirects=False, trust_env=False) as identity:
        page = await identity.get(start.headers["location"])
        assert page.status_code == 200
        parser = LoginFormParser()
        parser.feed(page.text)
        assert parser.action is not None
        submitted = await identity.post(
            urljoin(str(page.url), parser.action),
            data={
                "username": "local-admin" if admin else "local-member",
                "password": configured[
                    "GRIDCREW_KEYCLOAK_LOCAL_ADMIN_PASSWORD"
                    if admin
                    else "GRIDCREW_KEYCLOAK_LOCAL_MEMBER_PASSWORD"
                ],
                "credentialId": "",
            },
            headers={
                "Cookie": "; ".join(
                    f"{cookie.name}={cookie.value}" for cookie in identity.cookies.jar
                )
            },
        )
        assert submitted.status_code in {302, 303}
        callback = submitted.headers["location"]
        assert urlparse(callback).path == "/auth/callback"
    complete = await http.get(callback)
    assert complete.status_code == 302
    me = await http.get("/api/v1/me")
    assert me.status_code == 200
    value = me.json()
    cookie = http.cookies.get(settings.session_cookie_name)
    assert cookie
    return HumanHttp(
        http,
        str(value["csrf_token"]),
        str(value["principal_id"]),
        hashlib.sha256(cookie.encode()).hexdigest(),
    )


@asynccontextmanager
async def api_harness(settings: Settings) -> AsyncIterator[tuple[FastAPI, AsyncExitStack]]:
    runtime = InfrastructureRuntime(settings)
    app = create_app(settings, runtime_override=cast(ApiRuntime, runtime))
    try:
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(app.router.lifespan_context(app))
            yield app, stack
    finally:
        await runtime.close()


class BusinessWorkers:
    """Three real SDK queue boundaries; optional single owned source fault."""

    def __init__(
        self, settings: Settings, client: Client, *, fault_task: UUID | None = None
    ) -> None:
        self.settings, self.client, self.fault_task = settings, client, fault_task
        self.engine = create_async_engine(settings.database_url.get_secret_value())
        self.stack = AsyncExitStack()
        activity_store = SqlTaskActivityStore.from_engine(self.engine)
        if fault_task is not None:
            self.compensation: SqlTaskCompensationStore = _FailedUntilReleased.from_engine(
                self.engine
            )
            assert isinstance(self.compensation, _FailedUntilReleased)
            self.compensation.owned_task_id = fault_task
            self.control: TaskControlActivities = _PausedRecordControl(
                activity_store, self.compensation, fault_task
            )
        else:
            self.compensation = SqlTaskCompensationStore.from_engine(self.engine)
            self.control = TaskControlActivities(activity_store, self.compensation)
        lifecycle_store = SqlTaskLifecycleStore.from_engine(self.engine)
        lifecycle = TaskLifecycleActivities(lifecycle_store, client)
        approval = ApprovalControlActivities(SqlApprovalActivityStore.from_engine(self.engine))
        inputs = InputControlActivities(SqlInputActivityStore.from_engine(self.engine))
        runs = TaskRunActivities(SqlTemporalDispatchStore.from_engine(self.engine), client)
        authorization = AuthorizationService(
            SqlAuthorizationReader.from_engine(self.engine),
            SqlSecurityAuditWriter.from_engine(self.engine),
        )
        task_store = SqlTaskStore.from_engine(self.engine)
        schedules = ScheduleControlActivities(
            SqlScheduleStore.from_engine(self.engine),
            task_store,
            TaskService(authorization, task_store, environment="test"),
            client,
        )
        artifacts = ArtifactActivities(
            S3ObjectStore(settings), "owned-m2-dr", activity_store, environment="test"
        )
        self.identities = [
            "owned-m2-dr-agent-" + uuid4().hex,
            "owned-m2-dr-control-" + uuid4().hex,
            "owned-m2-dr-artifact-" + uuid4().hex,
        ]
        self.workers = [
            Worker(
                client,
                task_queue=TASK_WORKFLOW_TASK_QUEUE,
                workflows=[
                    DigitalEmployeeTaskWorkflow,
                    HumanApprovalWorkflow,
                    ScheduledEmployeeWorkflow,
                ],
                identity=self.identities[0],
                max_concurrent_workflow_tasks=16,
                max_cached_workflows=256,
                build_id=BUILD_ID,
                graceful_shutdown_timeout=timedelta(seconds=20),
            ),
            Worker(
                client,
                task_queue=TASK_CONTROL_TASK_QUEUE,
                activities=[
                    self.control.prepare_task,
                    self.control.record_result,
                    self.control.compensate_result,
                    self.control.mark_compensation_pending,
                    lifecycle.request_cancel,
                    lifecycle.accept_recovery,
                    lifecycle.complete_recovery,
                    approval.begin_approval,
                    approval.decide_approval,
                    approval.timeout_approval,
                    inputs.open_input,
                    inputs.accept_input,
                    inputs.timeout_input,
                    runs.register_continued_run,
                    schedules.start_occurrence,
                    schedules.check_task,
                ],
                identity=self.identities[1],
                max_concurrent_activities=16,
                build_id=BUILD_ID,
                graceful_shutdown_timeout=timedelta(seconds=20),
            ),
            Worker(
                client,
                task_queue=TASK_ARTIFACT_TASK_QUEUE,
                activities=[
                    artifacts.inspect_task_artifact,
                    artifacts.stage_task_artifact,
                    artifacts.commit_approved_task,
                ],
                identity=self.identities[2],
                max_concurrent_activities=16,
                build_id=BUILD_ID,
                graceful_shutdown_timeout=timedelta(seconds=20),
            ),
        ]
        self.dispatch = TemporalDispatchService(
            authorization,
            SqlTemporalDispatchStore.from_engine(self.engine),
            TemporalTaskClient(client),
            environment="test",
        )
        self.commands = TemporalCommandDispatchService(
            SqlTaskCommandStore.from_engine(self.engine),
            TemporalCommandClient(client, lifecycle_store),
        )
        self.schedule_create = ScheduleCreateDispatchService(
            authorization,
            SqlScheduleControlStore.from_engine(self.engine),
            TemporalScheduleClient(client),
            batch_size=20,
            lease_duration=timedelta(seconds=30),
        )
        self.schedule_state = ScheduleStateDispatchService(
            authorization,
            SqlScheduleControlStore.from_engine(self.engine),
            SqlScheduleStore.from_engine(self.engine),
            task_store,
            TemporalScheduleClient(client),
            environment="test",
            batch_size=20,
            lease_duration=timedelta(seconds=30),
        )

    async def __aenter__(self) -> BusinessWorkers:
        try:
            for worker in self.workers:
                await self.stack.enter_async_context(worker)
        except BaseException:
            await self.__aexit__(None, None, None)
            raise
        return self

    async def __aexit__(self, *_: object) -> None:
        try:
            await self.stack.aclose()
        finally:
            await self.engine.dispose()


async def wait_phase(client: Client, workflow_id: str, phase: str) -> dict[str, Any]:
    async with asyncio.timeout(60):
        while True:
            state = await client.get_workflow_handle(workflow_id).query("state")
            if state["phase"] == phase:
                return cast(dict[str, Any], state)
            await asyncio.sleep(0.1)
