from __future__ import annotations

import asyncio
import hashlib
import json
import os
import secrets
from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlparse
from uuid import UUID, uuid4

import httpx2
import pytest
from alembic import command
from alembic.config import Config
from gridcrew_api.authentication import OidcProvider
from gridcrew_application import (
    ActorContext,
    ArtifactService,
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationService,
    AuthorizationSubject,
    IdempotencyConflict,
    MutationMetadata,
    OpenWorkflowExecution,
    ResourceConflict,
    ResourceNotFound,
    StartDispatch,
    TaskRecord,
    TaskService,
    TemporalDispatchService,
    WorkerBuildObservation,
    WorkflowCloseReceipt,
    WorkflowStartReceipt,
    task_workflow_id,
)
from gridcrew_application.execution import (
    BUILTIN_TASK_INPUT_SCHEMA,
    BUILTIN_TASK_OUTPUT_SCHEMA,
    BUILTIN_TASK_WORKFLOW,
    BUILTIN_TASK_WORKFLOW_BUILD,
)
from gridcrew_config import Environment, Settings
from gridcrew_contracts import TaskWorkflowResult
from gridcrew_dispatcher.main import TemporalTaskClient
from gridcrew_domain import ActorType
from gridcrew_object_store import S3ObjectStore
from gridcrew_persistence import (
    AuthenticationStore,
    SqlArtifactStore,
    SqlAuthorizationReader,
    SqlSecurityAuditWriter,
    SqlTaskActivityStore,
    SqlTaskCompensationStore,
    SqlTaskStore,
    SqlTemporalDispatchStore,
)
from gridcrew_persistence.evaluation_dispatch_scope import DispatchScope
from gridcrew_temporal_workflows import (
    DATA_CONVERTER,
    TASK_ARTIFACT_TASK_QUEUE,
    TASK_CONTROL_TASK_QUEUE,
    TASK_WORKFLOW_TASK_QUEUE,
    DigitalEmployeeTaskWorkflow,
)
from gridcrew_worker_artifact.activities import ArtifactActivities
from gridcrew_worker_tool.task_activities import TaskControlActivities
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from temporalio.api.enums.v1 import EventType
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

from tests.integration.test_m1_role_matrix import seed_baseline_role
from tests.integration.test_m2_execution_facts import seed_release_dependencies
from tests.integration.test_oidc_human_login import LoginFormParser

ROOT = Path(__file__).resolve().parents[2]
INPUT_BYTES = b"alpha beta\nnext line\n"


class _LostStartAcknowledgement(SqlTemporalDispatchStore):
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        evaluation_scope: DispatchScope | None = None,
    ) -> None:
        super().__init__(session_factory, evaluation_scope=evaluation_scope)
        self.fail_once = True
        self.fail_dispatch_id: UUID | None = None

    async def acknowledge_start(
        self,
        *,
        dispatch_id: UUID,
        worker_id: str,
        receipt: WorkflowStartReceipt,
        now: datetime,
    ) -> None:
        if self.fail_once and (
            self.fail_dispatch_id is None or dispatch_id == self.fail_dispatch_id
        ):
            self.fail_once = False
            raise OSError("simulated lost acknowledgement after Temporal accepted start")
        await super().acknowledge_start(
            dispatch_id=dispatch_id,
            worker_id=worker_id,
            receipt=receipt,
            now=now,
        )


class _UnexpectedTemporalStart:
    async def observe_worker_builds(
        self, execution: OpenWorkflowExecution
    ) -> tuple[WorkerBuildObservation, ...]:
        raise AssertionError("rejected dispatch reached Worker observation")

    async def start_or_find(self, dispatch: StartDispatch) -> WorkflowStartReceipt:
        raise AssertionError(f"rejected dispatch {dispatch.id} reached Temporal")

    async def describe_close(self, execution: OpenWorkflowExecution) -> WorkflowCloseReceipt | None:
        raise AssertionError(f"unexpected close reconciliation for {execution.task_id}")


class _TimeoutAfterAcceptedStart:
    def __init__(self, delegate: TemporalTaskClient, dispatch_id: UUID | None = None) -> None:
        self._delegate = delegate
        self.fail_once = True
        self._dispatch_id = dispatch_id

    async def start_or_find(self, dispatch: StartDispatch) -> WorkflowStartReceipt:
        receipt = await self._delegate.start_or_find(dispatch)
        if self.fail_once and (self._dispatch_id is None or dispatch.id == self._dispatch_id):
            self.fail_once = False
            raise TimeoutError("simulated HTTP timeout after Temporal accepted start")
        return receipt

    async def describe_close(self, execution: OpenWorkflowExecution) -> WorkflowCloseReceipt | None:
        return await self._delegate.describe_close(execution)

    async def observe_worker_builds(
        self, execution: OpenWorkflowExecution
    ) -> tuple[WorkerBuildObservation, ...]:
        return await self._delegate.observe_worker_builds(execution)


@pytest.fixture
def temporal_test_server_cache() -> str:
    return str(ROOT / ".tools/temporal-test-server")


def _database_urls() -> tuple[str, str]:
    migration_url = os.environ.get("GRIDCREW_TEST_DATABASE_URL")
    application_url = os.environ.get("GRIDCREW_TEST_APP_DATABASE_URL")
    if not migration_url or not application_url:
        pytest.skip("isolated M2 PostgreSQL test URLs are required")
    if not migration_url.rsplit("/", maxsplit=1)[-1].startswith("gridcrew_test"):
        pytest.fail("M2 Task test refuses a non-gridcrew_test database")
    if not application_url.rsplit("/", maxsplit=1)[-1].startswith("gridcrew_test"):
        pytest.fail("M2 Task test requires the gridcrew_test application identity")
    return migration_url, application_url


async def _seed_task_source(engine: AsyncEngine) -> tuple[dict[str, UUID], str]:
    async with engine.begin() as connection:
        ids = await seed_release_dependencies(connection)
        await seed_baseline_role(
            connection,
            tenant_id=ids["tenant"],
            system_id=ids["system"],
            principal_id=ids["owner"],
            role_key="member",
            scope_type="workspace",
            workspace_id=ids["workspace"],
        )
        ids["release"] = uuid4()
        ids["artifact"] = uuid4()
        content = INPUT_BYTES
        checksum = hashlib.sha256(content).hexdigest()
        snapshot = {
            "schema_version": 1,
            "employee_id": str(ids["employee"]),
            "release_version": 1,
            "workflow": {
                "type": BUILTIN_TASK_WORKFLOW,
                "build_id": BUILTIN_TASK_WORKFLOW_BUILD,
                "contract_version": 1,
            },
            "input_schema": BUILTIN_TASK_INPUT_SCHEMA,
            "output_schema": BUILTIN_TASK_OUTPUT_SCHEMA,
            "policy_references": [f"{ids['policy']}:1"],
            "dependency_manifest": {
                "schema_version": 1,
                "skills": [],
                "models": [],
                "tools": [],
                "connectors": [],
                "status": "not_applicable",
            },
            "source_kind": "acceptance_import",
        }
        release_checksum = _digest(snapshot)
        await connection.execute(
            text(
                "INSERT INTO employee_releases "
                "(id, tenant_id, digital_employee_id, release_version, workflow_type, "
                "workflow_build_id, workflow_contract_version, input_schema, output_schema, "
                "dependency_manifest, snapshot, checksum, source_kind, status, imported_by) "
                "VALUES (:release, :tenant, :employee, 1, :workflow_type, :workflow_build, 1, "
                "CAST(:input_schema AS jsonb), CAST(:output_schema AS jsonb), "
                "CAST(:dependencies AS jsonb), CAST(:snapshot AS jsonb), :checksum, "
                "'acceptance_import', 'executable', :owner)"
            ),
            {
                **ids,
                "workflow_type": BUILTIN_TASK_WORKFLOW,
                "workflow_build": BUILTIN_TASK_WORKFLOW_BUILD,
                "input_schema": json.dumps(BUILTIN_TASK_INPUT_SCHEMA),
                "output_schema": json.dumps(BUILTIN_TASK_OUTPUT_SCHEMA),
                "dependencies": json.dumps(snapshot["dependency_manifest"]),
                "snapshot": json.dumps(snapshot),
                "checksum": release_checksum,
            },
        )
        await connection.execute(
            text(
                "INSERT INTO employee_release_policy_references "
                "(tenant_id, employee_release_id, policy_id, policy_version) "
                "VALUES (:tenant, :release, :policy, 1)"
            ),
            ids,
        )
        await connection.execute(
            text(
                "INSERT INTO artifacts "
                "(id, tenant_id, workspace_id, business_key, title, status, version, "
                "created_by, updated_by) VALUES "
                "(:artifact, :tenant, :workspace, :artifact_key, 'Input file', 'active', 1, "
                ":owner, :owner)"
            ),
            {**ids, "artifact_key": f"input-{ids['artifact']}"},
        )
        await connection.execute(
            text(
                "INSERT INTO artifact_versions "
                "(tenant_id, artifact_id, version, object_key, checksum, size_bytes, media_type, "
                "storage_status, scan_status, created_by) VALUES "
                "(:tenant, :artifact, 1, :object_key, :checksum, :size, 'text/plain', "
                "'available', 'clean', :owner)"
            ),
            {
                **ids,
                "object_key": f"test/tenants/{ids['tenant']}/artifacts/{ids['artifact']}/1.txt",
                "checksum": checksum,
                "size": len(content),
            },
        )
        await connection.execute(
            text(
                "UPDATE artifacts SET current_version = 1 "
                "WHERE tenant_id = :tenant AND id = :artifact"
            ),
            ids,
        )
    return ids, checksum


async def _real_oidc_subject(
    migration_engine: AsyncEngine,
    application_engine: AsyncEngine,
    settings: Settings,
    ids: dict[str, UUID],
    *,
    principal_key: str = "owner",
    username: str = "local-member",
    credential_env_name: str = "GRIDCREW_KEYCLOAK_LOCAL_MEMBER_PASSWORD",
) -> AuthorizationSubject:
    keycloak_url = os.environ.get("GRIDCREW_TEST_KEYCLOAK_URL")
    client_secret = os.environ.get("GRIDCREW_OIDC_CLIENT_SECRET")
    password = os.environ.get(credential_env_name)
    if not keycloak_url or not client_secret or not password:
        pytest.skip("real Keycloak OIDC test endpoint and credentials are required")
    issuer = f"{keycloak_url.rstrip('/')}/realms/gridcrew-local"
    oidc_settings = settings.model_copy(
        update={
            "oidc_issuer": issuer,
            "oidc_authorization_endpoint": f"{issuer}/protocol/openid-connect/auth",
            "oidc_token_endpoint": f"{issuer}/protocol/openid-connect/token",
            "oidc_jwks_uri": f"{issuer}/protocol/openid-connect/certs",
            "oidc_client_secret": SecretStr(client_secret),
            "api_public_base_url": "http://127.0.0.1:8000",
        }
    )
    provider = OidcProvider(oidc_settings)
    nonce = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    try:
        authorization_url = provider.authorization_url(
            state=secrets.token_urlsafe(32), nonce=nonce, verifier=verifier
        )
        async with httpx2.AsyncClient(
            timeout=10, follow_redirects=False, trust_env=False
        ) as client:
            login_page = await client.get(authorization_url)
            login_page.raise_for_status()
            parser = LoginFormParser()
            parser.feed(login_page.text)
            assert parser.action is not None
            cookie_header = "; ".join(
                f"{cookie.name}={cookie.value}" for cookie in client.cookies.jar
            )
            login = await client.post(
                urljoin(str(login_page.url), parser.action),
                data={
                    "username": username,
                    "password": password,
                    "credentialId": "",
                },
                headers={"Cookie": cookie_header},
            )
            assert login.status_code in {302, 303}
            code = parse_qs(urlparse(login.headers["location"]).query)["code"][0]
        id_token = await provider.exchange_code(
            code=code,
            verifier=verifier,
            redirect_uri=oidc_settings.oidc_redirect_uri,
        )
        claims = await provider.verify_id_token(id_token, nonce=nonce)
    finally:
        await provider.close()
    subject = str(claims["sub"])
    async with migration_engine.begin() as connection:
        await connection.execute(
            text(
                "INSERT INTO external_identities (id, issuer, subject, principal_id) "
                "VALUES (:id, :issuer, :subject, :principal) "
                "ON CONFLICT (issuer, subject) DO UPDATE "
                "SET principal_id = EXCLUDED.principal_id"
            ),
            {
                "id": uuid4(),
                "issuer": issuer,
                "subject": subject,
                "principal": ids[principal_key],
            },
        )
    authentication = AuthenticationStore.from_engine(application_engine)
    identity = await authentication.resolve_human_identity(
        issuer=issuer,
        subject=subject,
        now=datetime.now(UTC),
    )
    assert identity is not None
    assert identity.principal_id == ids[principal_key]
    assert identity.selected_tenant_id == ids["tenant"]
    session_token = secrets.token_urlsafe(32)
    csrf_token = secrets.token_urlsafe(32)
    session_hash = hashlib.sha256(session_token.encode()).digest()
    now = datetime.now(UTC)
    await authentication.create_browser_session(
        session_hash=session_hash,
        identity=identity,
        csrf_hash=hashlib.sha256(csrf_token.encode()).digest(),
        idle_expires_at=now + timedelta(minutes=30),
        absolute_expires_at=now + timedelta(hours=1),
        now=now,
    )
    authenticated = await authentication.authenticate_browser_session(
        session_hash=session_hash,
        now=now,
        next_idle_expires_at=now + timedelta(minutes=30),
    )
    assert authenticated is not None
    assert authenticated.principal_id == ids[principal_key]
    assert authenticated.selected_tenant_id == ids["tenant"]
    return AuthorizationSubject(
        principal_id=authenticated.principal_id,
        actor_type=ActorType.HUMAN,
        authentication_method=AuthenticationMethod.BROWSER_SESSION,
        tenant_id=authenticated.selected_tenant_id,
        source_fingerprint=f"oidc:{issuer}:{subject}",
        correlation_id="m2-s2-real-oidc-chain",
        trace_id="f" * 32,
    )


@pytest.mark.integration
async def test_task_start_fact_is_atomic_idempotent_and_tenant_scoped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    migration_url, application_url = _database_urls()
    monkeypatch.setenv("GRIDCREW_DATABASE_URL", migration_url)
    await asyncio.to_thread(command.upgrade, Config(ROOT / "migrations/alembic.ini"), "head")
    migration_engine = create_async_engine(migration_url)
    application_engine = create_async_engine(application_url)
    try:
        ids, checksum = await _seed_task_source(migration_engine)
        store = SqlTaskStore.from_engine(application_engine)
        source = await store.resolve_creation_source(
            tenant_id=ids["tenant"],
            workspace_id=ids["workspace"],
            employee_release_id=ids["release"],
            artifact_id=ids["artifact"],
            artifact_version=1,
        )
        assert source is not None
        assert source.artifact_checksum == checksum
        assert (
            await store.resolve_creation_source(
                tenant_id=ids["other_tenant"],
                workspace_id=ids["workspace"],
                employee_release_id=ids["release"],
                artifact_id=ids["artifact"],
                artifact_version=1,
            )
            is None
        )
        context = ActorContext(
            principal_id=ids["owner"],
            actor_type=ActorType.HUMAN,
            authentication_method=AuthenticationMethod.BROWSER_SESSION,
            tenant_id=ids["tenant"],
            membership_id=ids["owner_membership"],
            correlation_id="m2-task-integration",
            trace_id="a" * 32,
        )
        manifest: dict[str, object] = {
            "schema_version": 1,
            "artifact": {
                "id": str(ids["artifact"]),
                "version": 1,
                "expected_checksum": checksum,
                "size_bytes": len(INPUT_BYTES),
                "media_type": "text/plain",
            },
            "require_approval": False,
        }
        metadata = MutationMetadata(
            action="task:create",
            idempotency_key=f"m2-task-{ids['release']}",
            request_digest="d" * 64,
            policy_versions=(f"{ids['policy']}:1",),
            reason="M2 Task integration",
        )
        business_key = f"verify-{uuid4().hex}"

        created = await store.create_task(
            context=context,
            source=source,
            business_key=business_key,
            goal="Inspect the uploaded file",
            risk_level="low",
            input_manifest=manifest,
            input_digest=_digest(manifest),
            metadata=metadata,
        )
        replayed = await store.create_task(
            context=context,
            source=source,
            business_key=business_key,
            goal="Inspect the uploaded file",
            risk_level="low",
            input_manifest=manifest,
            input_digest=_digest(manifest),
            metadata=metadata,
        )
        assert replayed.id == created.id
        assert replayed.dispatch_id == created.dispatch_id
        assert created.dispatch_status == "pending"
        assert created.execution is None
        with pytest.raises(IdempotencyConflict):
            await store.create_task(
                context=context,
                source=source,
                business_key=business_key,
                goal="Inspect the uploaded file",
                risk_level="low",
                input_manifest=manifest,
                input_digest=_digest(manifest),
                metadata=MutationMetadata(
                    action="task:create",
                    idempotency_key=metadata.idempotency_key,
                    request_digest="e" * 64,
                    policy_versions=metadata.policy_versions,
                ),
            )
        with pytest.raises(ResourceConflict):
            await store.create_task(
                context=context,
                source=source,
                business_key=business_key,
                goal="A second logical task must not be committed",
                risk_level="low",
                input_manifest=manifest,
                input_digest=_digest(manifest),
                metadata=MutationMetadata(
                    action="task:create",
                    idempotency_key=f"another-{uuid4()}",
                    request_digest="f" * 64,
                    policy_versions=metadata.policy_versions,
                ),
            )
        assert await store.get_task(ids["other_tenant"], created.id) is None
        assert await store.get_execution(ids["other_tenant"], created.id) is None
        async with migration_engine.connect() as connection:
            counts = (
                await connection.execute(
                    text(
                        "SELECT (SELECT count(*) FROM tasks WHERE id = :task), "
                        "(SELECT count(*) FROM task_input_artifacts WHERE task_id = :task), "
                        "(SELECT count(*) FROM temporal_dispatch_records WHERE target_id = :task), "
                        "(SELECT count(*) FROM audit_events WHERE object_type = 'task' "
                        "AND object_id = :task), "
                        "(SELECT count(*) FROM outbox_events WHERE aggregate_type = 'task' "
                        "AND aggregate_id = :task), "
                        "(SELECT count(*) FROM workflow_execution_chains WHERE task_id = :task), "
                        "(SELECT count(*) FROM tasks WHERE tenant_id = :tenant "
                        "AND business_key = :business_key)"
                    ),
                    {
                        "task": created.id,
                        "tenant": ids["tenant"],
                        "business_key": business_key,
                    },
                )
            ).one()
        assert tuple(counts) == (1, 1, 1, 1, 1, 0, 1)
        async with application_engine.begin() as connection:
            await connection.execute(
                text(
                    "UPDATE temporal_dispatch_records SET status = 'rejected', "
                    "last_error_code = 'integration_fixture_complete' WHERE id = :dispatch"
                ),
                {"dispatch": created.dispatch_id},
            )
    finally:
        await application_engine.dispose()
        await migration_engine.dispose()


@pytest.mark.integration
@pytest.mark.parametrize(
    ("rejection_kind", "expected_code"),
    [
        ("authorization_revoked", "authorization_revoked"),
        ("production_import", "acceptance_release_production_forbidden"),
    ],
)
async def test_dispatch_rechecks_authorization_and_environment_before_temporal_start(
    monkeypatch: pytest.MonkeyPatch,
    rejection_kind: str,
    expected_code: str,
) -> None:
    migration_url, application_url = _database_urls()
    monkeypatch.setenv("GRIDCREW_DATABASE_URL", migration_url)
    await asyncio.to_thread(command.upgrade, Config(ROOT / "migrations/alembic.ini"), "head")
    migration_engine = create_async_engine(migration_url)
    application_engine = create_async_engine(application_url)
    try:
        ids, checksum = await _seed_task_source(migration_engine)
        authorization = AuthorizationService(
            SqlAuthorizationReader.from_engine(application_engine),
            SqlSecurityAuditWriter.from_engine(application_engine),
        )
        subject = AuthorizationSubject(
            principal_id=ids["owner"],
            actor_type=ActorType.HUMAN,
            authentication_method=AuthenticationMethod.BROWSER_SESSION,
            tenant_id=ids["tenant"],
            source_fingerprint="m2-s2-dispatch-guard",
            correlation_id="m2-s2-dispatch-guard",
            trace_id="b" * 32,
        )
        service = TaskService(
            authorization, SqlTaskStore.from_engine(application_engine), environment="test"
        )
        business_key = f"guard-{uuid4().hex}"
        idempotency_key = f"guard-{uuid4().hex}"

        async def create(creation_service: TaskService) -> TaskRecord:
            return await creation_service.create_task(
                subject,
                business_key=business_key,
                workspace_id=ids["workspace"],
                employee_release_id=ids["release"],
                goal="Check dispatch guard",
                risk_level="low",
                artifact_id=ids["artifact"],
                artifact_version=1,
                expected_checksum=checksum,
                require_approval=False,
                reason="S2 dispatch guard",
                idempotency_key=idempotency_key,
            )

        if rejection_kind == "production_import":
            with pytest.raises(AuthorizationDenied):
                await create(
                    TaskService(
                        authorization,
                        SqlTaskStore.from_engine(application_engine),
                        environment="production",
                    )
                )
        created = await create(service)
        if rejection_kind == "authorization_revoked":
            async with migration_engine.begin() as connection:
                await connection.execute(
                    text(
                        "UPDATE role_assignments SET status = 'disabled', version = version + 1 "
                        "WHERE tenant_id = :tenant AND principal_id = :principal "
                        "AND workspace_id = :workspace"
                    ),
                    {
                        "tenant": ids["tenant"],
                        "principal": ids["owner"],
                        "workspace": ids["workspace"],
                    },
                )
        dispatcher = TemporalDispatchService(
            authorization,
            SqlTemporalDispatchStore.from_engine(application_engine),
            _UnexpectedTemporalStart(),
            environment=("production" if rejection_kind == "production_import" else "test"),
        )
        result = await dispatcher.run_once(f"m2-s2-{rejection_kind}")
        assert result.rejected >= 1
        async with migration_engine.connect() as connection:
            row = (
                await connection.execute(
                    text(
                        "SELECT d.status, d.last_error_code, "
                        "(SELECT count(*) FROM workflow_execution_chains WHERE task_id = :task), "
                        "(SELECT count(*) FROM audit_events WHERE object_type = 'task' "
                        "AND object_id = :task AND action = 'task:dispatch' "
                        "AND result = 'denied') "
                        "FROM temporal_dispatch_records d WHERE d.id = :dispatch"
                    ),
                    {"task": created.id, "dispatch": created.dispatch_id},
                )
            ).one()
        assert tuple(row) == ("rejected", expected_code, 0, 1)
    finally:
        await application_engine.dispose()
        await migration_engine.dispose()


@pytest.mark.integration
@pytest.mark.parametrize(
    ("failure_mode", "use_oidc"),
    [
        ("none", False),
        ("ack_loss", False),
        ("http_timeout", False),
        ("concurrent", False),
        ("none", True),
    ],
)
async def test_real_artifact_bytes_temporal_history_and_closed_fact_agree(
    monkeypatch: pytest.MonkeyPatch,
    temporal_test_server_cache: str,
    failure_mode: str,
    use_oidc: bool,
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
        s3_bucket="gridcrew-m2-s2-test",
    )
    object_store = S3ObjectStore(settings)
    await asyncio.to_thread(object_store.ensure_bucket)
    try:
        ids, checksum = await _seed_task_source(migration_engine)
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
        tasks = TaskService(
            authorization,
            SqlTaskStore.from_engine(application_engine),
            environment="test",
        )
        subject = AuthorizationSubject(
            principal_id=ids["owner"],
            actor_type=ActorType.HUMAN,
            authentication_method=AuthenticationMethod.BROWSER_SESSION,
            tenant_id=ids["tenant"],
            source_fingerprint="m2-s2-test",
            correlation_id="m2-s2-real-chain",
            trace_id="f" * 32,
        )
        if use_oidc:
            subject = await _real_oidc_subject(migration_engine, application_engine, settings, ids)
        business_key = f"verify-{uuid4().hex}"
        idempotency_key = f"m2-s2-real-{uuid4().hex}"
        created = await tasks.create_task(
            subject,
            business_key=business_key,
            workspace_id=ids["workspace"],
            employee_release_id=ids["release"],
            goal="Inspect the real input file",
            risk_level="low",
            artifact_id=ids["artifact"],
            artifact_version=1,
            expected_checksum=checksum,
            require_approval=False,
            reason="M2 S2 integration",
            idempotency_key=idempotency_key,
        )
        assert created.dispatch_status == "pending"
        assert created.execution is None
        replay = await tasks.create_task(
            subject,
            business_key=business_key,
            workspace_id=ids["workspace"],
            employee_release_id=ids["release"],
            goal="Inspect the real input file",
            risk_level="low",
            artifact_id=ids["artifact"],
            artifact_version=1,
            expected_checksum=checksum,
            require_approval=False,
            reason="M2 S2 integration",
            idempotency_key=idempotency_key,
        )
        assert replay.id == created.id
        assert replay.dispatch_id == created.dispatch_id
        other_tenant_subject = AuthorizationSubject(
            principal_id=ids["owner"],
            actor_type=ActorType.HUMAN,
            authentication_method=AuthenticationMethod.BROWSER_SESSION,
            tenant_id=ids["other_tenant"],
            source_fingerprint="m2-s2-cross-tenant",
            correlation_id="m2-s2-cross-tenant",
            trace_id="e" * 32,
        )
        with pytest.raises(ResourceNotFound):
            await tasks.get_task(other_tenant_subject, created.id)
        with pytest.raises(ResourceNotFound):
            await tasks.get_execution(other_tenant_subject, created.id)
        async with await WorkflowEnvironment.start_time_skipping(
            data_converter=DATA_CONVERTER,
            download_dest_dir=temporal_test_server_cache,
        ) as environment:
            activity_store = SqlTaskActivityStore.from_engine(application_engine)
            control_activities = TaskControlActivities(
                activity_store, SqlTaskCompensationStore.from_engine(application_engine)
            )
            artifact_activities = ArtifactActivities(
                object_store,
                "gridcrew-m2-s2-test",
                activity_store,
                environment="test",
            )
            async with AsyncExitStack() as stack:
                await stack.enter_async_context(
                    Worker(
                        environment.client,
                        task_queue=TASK_WORKFLOW_TASK_QUEUE,
                        workflows=[DigitalEmployeeTaskWorkflow],
                    )
                )
                await stack.enter_async_context(
                    Worker(
                        environment.client,
                        task_queue=TASK_CONTROL_TASK_QUEUE,
                        activities=[
                            control_activities.prepare_task,
                            control_activities.record_result,
                            control_activities.compensate_result,
                            control_activities.mark_compensation_pending,
                        ],
                    )
                )
                await stack.enter_async_context(
                    Worker(
                        environment.client,
                        task_queue=TASK_ARTIFACT_TASK_QUEUE,
                        activities=[artifact_activities.inspect_task_artifact],
                    )
                )
                dispatch_store: SqlTemporalDispatchStore = (
                    _LostStartAcknowledgement.from_engine(application_engine)
                    if failure_mode == "ack_loss"
                    else SqlTemporalDispatchStore.from_engine(application_engine)
                )
                temporal_client = TemporalTaskClient(environment.client)
                if isinstance(dispatch_store, _LostStartAcknowledgement):
                    dispatch_store.fail_dispatch_id = created.dispatch_id
                dispatcher = TemporalDispatchService(
                    authorization,
                    dispatch_store,
                    (
                        _TimeoutAfterAcceptedStart(temporal_client, created.dispatch_id)
                        if failure_mode == "http_timeout"
                        else temporal_client
                    ),
                    environment="test",
                )
                with environment.auto_time_skipping_disabled():
                    if failure_mode == "concurrent":
                        outcomes = await asyncio.gather(
                            dispatcher.run_once("m2-s2-concurrent-a"),
                            dispatcher.run_once("m2-s2-concurrent-b"),
                        )
                        assert sum(outcome.acknowledged for outcome in outcomes) >= 1
                    else:
                        dispatch_result = await dispatcher.run_once("m2-s2-integration")
                        assert dispatch_result.claimed >= 1
                    if failure_mode in {"ack_loss", "http_timeout"}:
                        if failure_mode == "ack_loss":
                            assert dispatch_result.retried >= 1
                        else:
                            assert dispatch_result.outcome_unknown >= 1
                        async with application_engine.begin() as connection:
                            await connection.execute(
                                text(
                                    "UPDATE temporal_dispatch_records SET available_at = :now "
                                    "WHERE id = :dispatch AND "
                                    "status IN ('pending', 'outcome_unknown')"
                                ),
                                {"now": datetime.now(UTC), "dispatch": created.dispatch_id},
                            )
                        retry_result = await dispatcher.run_once("m2-s2-integration-retry")
                        assert retry_result.acknowledged >= 1
                    elif failure_mode == "none":
                        assert dispatch_result.acknowledged >= 1
                    workflow_id = task_workflow_id(ids["tenant"], created.id)
                    handle = environment.client.get_workflow_handle(
                        workflow_id, result_type=TaskWorkflowResult
                    )
                    result = await asyncio.wait_for(handle.result(), timeout=30)
                    history = await handle.fetch_history()
                    closed = await dispatcher.reconcile_closed()
                assert closed == 1
                assert result.task_id == created.id
                assert result.source_checksum == checksum
                assert result.workflow_id == workflow_id
                assert history.events[-1].event_type == EventType.Value(
                    "EVENT_TYPE_WORKFLOW_EXECUTION_COMPLETED"
                )
                assert (
                    sum(
                        event.event_type == EventType.Value("EVENT_TYPE_WORKFLOW_EXECUTION_STARTED")
                        for event in history.events
                    )
                    == 1
                )
                await Replayer(
                    workflows=[DigitalEmployeeTaskWorkflow],
                    data_converter=DATA_CONVERTER,
                ).replay_workflow(history)
        task = await tasks.get_task(subject, created.id)
        execution = await tasks.get_execution(subject, created.id)
        assert task.dispatch_status == "acknowledged"
        assert task.execution is not None
        assert task.execution.state == "completed"
        assert task.execution.source == "temporal_history"
        assert execution.current_run_id == result.run_id
        assert execution.runs[0].close_status == "completed"
        async with migration_engine.connect() as connection:
            operation_and_deliverable_counts = (
                await connection.execute(
                    text(
                        "SELECT (SELECT count(*) FROM activity_operations "
                        "WHERE tenant_id = :tenant AND task_id = :task), "
                        "(SELECT count(*) FROM task_deliverables "
                        "WHERE tenant_id = :tenant AND task_id = :task), "
                        "(SELECT count(*) FROM workflow_execution_runs "
                        "WHERE tenant_id = :tenant AND task_id = :task), "
                        "(SELECT count(*) FROM audit_events "
                        "WHERE tenant_id = :tenant AND object_id = :task "
                        "AND action = 'task:deliver_result'), "
                        "(SELECT count(*) FROM outbox_events "
                        "WHERE tenant_id = :tenant AND aggregate_id = :task "
                        "AND event_type = 'gridcrew.task.result_delivered.v1')"
                    ),
                    {"tenant": ids["tenant"], "task": created.id},
                )
            ).one()
        assert tuple(operation_and_deliverable_counts) == (1, 1, 1, 1, 1)
        assert len(task.deliverables) == 1
        deliverable = task.deliverables[0]
        assert deliverable.artifact_id == result.output_artifact_id
        assert deliverable.evidence_id == result.evidence_id
        assert deliverable.checksum == result.output_checksum
        artifact_service = ArtifactService(
            authorization,
            SqlArtifactStore.from_engine(application_engine),
            object_store,
            environment="test",
            max_upload_bytes=settings.artifact_max_upload_bytes,
        )
        downloaded = await artifact_service.download(subject, deliverable.artifact_id, 1)
        with pytest.raises(ResourceNotFound):
            await artifact_service.download(other_tenant_subject, deliverable.artifact_id, 1)
        with pytest.raises(ResourceNotFound):
            await artifact_service.get_evidence(other_tenant_subject, deliverable.evidence_id)
        assert hashlib.sha256(downloaded.content).hexdigest() == result.output_checksum
        output = json.loads(downloaded.content)
        assert output == {
            "source_checksum": checksum,
            "byte_count": len(INPUT_BYTES),
            "content_summary": {
                "kind": "text",
                "character_count": len(INPUT_BYTES.decode()),
                "line_count": 2,
                "word_count": 4,
            },
        }
    finally:
        await application_engine.dispose()
        await migration_engine.dispose()


def _digest(value: dict[str, object]) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=True, separators=(",", ":"), sort_keys=True).encode()
    ).hexdigest()
