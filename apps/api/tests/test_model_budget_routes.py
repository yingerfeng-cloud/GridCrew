"""HTTP enrollment with actual service/policy/SQL code and explicit identity/DB doubles."""

from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from gridcrew_api.app import _register_exception_handlers
from gridcrew_api.model_budget_routes import register_model_budget_routes
from gridcrew_application import AuthorizationSubject, policy_checksum
from gridcrew_persistence.model_budget_models import ModelBudgetPool
from sqlalchemy.exc import SQLAlchemyError

from tests.fixtures.m3_funding_enrollment import FundingFixture

ROUTE = "/api/v1/model-budget-pools/m3-acceptance-v1/enrollments"
READ_ROUTE = "/api/v1/model-budget-pools/m3-acceptance-v1/enrollment"


def allow_read(f: FundingFixture) -> None:
    actions = ("model_policy:read",)
    f.grants = (
        replace(
            f.grant,
            actions=actions,
            checksum=policy_checksum(effect="allow", actions=actions, conditions={}),
        ),
    )


def client_for(f: FundingFixture) -> TestClient:
    app = FastAPI()
    app.state.runtime = SimpleNamespace(model_budget_enrollment=f.service)

    async def subject() -> AuthorizationSubject:
        return f.subject

    register_model_budget_routes(app, subject)
    _register_exception_handlers(app)
    return TestClient(app)


def test_explicit_enrollment_returns_original_profile_on_repeat() -> None:
    f = FundingFixture()
    with client_for(f) as client:
        first = client.post(ROUTE, json={})
        second = client.post(ROUTE, json={})
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert len(f.rows[ModelBudgetPool]) == 1


@pytest.mark.parametrize("field", ["tenant_id", "limits", "paid_calls_authorized", "balance"])
def test_client_cannot_replace_tenant_authorization_or_approved_limits(field: str) -> None:
    f = FundingFixture()
    with client_for(f) as client:
        result = client.post(ROUTE, json={field: True})
    assert result.status_code == 422 and not f.auth_calls and not f.rows.get(ModelBudgetPool)


def test_auth_denial_never_creates_a_pool() -> None:
    f = FundingFixture()
    f.grants = ()
    with client_for(f) as client:
        result = client.post(ROUTE, json={})
    assert result.status_code == 403 and not f.rows.get(ModelBudgetPool)


def test_read_original_is_private_and_cannot_enroll_or_change_the_profile() -> None:
    f = FundingFixture()
    with client_for(f) as client:
        original = client.post(ROUTE, json={})
        allow_read(f)
        flushes = f.flushes
        actual = client.get(READ_ROUTE)
        assert actual.status_code == 200 and actual.json() == original.json()
        assert actual.headers["cache-control"] == "no-store"
        assert set(actual.headers["vary"].split(", ")) == {"Cookie", "Authorization"}
        assert client.post(READ_ROUTE, json={"balance": 500}).status_code == 405
        assert f.flushes == flushes and len(f.rows[ModelBudgetPool]) == 1


def test_missing_enrollment_read_remains_missing_and_does_not_create_funding() -> None:
    f = FundingFixture()
    allow_read(f)
    with client_for(f) as client:
        result = client.get(READ_ROUTE)
    assert result.status_code == 404 and not f.rows.get(ModelBudgetPool) and not f.flushes


def test_read_requires_its_own_current_permission() -> None:
    f = FundingFixture()
    with client_for(f) as client:
        assert client.post(ROUTE, json={}).status_code == 200
        # Having the original write grant does not imply the independently governed read action.
        assert client.get(READ_ROUTE).status_code == 403
        allow_read(f)
        assert client.get(READ_ROUTE).status_code == 200
        f.grants = ()
        assert client.get(READ_ROUTE).status_code == 403


def test_database_unavailability_has_bounded_error_and_does_not_enroll(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FundingFixture()
    allow_read(f)

    async def unavailable(cls: object, identity: object) -> Any:
        raise SQLAlchemyError("synthetic-private-driver-marker")

    monkeypatch.setattr(f, "get", unavailable)
    with client_for(f) as client:
        result = client.get(READ_ROUTE)
    assert result.status_code == 503 and "synthetic-private-driver-marker" not in result.text
    assert not f.rows.get(ModelBudgetPool) and not f.flushes
