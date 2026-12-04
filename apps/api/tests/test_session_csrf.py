from __future__ import annotations

import hashlib
from collections.abc import Sequence
from datetime import datetime
from typing import Any, cast
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from gridcrew_api import create_app
from gridcrew_api.authentication import AuthenticationRuntime, AuthenticationService, OidcProvider
from gridcrew_api.document_sources import DocumentSourceService
from gridcrew_api.errors import GridCrewError
from gridcrew_api.execution_inspector import WorkflowQueryObservation
from gridcrew_api.privacy_http_inventory import route_inventory
from gridcrew_application import (
    AccessControlService,
    ArtifactService,
    AuditService,
    AuthorizationDenied,
    AuthorizationService,
    ExecutionFactService,
    IdentityService,
    PlatformService,
    ScheduleRecord,
    ScheduleService,
    TaskCommandService,
    TaskService,
    WorkflowExecutionRecord,
    WorkforceService,
)
from gridcrew_application.authorization_capture import observe_authorizations
from gridcrew_application.connector_environments import ConnectorEnvironmentService
from gridcrew_application.employee_assembly import AssemblyDraftService
from gridcrew_application.evaluation_candidate_plans import CandidateEvaluationPlanService
from gridcrew_application.evaluation_datasets import EvaluationDatasetService
from gridcrew_application.evaluation_queries import (
    EvaluationQueryService,
    EvaluationSourceReadUnavailable,
)
from gridcrew_application.evaluation_run_queries import EvaluationRunQueryService
from gridcrew_application.evaluation_runs import EvaluationCaseInputRegistrar
from gridcrew_application.evaluation_suites import EvaluationSuiteService
from gridcrew_application.knowledge import KnowledgeService
from gridcrew_application.model_budget_enrollment import ModelBudgetEnrollmentService
from gridcrew_application.model_call_queries import TaskModelCallService
from gridcrew_application.position_blueprints import PlatformPositionService
from gridcrew_application.prior_fault_observations import PriorFaultObservationService
from gridcrew_application.registry import RegistryService
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_application.source_intents import SourceIntentService
from gridcrew_application.source_registrations import SourceRegistrationService
from gridcrew_config import Environment, Settings
from gridcrew_contracts import DependencyStatus, ScheduleSyncView, SmokeRequest, SmokeWorkflowResult
from gridcrew_observability import (
    ObservabilityRuntime,
    PrometheusSample,
    create_noop_observability,
)
from gridcrew_observability.privacy_http import PrivacyHTTP
from gridcrew_persistence import (
    AccessibleTenant,
    AuthenticatedIdentity,
    AuthenticationStore,
    StoredLoginTransaction,
)
from gridcrew_tool_gateway.document_connector import ReadOnlyDocumentGateway
from pydantic import SecretStr


def digest(value: str) -> bytes:
    return hashlib.sha256(value.encode()).digest()


class StubProvider:
    def __init__(self) -> None:
        self.nonce = ""
        self.verifier = ""

    def authorization_url(self, *, state: str, nonce: str, verifier: str) -> str:
        self.nonce = nonce
        self.verifier = verifier
        return f"https://identity.invalid/auth?state={state}&code_challenge=derived"

    async def exchange_code(self, *, code: str, verifier: str, redirect_uri: str) -> str:
        assert code == "authorization-code"
        assert verifier == self.verifier
        assert redirect_uri.endswith("/auth/callback")
        return "signed-id-token"

    async def verify_id_token(self, token: str, *, nonce: str) -> dict[str, Any]:
        assert token == "signed-id-token"  # noqa: S105 -- synthetic token fixture
        assert nonce == self.nonce
        return {"sub": "external-human"}

    async def close(self) -> None:
        pass


class StubStore:
    def __init__(self, identity: AuthenticatedIdentity) -> None:
        self.identity = identity
        self.login: dict[str, Any] | None = None
        self.login_consumed = False
        self.session_hash: bytes | None = None
        self.csrf_hash: bytes | None = None
        self.revoked = False

    async def create_login_transaction(self, **values: Any) -> None:
        self.login = values

    async def consume_login_transaction(
        self, *, state_hash: bytes, browser_binding_hash: bytes, now: datetime
    ) -> StoredLoginTransaction | None:
        del now
        if self.login is None or self.login_consumed:
            return None
        if state_hash != self.login["state_hash"]:
            return None
        if browser_binding_hash != self.login["browser_binding_hash"]:
            return None
        self.login_consumed = True
        return StoredLoginTransaction(
            nonce=self.login["nonce"],
            pkce_verifier=self.login["pkce_verifier"],
            redirect_uri=self.login["redirect_uri"],
        )

    async def resolve_human_identity(self, **_: Any) -> AuthenticatedIdentity:
        return self.identity

    async def create_browser_session(self, **values: Any) -> None:
        self.session_hash = values["session_hash"]
        self.csrf_hash = values["csrf_hash"]
        self.revoked = False

    async def authenticate_browser_session(
        self, *, session_hash: bytes, **_: Any
    ) -> AuthenticatedIdentity | None:
        if self.revoked or session_hash != self.session_hash:
            return None
        return AuthenticatedIdentity(
            principal_id=self.identity.principal_id,
            actor_type=self.identity.actor_type,
            display_name=self.identity.display_name,
            selected_tenant_id=self.identity.selected_tenant_id,
            tenants=self.identity.tenants,
            csrf_hash=self.csrf_hash,
        )

    async def rotate_csrf(self, *, session_hash: bytes, csrf_hash: bytes, **_: Any) -> bool:
        if self.revoked or session_hash != self.session_hash:
            return False
        self.csrf_hash = csrf_hash
        return True

    async def select_tenant(self, *, session_hash: bytes, tenant_id: object, **_: Any) -> bool:
        if self.revoked or session_hash != self.session_hash:
            return False
        allowed = {tenant.tenant_id for tenant in self.identity.tenants}
        if tenant_id not in allowed:
            return False
        self.identity = AuthenticatedIdentity(
            principal_id=self.identity.principal_id,
            actor_type=self.identity.actor_type,
            display_name=self.identity.display_name,
            selected_tenant_id=cast(Any, tenant_id),
            tenants=self.identity.tenants,
        )
        return True

    async def revoke_session(self, *, session_hash: bytes, **_: Any) -> bool:
        if session_hash != self.session_hash or self.revoked:
            return False
        self.revoked = True
        return True


def api_settings() -> Settings:
    return Settings(
        env=Environment.TEST,
        database_url=SecretStr("postgresql+asyncpg://gridcrew:test@localhost/gridcrew_test"),
        s3_access_key=SecretStr("access"),
        s3_secret_key=SecretStr("secret"),
        oidc_client_secret=SecretStr("client-secret"),
    )


def identity() -> AuthenticatedIdentity:
    tenant = AccessibleTenant(tenant_id=uuid4(), business_key="tenant-a", name="Tenant A")
    return AuthenticatedIdentity(
        principal_id=uuid4(),
        actor_type="human",
        display_name="Local Admin",
        selected_tenant_id=tenant.tenant_id,
        tenants=(tenant,),
    )


async def test_login_state_binding_and_pkce_are_one_time() -> None:
    store = StubStore(identity())
    provider = StubProvider()
    service = AuthenticationService(
        api_settings(),
        cast(AuthenticationStore, store),
        cast(OidcProvider, provider),
    )

    start = await service.begin_login()
    query = parse_qs(urlparse(start.authorization_url).query)
    state = query["state"][0]
    assert provider.verifier not in start.authorization_url
    assert store.login is not None
    assert store.login["state_hash"] == digest(state)
    assert store.login["browser_binding_hash"] == digest(start.browser_binding)

    session = await service.complete_login(
        code="authorization-code",
        state=state,
        browser_binding=start.browser_binding,
    )
    assert session.identity.principal_id == store.identity.principal_id
    assert store.session_hash == digest(session.session_token)
    assert store.csrf_hash == digest(session.csrf_token)

    with pytest.raises(GridCrewError) as replay:
        await service.complete_login(
            code="authorization-code",
            state=state,
            browser_binding=start.browser_binding,
        )
    assert replay.value.code == "GC-AUTH-LOGIN-TRANSACTION"


async def test_wrong_browser_binding_is_denied_and_consumes_nothing() -> None:
    store = StubStore(identity())
    service = AuthenticationService(
        api_settings(),
        cast(AuthenticationStore, store),
        cast(OidcProvider, StubProvider()),
    )
    start = await service.begin_login()
    state = parse_qs(urlparse(start.authorization_url).query)["state"][0]

    with pytest.raises(GridCrewError) as error:
        await service.complete_login(
            code="authorization-code", state=state, browser_binding="wrong-browser"
        )

    assert error.value.status_code == 401
    assert store.login_consumed is False


class ApiRuntimeStub:
    async def evaluation_read_queries(self) -> EvaluationQueryService:
        raise EvaluationSourceReadUnavailable(
            "Explicit session test runtime has no original evaluation sources"
        )

    def __init__(self, authentication: AuthenticationService) -> None:
        self.authentication = cast(AuthenticationRuntime, authentication)
        self.authorization = cast(AuthorizationService, object())
        self.access_control = cast(AccessControlService, object())
        self.audit = cast(AuditService, object())
        self.artifacts = cast(ArtifactService, object())
        self.execution = cast(ExecutionFactService, object())
        self.tasks = cast(TaskService, object())
        self.schedules = cast(ScheduleService, object())
        self.task_commands = cast(TaskCommandService, object())
        self.identity = cast(IdentityService, object())
        self.platform = cast(PlatformService, object())
        self.workforce = cast(WorkforceService, object())
        self.registry = cast(RegistryService, object())
        self.assembly_drafts = cast(AssemblyDraftService, object())
        self.knowledge = cast(KnowledgeService, object())
        self.connector_environments = cast(ConnectorEnvironmentService, object())
        self.document_source_gateway = cast(ReadOnlyDocumentGateway, object())
        self.document_sources = cast("DocumentSourceService", object())
        self.prior_fault_observations = cast(PriorFaultObservationService, object())
        self.source_registrations = cast(SourceRegistrationService, object())
        self.source_intents = cast(SourceIntentService, object())
        self.evaluation_datasets = cast(EvaluationDatasetService, object())
        self.evaluation_case_inputs = cast(EvaluationCaseInputRegistrar, object())
        self.evaluation_run_queries = cast(EvaluationRunQueryService, object())
        self.model_budget_enrollment = cast(ModelBudgetEnrollmentService, object())
        self.evaluation_suites = cast(EvaluationSuiteService, object())
        self.evaluation_candidate_plans = cast(CandidateEvaluationPlanService, object())
        self.model_calls = cast(TaskModelCallService, object())
        self.runtime_policies = cast(RuntimePolicyService, object())
        self.position_blueprints = cast(PlatformPositionService, object())
        self.observability = cast(ObservabilityRuntime, create_noop_observability())

    async def dependencies(self) -> Sequence[DependencyStatus]:
        return []

    async def inspect_schedule(self, record: ScheduleRecord) -> ScheduleSyncView:
        del record
        raise AssertionError("not used")

    async def inspect_execution(self, record: WorkflowExecutionRecord) -> WorkflowQueryObservation:
        del record
        raise AssertionError("not used")

    async def execute_smoke(
        self, request: SmokeRequest, *, correlation_id: str, trace_id: str
    ) -> SmokeWorkflowResult:
        raise AssertionError("not used")

    async def query_observability_metrics(self) -> tuple[PrometheusSample, ...]:
        raise AssertionError("not used")

    async def close(self) -> None:
        pass


def test_me_csrf_tenant_selection_logout_and_replay() -> None:
    current_identity = identity()
    store = StubStore(current_identity)
    store.session_hash = digest("browser-session")
    store.csrf_hash = digest("initial-csrf")
    service = AuthenticationService(
        api_settings(),
        cast(AuthenticationStore, store),
        cast(OidcProvider, StubProvider()),
    )
    runtime = ApiRuntimeStub(service)

    app = create_app(api_settings(), runtime_override=runtime)
    records: list[tuple[str, dict[str, Any], bytes]] = []
    capture = PrivacyHTTP(
        app,
        lambda kind, row, raw: records.append((kind, row, raw)),
        observe_authorizations,
        inventory_reader=route_inventory,
        epoch=str(uuid4()),
        source_checksum="1" * 64,
        descriptor_checksum="2" * 64,
        enabled=True,
    )
    with TestClient(cast(Any, capture)) as client:
        capture.open_window(str(uuid4()), "3" * 64, "4" * 64)
        client.cookies.set(api_settings().session_cookie_name, "browser-session")
        me = client.get("/api/v1/me")
        assert me.status_code == 200
        csrf = me.json()["csrf_token"]
        assert me.headers["Cache-Control"] == "no-store"

        missing_csrf = client.put(
            "/api/v1/me/selected-tenant",
            json={"tenant_id": str(current_identity.selected_tenant_id)},
            headers={"Origin": "http://127.0.0.1:5173"},
        )
        assert missing_csrf.status_code == 403
        assert missing_csrf.json()["error"]["code"] == "GC-AUTH-CSRF"

        selected = client.put(
            "/api/v1/me/selected-tenant",
            json={"tenant_id": str(current_identity.selected_tenant_id)},
            headers={"X-CSRF-Token": csrf, "Origin": "http://127.0.0.1:5173"},
        )
        assert selected.status_code == 200
        rotated_csrf = selected.json()["csrf_token"]
        assert rotated_csrf != csrf

        logout = client.post(
            "/auth/logout",
            headers={
                "X-CSRF-Token": rotated_csrf,
                "Origin": "http://127.0.0.1:5173",
            },
        )
        assert logout.status_code == 200
        client.cookies.set(api_settings().session_cookie_name, "browser-session")
        replay = client.post(
            "/auth/logout",
            headers={
                "X-CSRF-Token": rotated_csrf,
                "Origin": "http://127.0.0.1:5173",
            },
        )
        assert replay.status_code == 401
        summary = capture.close_window()
    successful = [
        row
        for row in summary["exchanges"]
        if row["status"] == 200 and row["route"]["path"].startswith("/api/v1/me")
    ]
    assert len(successful) == 2
    assert all(
        row["route"]["returns_csrf_token"] is True and row["archived_bytes"] == 0
        for row in successful
    )
    assert not any(kind == "http_response_chunk" for kind, _, _ in records)
    assert all(value not in repr(records) for value in (csrf, rotated_csrf))


def test_cross_origin_cookie_mutation_is_rejected_before_csrf_validation() -> None:
    current_identity = identity()
    store = StubStore(current_identity)
    store.session_hash = digest("browser-session")
    store.csrf_hash = digest("valid-csrf")
    service = AuthenticationService(
        api_settings(),
        cast(AuthenticationStore, store),
        cast(OidcProvider, StubProvider()),
    )
    with TestClient(create_app(api_settings(), runtime_override=ApiRuntimeStub(service))) as client:
        client.cookies.set(api_settings().session_cookie_name, "browser-session")
        response = client.post(
            "/auth/logout",
            headers={"X-CSRF-Token": "valid-csrf", "Origin": "https://attacker.invalid"},
        )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "GC-AUTH-CSRF-ORIGIN"
    assert store.revoked is False


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/connector-document-reads",
        "/api/v1/connector-source-registrations",
        "/api/v1/connector-source-intents",
        "/api/v1/evaluation-datasets",
        "/api/v1/model-budget-pools/m3-acceptance-v1/enrollments",
        "/api/v1/evaluation-datasets/11111111-1111-4111-8111-111111111111/versions/1/case-input-registrations",
        "/api/v1/evaluation-suites",
        "/api/v1/employee-releases/00000000-0000-0000-0000-000000000001/evaluation-previews",
        "/api/v1/employee-releases/00000000-0000-0000-0000-000000000001/evaluation-runs",
    ],
)
def test_document_source_mutation_requires_cookie_csrf_origin_and_authentication(path: str) -> None:
    current_identity = identity()
    store = StubStore(current_identity)
    store.session_hash = digest("browser-session")
    store.csrf_hash = digest("valid-csrf")
    service = AuthenticationService(
        api_settings(), cast(AuthenticationStore, store), cast(OidcProvider, StubProvider())
    )
    with TestClient(create_app(api_settings(), runtime_override=ApiRuntimeStub(service))) as client:
        client.cookies.set(api_settings().session_cookie_name, "browser-session")
        missing = client.post(path, json={}, headers={"Origin": "http://127.0.0.1:5173"})
        assert missing.status_code == 403 and missing.json()["error"]["code"] == "GC-AUTH-CSRF"
        foreign = client.post(
            path,
            json={},
            headers={"Origin": "https://outside.invalid", "X-CSRF-Token": "valid-csrf"},
        )
        assert (
            foreign.status_code == 403 and foreign.json()["error"]["code"] == "GC-AUTH-CSRF-ORIGIN"
        )
        client.cookies.clear()
        anonymous = client.post(path, json={})
        assert anonymous.status_code == 401
        if path.endswith("/evaluation-runs"):
            for response in (missing, foreign, anonymous):
                assert response.headers["cache-control"] == "no-store"
                assert "Cookie" in response.headers["vary"]


def test_allowed_browser_origin_schedule_delete_preflight_is_allowed() -> None:
    current_identity = identity()
    service = AuthenticationService(
        api_settings(),
        cast(AuthenticationStore, StubStore(current_identity)),
        cast(OidcProvider, StubProvider()),
    )
    with TestClient(create_app(api_settings(), runtime_override=ApiRuntimeStub(service))) as client:
        response = client.options(
            f"/api/v1/schedules/{uuid4()}",
            headers={
                "Origin": "http://127.0.0.1:5173",
                "Access-Control-Request-Method": "DELETE",
                "Access-Control-Request-Headers": "x-csrf-token,idempotency-key",
            },
        )

    assert response.status_code == 200
    assert "DELETE" in response.headers["access-control-allow-methods"]
    assert response.headers["access-control-allow-origin"] == "http://127.0.0.1:5173"


@pytest.mark.parametrize("origin", ["http://127.0.0.1:52219", "https://outside.invalid"])
def test_cors_response_exposes_readback_headers_without_allowing_another_origin(
    origin: str,
) -> None:
    allowed_origin = "http://127.0.0.1:52219"
    settings = api_settings().model_copy(update={"cors_origins": allowed_origin})
    service = AuthenticationService(
        settings,
        cast(AuthenticationStore, StubStore(identity())),
        cast(OidcProvider, StubProvider()),
    )
    with TestClient(create_app(settings, runtime_override=ApiRuntimeStub(service))) as client:
        response = client.get("/health/live", headers={"Origin": origin})

    assert response.status_code == 200
    exposed = {
        value.strip().lower()
        for value in response.headers["access-control-expose-headers"].split(",")
    }
    assert exposed == {
        "content-disposition",
        "etag",
        "location",
        "x-checksum-sha256",
        "x-correlation-id",
        "x-request-id",
        "x-trace-id",
        "x-gridcrew-source-read-id",
    }
    if origin == allowed_origin:
        assert response.headers["access-control-allow-origin"] == allowed_origin
        assert response.headers["access-control-allow-credentials"] == "true"
    else:
        assert "access-control-allow-origin" not in response.headers


@pytest.mark.parametrize(
    "origin,extra_header,status,reason",
    [
        ("http://127.0.0.1:52219", "", 200, "OK"),
        ("https://outside.invalid", "", 400, "Disallowed CORS origin"),
        ("http://127.0.0.1:52219", ",x-unapproved-header", 400, "Disallowed CORS headers"),
    ],
)
def test_assembly_patch_preflight_allows_revision_headers_only_for_configured_origins(
    origin: str, extra_header: str, status: int, reason: str
) -> None:
    settings = api_settings().model_copy(update={"cors_origins": "http://127.0.0.1:52219"})
    service = AuthenticationService(
        settings,
        cast(AuthenticationStore, StubStore(identity())),
        cast(OidcProvider, StubProvider()),
    )
    requested_headers = "content-type,if-match,x-csrf-token,idempotency-key" + extra_header
    with TestClient(create_app(settings, runtime_override=ApiRuntimeStub(service))) as client:
        response = client.options(
            f"/api/v1/employee-assembly-drafts/{uuid4()}",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "PATCH",
                "Access-Control-Request-Headers": requested_headers,
            },
        )

    assert response.status_code == status
    assert response.text == reason
    if origin == "http://127.0.0.1:52219":
        assert response.headers["access-control-allow-origin"] == origin
    else:
        assert "access-control-allow-origin" not in response.headers
    if status == 200:
        assert "PATCH" in response.headers["access-control-allow-methods"]
        allowed_headers = {
            value.strip().lower()
            for value in response.headers["access-control-allow-headers"].split(",")
        }
        assert {"if-match", "x-csrf-token", "idempotency-key"} <= allowed_headers
        assert response.headers["access-control-allow-credentials"] == "true"


def test_allowed_revision_headers_do_not_bypass_session_csrf_or_assembly_permission() -> None:
    class DeniedAssemblyUpdates:
        calls = 0

        async def update_draft(self, *_: Any, **__: Any) -> Any:
            self.calls += 1
            raise AuthorizationDenied("Synthetic assembly update permission denied")

    settings = api_settings()
    store = StubStore(identity())
    store.session_hash = digest("browser-session")
    store.csrf_hash = digest("valid-csrf")
    service = AuthenticationService(
        settings, cast(AuthenticationStore, store), cast(OidcProvider, StubProvider())
    )
    updates = DeniedAssemblyUpdates()
    runtime = ApiRuntimeStub(service)
    runtime.assembly_drafts = cast(AssemblyDraftService, updates)
    path = f"/api/v1/employee-assembly-drafts/{uuid4()}"
    headers = {
        "Origin": "http://127.0.0.1:5173",
        "If-Match": '"1"',
        "Idempotency-Key": str(uuid4()),
    }
    payload = {
        "content": {
            "position": {
                "kind": "position",
                "object_id": str(uuid4()),
                "version": 1,
                "checksum": "a" * 64,
                "scope": {"tenant_id": str(store.identity.selected_tenant_id)},
            }
        },
        "reason": "Synthetic revision header regression",
    }
    with TestClient(create_app(settings, runtime_override=runtime)) as client:
        anonymous = client.patch(
            path, json=payload, headers={**headers, "X-CSRF-Token": "valid-csrf"}
        )
        assert anonymous.status_code == 401
        assert anonymous.json()["error"]["code"] == "GC-AUTH-REQUIRED"
        client.cookies.set(settings.session_cookie_name, "browser-session")
        for csrf_headers in ({}, {"X-CSRF-Token": "wrong-csrf"}):
            denied = client.patch(path, json=payload, headers={**headers, **csrf_headers})
            assert denied.status_code == 403
            assert denied.json()["error"]["code"] == "GC-AUTH-CSRF"
        assert updates.calls == 0
        permission_denied = client.patch(
            path, json=payload, headers={**headers, "X-CSRF-Token": "valid-csrf"}
        )

    assert permission_denied.status_code == 403
    assert permission_denied.json()["error"]["code"] == "GC-AUTHZ-DENIED"
    assert permission_denied.headers["access-control-allow-origin"] == headers["Origin"]
    assert updates.calls == 1
