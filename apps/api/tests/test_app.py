from __future__ import annotations

from collections.abc import Sequence
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from gridcrew_api import create_app
from gridcrew_api.authentication import AuthenticationRuntime
from gridcrew_api.errors import GridCrewError
from gridcrew_application import (
    AuthorizationDecision,
    AuthorizationService,
    OrganizationRecord,
    PlatformService,
    VersionConflict,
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
from gridcrew_observability import ObservabilityRuntime, create_noop_observability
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


class FakeRuntime:
    def __init__(self, *, available: bool = True, authorized: bool = True) -> None:
        self.observability = cast(ObservabilityRuntime, create_noop_observability())
        self.authentication = cast(AuthenticationRuntime, FakeAuthentication())
        self.authorization = cast(AuthorizationService, FakeAuthorization(allowed=authorized))
        self.platform = cast(PlatformService, FakePlatform())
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


def test_openapi_contains_m0_endpoints() -> None:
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
        "/api/v1/me/tenants",
        "/api/v1/me/selected-tenant",
        "/api/v1/tenants/{tenant_id}",
        "/api/v1/organizations",
        "/api/v1/organizations/{organization_id}",
        "/api/v1/workspaces",
        "/api/v1/workspaces/{workspace_id}",
        "/api/v1/system/info",
        "/api/v1/system/dependencies",
        "/api/v1/system/smoke/temporal",
    }.issubset(document["paths"])
    schemas = document["components"]["schemas"]
    assert {
        "CurrentPrincipal",
        "ErrorEnvelope",
        "EventEnvelope",
        "HealthResponse",
        "LogoutResult",
        "SmokeWorkflowResult",
        "TenantAccess",
    }.issubset(schemas)
    assert (
        document["paths"]["/api/v1/system/smoke/temporal"]["post"]["responses"]["422"]["content"][
            "application/json"
        ]["schema"]["$ref"]
        == "#/components/schemas/ErrorEnvelope"
    )
