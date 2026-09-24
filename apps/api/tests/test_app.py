from __future__ import annotations

import hashlib
from collections.abc import Sequence
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from gridcrew_api import create_app
from gridcrew_api.authentication import AuthenticationRuntime
from gridcrew_api.errors import GridCrewError
from gridcrew_application import (
    AccessControlService,
    ActorContext,
    ArtifactDownload,
    ArtifactRecord,
    ArtifactService,
    ArtifactUploadRecord,
    ArtifactVersionRecord,
    AuditService,
    AuthorizationDecision,
    AuthorizationService,
    AuthorizationSnapshot,
    EvidenceRecord,
    ExecutionFactService,
    IdentityService,
    OrganizationRecord,
    PlatformService,
    PolicyGrant,
    ScopeType,
    ServiceIdentityRecord,
    TaskCommandService,
    TaskService,
    VersionConflict,
    WorkforceService,
)
from gridcrew_config import Environment, Settings
from gridcrew_contracts import (
    DependencyName,
    DependencyStatus,
    ErrorEnvelope,
    HealthResponse,
    ServiceStatus,
    SmokeRequest,
    SmokeWorkflowResult,
)
from gridcrew_observability import (
    ObservabilityRuntime,
    PrometheusSample,
    create_noop_observability,
)
from pydantic import SecretStr

AUTH_TENANT_ID = uuid4()
AUTH_HEADERS = {
    "Authorization": "Bearer unit-test-token",
    "X-GridCrew-Tenant-ID": str(AUTH_TENANT_ID),
}


class FakeAuthentication:
    async def authenticate_service(self, **_: object) -> object:
        return SimpleNamespace(
            principal_id=uuid4(),
            actor_type="service",
            selected_tenant_id=AUTH_TENANT_ID,
        )


class FakeAuthorization:
    def __init__(self, *, allowed: bool = True) -> None:
        self.allowed = allowed

    async def authorize(self, **_: object) -> tuple[object, AuthorizationDecision]:
        return object(), AuthorizationDecision(
            self.allowed,
            ("test:1",),
            "policy_allow" if self.allowed else "no_matching_policy",
        )

    async def load_trusted_snapshot(self, **values: Any) -> AuthorizationSnapshot:
        context = ActorContext(
            principal_id=cast(Any, values["principal_id"]),
            actor_type=cast(Any, values["actor_type"]),
            authentication_method=cast(Any, values["authentication_method"]),
            tenant_id=cast(Any, values["tenant_id"]),
            membership_id=uuid4(),
            policy_versions=("test:1",),
            correlation_id=cast(str, values["correlation_id"]),
            trace_id=cast(str, values["trace_id"]),
        )
        return AuthorizationSnapshot(
            context=context,
            grants=(
                PolicyGrant(
                    policy_id=uuid4(),
                    version=1,
                    effect="allow",
                    actions=("system:diagnose", "artifact:read"),
                    conditions={},
                    schema_version=1,
                    checksum="a" * 64,
                    scope_type=ScopeType.TENANT,
                ),
            ),
        )


class FakePlatform:
    def __init__(self) -> None:
        self.created: OrganizationRecord | None = None

    async def create_organization(self, subject: object, **values: object) -> OrganizationRecord:
        del subject
        self.created = OrganizationRecord(
            id=uuid4(),
            tenant_id=AUTH_TENANT_ID,
            business_key=cast(str, values["business_key"]),
            name=cast(str, values["name"]),
            parent_id=cast(Any, values["parent_id"]),
            status="active",
            version=1,
        )
        return self.created


class FakeIdentity:
    def __init__(self) -> None:
        self.create_values: dict[str, object] | None = None

    async def create_service_identity(
        self, subject: object, **values: object
    ) -> ServiceIdentityRecord:
        del subject
        self.create_values = values
        return ServiceIdentityRecord(
            id=uuid4(),
            tenant_id=AUTH_TENANT_ID,
            principal_id=uuid4(),
            business_key=cast(str, values["business_key"]),
            display_name=cast(str, values["display_name"]),
            purpose=cast(str, values["purpose"]),
            status="active",
            version=1,
        )


class FakeArtifacts:
    def __init__(self) -> None:
        self.payload = b'{"report":"api"}'
        self.artifact_id = uuid4()
        self.evidence_id = uuid4()

    async def upload_version(self, subject: object, artifact_id: object, **values: Any) -> object:
        del subject
        assert artifact_id == self.artifact_id
        chunks = values["chunks"]
        content = b"".join([chunk async for chunk in chunks])
        assert content == self.payload
        checksum = hashlib.sha256(content).hexdigest()
        artifact = self._artifact()
        version = self._version(checksum)
        return ArtifactUploadRecord(
            upload_id=uuid4(),
            operation_id=uuid4(),
            actor_id=uuid4(),
            artifact=artifact,
            artifact_version=version,
            evidence=self._evidence(checksum),
            state="committed",
            staging_key="test/hidden/staging",
            filename="report.json",
            request_digest="f" * 64,
        )

    async def download(self, subject: object, artifact_id: object, version: int) -> object:
        del subject
        assert artifact_id == self.artifact_id
        assert version == 1
        return ArtifactDownload(
            filename=f"artifact-{self.artifact_id}-v1.json",
            media_type="application/json",
            checksum=hashlib.sha256(self.payload).hexdigest(),
            size_bytes=len(self.payload),
            content=self.payload,
        )

    def _artifact(self) -> ArtifactRecord:
        return ArtifactRecord(
            id=self.artifact_id,
            tenant_id=AUTH_TENANT_ID,
            organization_id=uuid4(),
            workspace_id=uuid4(),
            business_key="api-report",
            title="API report",
            status="active",
            current_version=1,
            version=1,
        )

    def _version(self, checksum: str) -> ArtifactVersionRecord:
        return ArtifactVersionRecord(
            artifact_id=self.artifact_id,
            version=1,
            object_key="test/hidden/final",
            checksum=checksum,
            size_bytes=len(self.payload),
            media_type="application/json",
            storage_status="available",
            scan_status="not_scanned",
            created_by=uuid4(),
        )

    def _evidence(self, checksum: str) -> EvidenceRecord:
        return EvidenceRecord(
            id=self.evidence_id,
            tenant_id=AUTH_TENANT_ID,
            organization_id=uuid4(),
            workspace_id=uuid4(),
            source_kind="user_upload",
            source="report.json",
            request_id="api-upload",
            service_or_model_version="gridcrew-api:0.0.0",
            data_time=None,
            checksum=checksum,
            verification_status="verified",
            verification_details={"system_verification": {"malware_scan": "not_scanned"}},
            schema_version=1,
            actor_id=uuid4(),
            correlation_id="api-artifact",
            trace_id="a" * 32,
            created_at=datetime.now(UTC),
        )


class FakeRuntime:
    def __init__(self, *, available: bool = True, authorized: bool = True) -> None:
        self.observability = cast(ObservabilityRuntime, create_noop_observability())
        self.authentication = cast(AuthenticationRuntime, FakeAuthentication())
        self.authorization = cast(AuthorizationService, FakeAuthorization(allowed=authorized))
        self.access_control = cast(AccessControlService, object())
        self.audit = cast(AuditService, object())
        self.artifacts = cast(ArtifactService, FakeArtifacts())
        self.identity = cast(IdentityService, FakeIdentity())
        self.execution = cast(ExecutionFactService, object())
        self.tasks = cast(TaskService, object())
        self.task_commands = cast(TaskCommandService, object())
        self.platform = cast(PlatformService, FakePlatform())
        self.workforce = cast(WorkforceService, object())
        self.available = available
        self.dependencies_called = 0

    async def dependencies(self) -> Sequence[DependencyStatus]:
        self.dependencies_called += 1
        status = ServiceStatus.OK if self.available else ServiceStatus.UNAVAILABLE
        return [
            DependencyStatus(name=DependencyName.POSTGRESQL, status=status),
            DependencyStatus(name=DependencyName.TEMPORAL, status=status),
            DependencyStatus(name=DependencyName.S3, status=status),
            DependencyStatus(name=DependencyName.OTEL, status=ServiceStatus.OK),
        ]

    async def query_observability_metrics(self) -> tuple[PrometheusSample, ...]:
        return (
            PrometheusSample(
                name="gridcrew_http_server_requests_total",
                labels={"result": "success"},
                value=2,
            ),
        )

    async def execute_smoke(
        self, request: SmokeRequest, *, correlation_id: str, trace_id: str
    ) -> SmokeWorkflowResult:
        del request, correlation_id, trace_id
        raise GridCrewError("GC-TEMPORAL-NOT-READY", "Temporal unavailable", status_code=503)

    async def close(self) -> None:
        pass


def settings(*, production: bool = False) -> Settings:
    overrides: dict[str, Any] = {}
    if production:
        base_url = "https://gridcrew.example"
        overrides = {
            "oidc_issuer": f"{base_url}/realms/gridcrew",
            "oidc_authorization_endpoint": f"{base_url}/oidc/auth",
            "oidc_token_endpoint": f"{base_url}/oidc/token",
            "oidc_jwks_uri": f"{base_url}/oidc/certs",
            "oidc_end_session_endpoint": f"{base_url}/oidc/logout",
            "oidc_client_secret": SecretStr("test-client-secret"),
            "api_public_base_url": base_url,
            "web_base_url": base_url,
            "cors_origins": base_url,
        }
    return Settings(
        env=Environment.PRODUCTION if production else Environment.TEST,
        database_url=SecretStr("postgresql+asyncpg://gridcrew:password@localhost/gridcrew"),
        s3_access_key=SecretStr("access"),
        s3_secret_key=SecretStr("secret"),
        **overrides,
    )


def test_liveness_does_not_check_external_dependencies() -> None:
    runtime = FakeRuntime()
    with TestClient(
        create_app(settings(), runtime_override=runtime), headers=AUTH_HEADERS
    ) as client:
        response = client.get(
            "/health/live",
            headers={"X-Correlation-ID": "client-correlation", "X-Request-ID": "client-request"},
        )

    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert response.json()["correlation_id"] == "client-correlation"
    assert response.headers["X-Request-ID"] == "client-request"
    assert runtime.dependencies_called == 0


def test_readiness_returns_503_when_required_dependency_is_down() -> None:
    runtime = FakeRuntime(available=False)
    with TestClient(
        create_app(settings(), runtime_override=runtime), headers=AUTH_HEADERS
    ) as client:
        response = client.get("/health/ready")
        document = client.get("/openapi.json").json()

    assert response.status_code == 503
    assert response.json()["status"] == "unavailable"
    assert runtime.dependencies_called == 1
    HealthResponse.model_validate(response.json())
    assert (
        document["paths"]["/health/ready"]["get"]["responses"]["503"]["content"][
            "application/json"
        ]["schema"]["$ref"]
        == "#/components/schemas/HealthResponse"
    )


@pytest.mark.parametrize(
    ("method", "path", "status"),
    [("GET", "/api/v1/unknown", 404), ("POST", "/health/live", 405)],
)
def test_router_errors_use_uniform_envelope(method: str, path: str, status: int) -> None:
    with TestClient(
        create_app(settings(), runtime_override=FakeRuntime()), headers=AUTH_HEADERS
    ) as client:
        response = client.request(method, path, headers={"X-Correlation-ID": "router-error"})

    assert response.status_code == status
    error = ErrorEnvelope.model_validate(response.json()).error
    assert error.code == "GC-API-HTTP"
    assert error.correlation_id == "router-error"
    assert error.trace_id == response.headers["X-Trace-ID"]
    if status == 405:
        assert "GET" in response.headers["Allow"]


@pytest.mark.parametrize("status", [502, 503, 504])
def test_smoke_dependency_errors_match_documented_contract(status: int) -> None:
    class UnavailableRuntime(FakeRuntime):
        async def execute_smoke(
            self, request: SmokeRequest, *, correlation_id: str, trace_id: str
        ) -> SmokeWorkflowResult:
            raise GridCrewError("GC-TEMPORAL-TEST", "Dependency failed", status_code=status)

    with TestClient(
        create_app(settings(), runtime_override=UnavailableRuntime()), headers=AUTH_HEADERS
    ) as client:
        response = client.post("/api/v1/system/smoke/temporal", json={})
        document = client.get("/openapi.json").json()

    assert response.status_code == status
    ErrorEnvelope.model_validate(response.json())
    assert (
        document["paths"]["/api/v1/system/smoke/temporal"]["post"]["responses"][str(status)][
            "content"
        ]["application/json"]["schema"]["$ref"]
        == "#/components/schemas/ErrorEnvelope"
    )


def test_smoke_failure_uses_uniform_error_envelope() -> None:
    with TestClient(
        create_app(settings(), runtime_override=FakeRuntime()), headers=AUTH_HEADERS
    ) as client:
        response = client.post(
            "/api/v1/system/smoke/temporal",
            json={"fail_tool_attempts": 0},
        )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "GC-TEMPORAL-NOT-READY"
    assert response.json()["error"]["correlation_id"] != "unknown"


def test_validation_failure_uses_uniform_error_envelope() -> None:
    with TestClient(
        create_app(settings(), runtime_override=FakeRuntime()), headers=AUTH_HEADERS
    ) as client:
        response = client.post(
            "/api/v1/system/smoke/temporal",
            json={"fail_tool_attempts": 99},
        )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "GC-API-VALIDATION"
    assert "input" not in response.json()["error"]["details"]["validation"][0]


def test_production_disables_smoke_endpoint_by_default() -> None:
    with TestClient(
        create_app(settings(production=True), runtime_override=FakeRuntime()),
        headers=AUTH_HEADERS,
    ) as client:
        response = client.post("/api/v1/system/smoke/temporal", json={})

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "GC-API-SMOKE-DISABLED"


def test_system_routes_require_authentication() -> None:
    with TestClient(create_app(settings(), runtime_override=FakeRuntime())) as client:
        response = client.get("/api/v1/system/info")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "GC-AUTH-REQUIRED"
    assert response.headers["WWW-Authenticate"] == "Bearer"


def test_system_routes_require_system_diagnose_permission() -> None:
    with TestClient(
        create_app(settings(), runtime_override=FakeRuntime(authorized=False)),
        headers=AUTH_HEADERS,
    ) as client:
        response = client.get("/api/v1/system/info")

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "GC-AUTHZ-DENIED"


def test_current_scope_and_observability_return_only_bounded_operational_data() -> None:
    with TestClient(
        create_app(settings(), runtime_override=FakeRuntime()), headers=AUTH_HEADERS
    ) as client:
        scope = client.get("/api/v1/me/authorization-scope")
        metrics = client.get("/api/v1/system/observability/metrics")

    assert scope.status_code == 200
    assert scope.headers["Cache-Control"] == "no-store"
    assert scope.json()["action_candidates"] == ["artifact:read", "system:diagnose"]
    assert metrics.status_code == 200
    assert metrics.json()["samples"] == [
        {
            "name": "gridcrew_http_server_requests_total",
            "labels": {"result": "success"},
            "value": 2.0,
        }
    ]


def test_platform_create_organization_uses_authenticated_tenant() -> None:
    runtime = FakeRuntime()
    with TestClient(
        create_app(settings(), runtime_override=runtime), headers=AUTH_HEADERS
    ) as client:
        response = client.post(
            "/api/v1/organizations",
            headers={"Idempotency-Key": "create-operations"},
            json={"business_key": "operations", "name": "Operations"},
        )

    assert response.status_code == 201
    assert response.json()["tenant_id"] == str(AUTH_TENANT_ID)
    assert response.json()["business_key"] == "operations"


def test_platform_write_requires_idempotency_key() -> None:
    with TestClient(
        create_app(settings(), runtime_override=FakeRuntime()), headers=AUTH_HEADERS
    ) as client:
        response = client.post(
            "/api/v1/organizations",
            json={"business_key": "operations", "name": "Operations"},
        )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "GC-API-VALIDATION"


def test_platform_errors_use_the_uniform_error_envelope() -> None:
    class ConflictingPlatform(FakePlatform):
        async def create_organization(
            self, subject: object, **values: object
        ) -> OrganizationRecord:
            del subject, values
            raise VersionConflict("organization version does not match")

    runtime = FakeRuntime()
    runtime.platform = cast(PlatformService, ConflictingPlatform())
    with TestClient(
        create_app(settings(), runtime_override=runtime), headers=AUTH_HEADERS
    ) as client:
        response = client.post(
            "/api/v1/organizations",
            headers={"Idempotency-Key": "conflict"},
            json={"business_key": "operations", "name": "Operations"},
        )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "GC-CONFLICT-VERSION"


def test_artifact_upload_contract_hides_storage_keys_and_marks_scan_state() -> None:
    runtime = FakeRuntime()
    artifacts = cast(FakeArtifacts, runtime.artifacts)
    checksum = hashlib.sha256(artifacts.payload).hexdigest()
    with TestClient(
        create_app(settings(), runtime_override=runtime), headers=AUTH_HEADERS
    ) as client:
        response = client.post(
            f"/api/v1/artifacts/{artifacts.artifact_id}/versions",
            headers={"Idempotency-Key": "api-upload"},
            files={"file": ("report.json", artifacts.payload, "application/json")},
            data={"expected_checksum": checksum},
        )

    assert response.status_code == 201
    body = response.json()
    assert body["state"] == "committed"
    assert body["artifact_version"]["scan_status"] == "not_scanned"
    assert body["evidence"]["verification_details"]["system_verification"] == {
        "malware_scan": "not_scanned"
    }
    assert "object_key" not in body["artifact_version"]
    assert "staging_key" not in body


def test_artifact_download_is_a_non_cacheable_nosniff_attachment() -> None:
    runtime = FakeRuntime()
    artifacts = cast(FakeArtifacts, runtime.artifacts)
    with TestClient(
        create_app(settings(), runtime_override=runtime), headers=AUTH_HEADERS
    ) as client:
        response = client.get(f"/api/v1/artifacts/{artifacts.artifact_id}/versions/1/content")

    assert response.status_code == 200
    assert response.content == artifacts.payload
    assert response.headers["Cache-Control"] == "no-store, private"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["Content-Disposition"].startswith("attachment;")
    assert response.headers["X-Checksum-SHA256"] == hashlib.sha256(artifacts.payload).hexdigest()


def test_service_identity_create_uses_configured_issuer_and_hides_credential() -> None:
    runtime = FakeRuntime()
    identity = cast(FakeIdentity, runtime.identity)
    configured_settings = settings()
    with TestClient(
        create_app(configured_settings, runtime_override=runtime), headers=AUTH_HEADERS
    ) as client:
        response = client.post(
            "/api/v1/service-identities",
            headers={"Idempotency-Key": "create-dispatcher"},
            json={
                "external_subject": "dispatcher@gridcrew.test",
                "business_key": "dispatcher",
                "display_name": "Dispatcher",
                "credential_ref": "vault://gridcrew/dispatcher",
                "purpose": "Dispatch approved work",
            },
        )

    assert response.status_code == 201
    assert "credential_ref" not in response.json()
    assert identity.create_values is not None
    assert identity.create_values["issuer"] == configured_settings.oidc_issuer
    assert identity.create_values["credential_ref"] == "vault://gridcrew/dispatcher"


def test_service_identity_create_rejects_client_controlled_identity_scope() -> None:
    with TestClient(
        create_app(settings(), runtime_override=FakeRuntime()), headers=AUTH_HEADERS
    ) as client:
        response = client.post(
            "/api/v1/service-identities",
            headers={"Idempotency-Key": "spoofed-service"},
            json={
                "external_subject": "spoofed",
                "business_key": "spoofed",
                "display_name": "Spoofed",
                "credential_ref": "vault://spoofed",
                "purpose": "Spoof tenant scope",
                "issuer": "https://attacker.example/issuer",
                "tenant_id": str(uuid4()),
            },
        )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "GC-API-VALIDATION"


def test_role_assignment_rejects_client_controlled_tenant_scope() -> None:
    with TestClient(
        create_app(settings(), runtime_override=FakeRuntime()), headers=AUTH_HEADERS
    ) as client:
        response = client.post(
            "/api/v1/role-assignments",
            headers={"Idempotency-Key": "spoofed-role-assignment"},
            json={
                "principal_id": str(uuid4()),
                "role_id": str(uuid4()),
                "scope_type": "tenant",
                "tenant_id": str(uuid4()),
                "reason": "Attempt to choose an authority tenant",
            },
        )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "GC-API-VALIDATION"


def test_s3_command_contract_rejects_client_authority_and_unbounded_conditions() -> None:
    with TestClient(
        create_app(settings(), runtime_override=FakeRuntime()), headers=AUTH_HEADERS
    ) as client:
        input_response = client.post(
            f"/api/v1/tasks/{uuid4()}/input-requests/1/revisions",
            json={
                "command_id": str(uuid4()),
                "values": {"review_context": "Reviewed", "tenant_id": str(uuid4())},
                "reason": "Supplement",
            },
        )
        approval_response = client.post(
            f"/api/v1/approvals/{uuid4()}/rounds/1/decisions",
            json={
                "command_id": str(uuid4()),
                "decision": "conditionally_approved",
                "conditions": {"expression": "true"},
                "reason": "Unbounded condition",
            },
        )
    assert input_response.status_code == 422
    assert approval_response.status_code == 422


def test_openapi_contains_m0_m1_and_m2_s2_endpoints() -> None:
    with TestClient(
        create_app(settings(), runtime_override=FakeRuntime()), headers=AUTH_HEADERS
    ) as client:
        document = client.get("/openapi.json").json()

    assert {
        "/health/live",
        "/health/ready",
        "/auth/login",
        "/auth/callback",
        "/auth/logout",
        "/api/v1/me",
        "/api/v1/me/authorization-scope",
        "/api/v1/me/tenants",
        "/api/v1/me/selected-tenant",
        "/api/v1/tenants/{tenant_id}",
        "/api/v1/organizations",
        "/api/v1/organizations/{organization_id}",
        "/api/v1/workspaces",
        "/api/v1/workspaces/{workspace_id}",
        "/api/v1/principals",
        "/api/v1/principals/{principal_id}",
        "/api/v1/users",
        "/api/v1/users/{principal_id}",
        "/api/v1/organizations/{organization_id}/members",
        "/api/v1/organizations/{organization_id}/members/{principal_id}",
        "/api/v1/workspaces/{workspace_id}/members",
        "/api/v1/workspaces/{workspace_id}/members/{principal_id}",
        "/api/v1/service-identities",
        "/api/v1/service-identities/{service_identity_id}",
        "/api/v1/access-roles",
        "/api/v1/access-roles/{role_id}",
        "/api/v1/permission-policies",
        "/api/v1/permission-policies/{policy_id}",
        "/api/v1/permission-policies/{policy_id}/versions",
        "/api/v1/role-assignments",
        "/api/v1/role-assignments/{assignment_id}",
        "/api/v1/position-templates",
        "/api/v1/position-templates/{template_id}",
        "/api/v1/position-templates/{template_id}/versions",
        "/api/v1/positions",
        "/api/v1/positions/{position_id}",
        "/api/v1/digital-employees",
        "/api/v1/digital-employees/{employee_id}",
        "/api/v1/employee-releases",
        "/api/v1/employee-releases/acceptance-imports",
        "/api/v1/employee-releases/{release_id}",
        "/api/v1/tasks",
        "/api/v1/tasks/{task_id}",
        "/api/v1/tasks/{task_id}/execution",
        "/api/v1/tasks/{task_id}/input-requests",
        "/api/v1/tasks/{task_id}/input-requests/{round}/revisions",
        "/api/v1/tasks/{task_id}/commands/{command_id}/receipt",
        "/api/v1/approvals",
        "/api/v1/approvals/{approval_id}",
        "/api/v1/approvals/{approval_id}/rounds/{round}/decisions",
        "/api/v1/artifacts",
        "/api/v1/artifacts/{artifact_id}",
        "/api/v1/artifacts/{artifact_id}/versions",
        "/api/v1/artifacts/{artifact_id}/versions/{version}/content",
        "/api/v1/evidence",
        "/api/v1/evidence/{evidence_id}",
        "/api/v1/artifact-evidence-links",
        "/api/v1/artifact-evidence-links/{link_id}",
        "/api/v1/audit-events",
        "/api/v1/audit-events/{audit_event_id}",
        "/api/v1/system/info",
        "/api/v1/system/observability/metrics",
        "/api/v1/system/dependencies",
        "/api/v1/system/smoke/temporal",
    }.issubset(document["paths"])
    schemas = document["components"]["schemas"]
    assert {
        "CommandReceiptView",
        "SubmitInputRevisionRequest",
        "SubmitApprovalDecisionRequest",
    } <= set(schemas)
    assert {
        "CurrentPrincipal",
        "CurrentAuthorizationScope",
        "EmployeeReleaseList",
        "EmployeeReleaseView",
        "ErrorEnvelope",
        "EventEnvelope",
        "HealthResponse",
        "ImportAcceptanceEmployeeReleaseRequest",
        "LogoutResult",
        "MetricSampleView",
        "ObservabilitySnapshot",
        "PrincipalView",
        "AccessRoleView",
        "PermissionPolicyView",
        "PolicyVersionView",
        "PositionTemplateView",
        "PositionTemplateVersionView",
        "PositionView",
        "DigitalEmployeeView",
        "AuditEventView",
        "ArtifactEvidenceLinkView",
        "ArtifactUploadView",
        "ArtifactVersionView",
        "ArtifactView",
        "EvidenceView",
        "RoleAssignmentView",
        "ScopedMembershipView",
        "ServiceIdentityView",
        "SmokeWorkflowResult",
        "TenantAccess",
    }.issubset(schemas)
    assert set(document["paths"]["/api/v1/audit-events"]) == {"get"}
    assert set(document["paths"]["/api/v1/audit-events/{audit_event_id}"]) == {"get"}
    assert (
        document["paths"]["/api/v1/system/smoke/temporal"]["post"]["responses"]["422"]["content"][
            "application/json"
        ]["schema"]["$ref"]
        == "#/components/schemas/ErrorEnvelope"
    )
