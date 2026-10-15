"""HTTP enrollment with actual service/policy/SQL code and explicit identity/DB doubles."""

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from gridcrew_api.app import _register_exception_handlers
from gridcrew_api.model_budget_routes import register_model_budget_routes
from gridcrew_application import AuthorizationSubject
from gridcrew_persistence.model_budget_models import ModelBudgetPool

from tests.fixtures.m3_funding_enrollment import FundingFixture

ROUTE = "/api/v1/model-budget-pools/m3-acceptance-v1/enrollments"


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
