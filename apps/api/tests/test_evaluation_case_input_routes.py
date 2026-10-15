"""Actual case-input registration service behind HTTP, with source/storage/IAM doubles."""

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from gridcrew_api.app import _register_exception_handlers
from gridcrew_api.evaluation_dataset_routes import register_evaluation_dataset_routes
from gridcrew_application import AuthorizationSubject
from gridcrew_application.evaluation_catalog import evaluation_preset

from tests.fixtures.m3_evaluation_runs import EvaluationRunFixture


def fixture() -> tuple[EvaluationRunFixture, TestClient, str]:
    f, app = EvaluationRunFixture(), FastAPI()
    f.goals = {}
    app.state.runtime = SimpleNamespace(evaluation_case_inputs=f.registrar)

    async def subject() -> AuthorizationSubject:
        return f.subject

    register_evaluation_dataset_routes(app, subject)
    _register_exception_handlers(app)
    route = (
        f"/api/v1/evaluation-datasets/{f.dataset.dataset.id}/versions/1/case-input-registrations"
    )
    return f, TestClient(app), route


def test_registration_saves_all_sixty_inputs_and_reuses_the_original_references() -> None:
    f, client, route = fixture()
    with client:
        first = client.post(route, json={})
        second = client.post(route, json={})
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json() and f.uploads == 60
    assert {v["case_id"] for v in first.json()["cases"]} == {
        c.case_id for c in evaluation_preset().cases
    }
    assert all(not c["sources"] for c in first.json()["cases"])


@pytest.mark.parametrize("field", ["answers", "passed", "cases", "execution_principal_id"])
def test_registration_cannot_accept_client_inputs_or_execution_claims(field: str) -> None:
    f, client, route = fixture()
    with client:
        result = client.post(route, json={field: True})
    assert result.status_code == 422 and f.uploads == 0


def test_revoked_manage_permission_prevents_any_input_upload() -> None:
    f, client, route = fixture()
    f.denied_actions.add("evaluation:manage")
    with client:
        result = client.post(route, json={})
    assert result.status_code == 403 and f.uploads == 0


def test_zero_dataset_version_is_rejected_before_registration() -> None:
    f, client, route = fixture()
    with client:
        result = client.post(route.replace("/versions/1/", "/versions/0/"), json={})
    assert result.status_code == 422 and f.uploads == 0
