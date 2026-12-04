"""Actual HTTP/identity/eligibility code with SQL/IAM/deployment/corpus doubles."""

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from gridcrew_api.app import _register_exception_handlers
from gridcrew_api.evaluation_run_routes import register_evaluation_run_routes
from gridcrew_application import AuthorizationSubject
from gridcrew_persistence.models import Task, TemporalDispatchRecord

from tests.fixtures.m3_human_assignments import HumanAssignmentFixture


def client_for(f: HumanAssignmentFixture) -> TestClient:
    app = FastAPI()
    app.state.runtime = SimpleNamespace(evaluation_run_authority=f.authority)

    async def subject() -> AuthorizationSubject:
        return f.subject

    register_evaluation_run_routes(app, subject)
    _register_exception_handlers(app)
    return TestClient(app)


async def test_check_returns_exact_scoped_selection_without_creating_tasks_or_approval() -> None:
    f = HumanAssignmentFixture()
    before = {k: len(v) for k, v in f.rows.items()}, f.reads, f.uploads
    with client_for(f) as client:
        result = client.post(
            f"/api/v1/employee-releases/{f.request_run.release_id}/approval-assignments/check",
            json={
                "candidate_checksum": f.request_run.candidate_checksum,
                "human_approval": f.assignment.model_dump(mode="json"),
            },
        )
    assert result.status_code == 200, result.text
    assert result.headers["cache-control"] == "no-store" and result.headers["vary"] == "Cookie"
    assert result.json()["human_approval"] == f.assignment.model_dump(mode="json")
    assert result.json()["status"] == "eligible_at_check"
    assert result.json()["workspace_id"] == str(f.workspace.id)
    assert before == ({k: len(v) for k, v in f.rows.items()}, f.reads, f.uploads)


@pytest.mark.parametrize("change", ["candidate", "caller", "human", "self", "claim"])
async def test_check_cannot_be_used_to_bypass_current_permissions_or_grant_approval(
    change: str,
) -> None:
    f = HumanAssignmentFixture()
    payload: dict[str, object] = {
        "candidate_checksum": f.request_run.candidate_checksum,
        "human_approval": f.assignment.model_dump(mode="json"),
    }
    if change == "candidate":
        payload["candidate_checksum"] = "f" * 64
    elif change == "caller":
        f.denied_actions.add("evaluation:run")
    elif change == "human":
        f.denied_human_actions.add((f.primary, "approval:decide"))
    elif change == "self":
        payload["human_approval"] = {"approver_principal_id": str(f.subject.principal_id)}
    else:
        payload["approved"] = True
    with client_for(f) as client:
        result = client.post(
            f"/api/v1/employee-releases/{f.request_run.release_id}/approval-assignments/check",
            json=payload,
        )
    assert result.status_code == (422 if change in {"candidate", "claim"} else 403)
    assert "human_approval" not in result.json()
    assert not f.rows.get(Task) and not f.rows.get(TemporalDispatchRecord)
