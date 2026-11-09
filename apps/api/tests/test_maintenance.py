"""Maintenance rejects writes before authentication/body/use-case side effects."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from gridcrew_api import create_app
from gridcrew_contracts import ErrorEnvelope

from apps.api.tests.test_app import AUTH_HEADERS, FakeRuntime, settings


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/api/v1/tasks"),
        ("POST", "/api/v1/tasks/00000000-0000-4000-8000-000000000001/cancel-requests"),
        ("PUT", "/api/v1/artifacts/any"),
        ("PATCH", "/api/v1/workspaces/any"),
        ("DELETE", "/api/v1/schedules/any"),
        ("GET", "/auth/login"),
        ("GET", "/auth/callback?code=unit-unused&state=unit-unused"),
        ("POST", "/auth/logout"),
    ],
)
def test_maintenance_refuses_all_writes_without_dispatch(method: str, path: str) -> None:
    runtime = FakeRuntime()

    class RefuseAuthentication:
        async def authenticate_service(self, **_: Any) -> object:
            raise AssertionError("maintenance reached authentication")

    runtime.authentication = RefuseAuthentication()  # type: ignore[assignment]
    app = create_app(
        settings().model_copy(update={"api_maintenance_mode": True}), runtime_override=runtime
    )
    with TestClient(app) as client:
        response = client.request(method, path, content=b"not a valid body")
    assert response.status_code == 503
    assert ErrorEnvelope.model_validate(response.json()).error.code == "GC-MAINTENANCE-MODE"
    assert response.headers["Retry-After"] == "60"


def test_maintenance_keeps_health_and_operator_config_not_request_controlled() -> None:
    app = create_app(
        settings().model_copy(update={"api_maintenance_mode": True}), runtime_override=FakeRuntime()
    )
    with TestClient(app) as client:
        assert client.get("/health/live").status_code == 200
        assert client.get("/api/v1/system/info", headers=AUTH_HEADERS).status_code == 200
        assert (
            client.post("/api/v1/tasks", headers={"X-Maintenance-Mode": "false"}).status_code == 503
        )
        app.state.settings = settings()
        assert client.post("/api/v1/tasks").status_code == 401
