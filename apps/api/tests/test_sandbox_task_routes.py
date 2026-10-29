"""HTTP contract over the real sandbox service and declared in-memory SQL/byte ports."""

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from gridcrew_api.app import _register_exception_handlers, _task_view
from gridcrew_api.sandbox_task_routes import register_sandbox_task_routes
from gridcrew_api.sandbox_tasks import sandbox_task_service
from gridcrew_application import AuthorizationSubject
from gridcrew_application.sandbox_tasks import SandboxTaskUnavailable
from gridcrew_persistence.model_budget_models import ModelBudgetTaskBinding
from gridcrew_persistence.models import Task, TemporalDispatchRecord

from tests.test_m3_sandbox_tasks import Fixture


def client_for(monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, Fixture, str]:
    f, app = Fixture(monkeypatch), FastAPI()

    async def subject() -> AuthorizationSubject:
        return f.subject

    monkeypatch.setattr(
        "gridcrew_api.sandbox_task_routes.sandbox_task_service", lambda _: f.sandbox_service
    )
    register_sandbox_task_routes(app, subject, _task_view)
    _register_exception_handlers(app)
    return (
        TestClient(app),
        f,
        f"/api/v1/employee-releases/{f.history.receipt.release_id}/sandbox-tasks",
    )


def test_http_returns_one_actual_task_and_replays_its_original_location(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, f, path = client_for(monkeypatch)
    payload = f.sandbox_request.model_dump(mode="json")
    headers = {"Idempotency-Key": "same-browser-operation"}
    with client:
        first = client.post(path, json=payload, headers=headers)
        assert first.status_code == 202, first.text
        body = first.json()
        assert body["purpose"] == "sandbox" and body["counts_toward_evaluation"] is False
        assert body["task"]["input_manifest"]["purpose"] == "sandbox"
        assert first.headers["location"] == f"/api/v1/tasks/{body['task']['id']}"
        assert first.headers["cache-control"] == "no-store"
        repeated = client.post(path, json=payload, headers=headers)
        assert repeated.status_code == 202 and repeated.json() == body
        assert repeated.headers["location"] == first.headers["location"]
        conflict = client.post(path, json={**payload, "reason": "changed"}, headers=headers)
        assert conflict.status_code == 409
    assert len(f.rows[Task]) == len(f.rows[TemporalDispatchRecord]) == 1
    assert len(f.rows[ModelBudgetTaskBinding]) == 1


@pytest.mark.parametrize(
    "claim",
    [
        {"purpose": "formal"},
        {"counts_toward_evaluation": True},
        {"execution_principal_id": str(uuid4())},
        {"workspace_id": str(uuid4())},
    ],
)
def test_http_rejects_client_execution_or_qualification_claims_before_copying(
    monkeypatch: pytest.MonkeyPatch, claim: dict[str, Any]
) -> None:
    client, f, path = client_for(monkeypatch)
    with client:
        response = client.post(
            path,
            json={**f.sandbox_request.model_dump(mode="json"), **claim},
            headers={"Idempotency-Key": "forged"},
        )
    assert response.status_code == 422
    assert not f.uploads and not f.rows.get(Task)


def test_http_preserves_revoked_source_permission_without_task_budget_or_dispatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, f, path = client_for(monkeypatch)
    f.denied_artifacts.add(f.original_goal.artifact_id)
    with client:
        response = client.post(
            path,
            json=f.sandbox_request.model_dump(mode="json"),
            headers={"Idempotency-Key": "revoked-source"},
        )
    assert response.status_code == 403
    assert not any(
        f.rows.get(kind) for kind in (Task, TemporalDispatchRecord, ModelBudgetTaskBinding)
    )


def test_http_requires_idempotency_key_before_creating_isolated_copies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, f, path = client_for(monkeypatch)
    with client:
        response = client.post(path, json=f.sandbox_request.model_dump(mode="json"))
    assert response.status_code == 422 and not f.uploads and not f.rows.get(Task)


def test_core_preview_cannot_enable_candidate_execution() -> None:
    app = FastAPI()
    app.state.runtime = SimpleNamespace(settings=SimpleNamespace(runtime_profile="core"))
    request = Request({"type": "http", "app": app})
    with pytest.raises(SandboxTaskUnavailable, match="complete M3 runtime"):
        sandbox_task_service(request)
