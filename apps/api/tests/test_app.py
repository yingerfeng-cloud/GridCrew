from __future__ import annotations

from collections.abc import Sequence
from typing import cast

import pytest
from fastapi.testclient import TestClient
from gridcrew_api import create_app
from gridcrew_api.errors import GridCrewError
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


class FakeRuntime:
    def __init__(self, *, available: bool = True) -> None:
        self.observability = cast(ObservabilityRuntime, create_noop_observability())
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
    return Settings(
        env=Environment.PRODUCTION if production else Environment.TEST,
        database_url=SecretStr("postgresql+asyncpg://gridcrew:password@localhost/gridcrew"),
        s3_access_key=SecretStr("access"),
        s3_secret_key=SecretStr("secret"),
    )


def test_liveness_does_not_check_external_dependencies() -> None:
    runtime = FakeRuntime()
    with TestClient(create_app(settings(), runtime_override=runtime)) as client:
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
    with TestClient(create_app(settings(), runtime_override=runtime)) as client:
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
    with TestClient(create_app(settings(), runtime_override=FakeRuntime())) as client:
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

    with TestClient(create_app(settings(), runtime_override=UnavailableRuntime())) as client:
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
    with TestClient(create_app(settings(), runtime_override=FakeRuntime())) as client:
        response = client.post(
            "/api/v1/system/smoke/temporal",
            json={"fail_tool_attempts": 0},
        )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "GC-TEMPORAL-NOT-READY"
    assert response.json()["error"]["correlation_id"] != "unknown"


def test_validation_failure_uses_uniform_error_envelope() -> None:
    with TestClient(create_app(settings(), runtime_override=FakeRuntime())) as client:
        response = client.post(
            "/api/v1/system/smoke/temporal",
            json={"fail_tool_attempts": 99},
        )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "GC-API-VALIDATION"
    assert "input" not in response.json()["error"]["details"]["validation"][0]


def test_production_disables_smoke_endpoint_by_default() -> None:
    with TestClient(
        create_app(settings(production=True), runtime_override=FakeRuntime())
    ) as client:
        response = client.post("/api/v1/system/smoke/temporal", json={})

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "GC-API-SMOKE-DISABLED"


def test_openapi_contains_m0_endpoints() -> None:
    with TestClient(create_app(settings(), runtime_override=FakeRuntime())) as client:
        document = client.get("/openapi.json").json()

    assert {
        "/health/live",
        "/health/ready",
        "/api/v1/system/info",
        "/api/v1/system/dependencies",
        "/api/v1/system/smoke/temporal",
    }.issubset(document["paths"])
    schemas = document["components"]["schemas"]
    assert {"ErrorEnvelope", "EventEnvelope", "HealthResponse", "SmokeWorkflowResult"}.issubset(
        schemas
    )
    assert (
        document["paths"]["/api/v1/system/smoke/temporal"]["post"]["responses"]["422"]["content"][
            "application/json"
        ]["schema"]["$ref"]
        == "#/components/schemas/ErrorEnvelope"
    )
