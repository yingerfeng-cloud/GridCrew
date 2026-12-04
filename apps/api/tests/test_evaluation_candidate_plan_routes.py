"""Read-only preview HTTP guards with explicit service/subject doubles."""

from types import SimpleNamespace
from typing import cast
from uuid import UUID, uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from gridcrew_api.app import _register_exception_handlers
from gridcrew_api.evaluation_candidate_plan_routes import register_evaluation_candidate_plan_routes
from gridcrew_application import AuthenticationMethod, AuthorizationDenied, AuthorizationSubject
from gridcrew_application.evaluation_candidate_plans import CandidateEvaluationPlanService
from gridcrew_contracts.evaluation_candidate_plans import (
    CandidateEvaluationPlanView,
    PreviewCandidateEvaluation,
)
from gridcrew_domain import ActorType


class Service:
    calls = 0

    async def preview(
        self, _: AuthorizationSubject, __: UUID, ___: PreviewCandidateEvaluation
    ) -> CandidateEvaluationPlanView:
        self.calls += 1
        raise AuthorizationDenied("Current evaluation source permission denied")


def fixture() -> tuple[TestClient, Service, dict[str, object]]:
    app, service = FastAPI(), Service()
    app.state.runtime = SimpleNamespace(
        evaluation_candidate_plans=cast(CandidateEvaluationPlanService, service)
    )

    async def subject() -> AuthorizationSubject:
        return AuthorizationSubject(
            uuid4(),
            ActorType.HUMAN,
            AuthenticationMethod.BROWSER_SESSION,
            uuid4(),
            "software",
            "software",
            "a" * 32,
        )

    register_evaluation_candidate_plan_routes(app, subject)
    _register_exception_handlers(app)
    payload = PreviewCandidateEvaluation(
        candidate_checksum="a" * 64, suite_id=uuid4(), suite_version=1, suite_checksum="b" * 64
    )
    return TestClient(app), service, payload.model_dump(mode="json")


def test_preview_never_accepts_client_claimed_pass_or_execution_identity() -> None:
    client, service, payload = fixture()
    with client:
        for field in ("passed", "evaluation_principal_id", "configuration_status"):
            response = client.post(
                f"/api/v1/employee-releases/{uuid4()}/evaluation-previews",
                json={**payload, field: True},
            )
            assert response.status_code == 422
    assert service.calls == 0


def test_preview_rejects_coerced_versions_before_inspection() -> None:
    client, service, payload = fixture()
    with client:
        for version in (True, "1", 0):
            response = client.post(
                f"/api/v1/employee-releases/{uuid4()}/evaluation-previews",
                json={**payload, "suite_version": version},
            )
            assert response.status_code == 422
    assert service.calls == 0


def test_current_permission_denial_is_preserved_without_dispatch_success() -> None:
    client, service, payload = fixture()
    with client:
        response = client.post(
            f"/api/v1/employee-releases/{uuid4()}/evaluation-previews", json=payload
        )
    assert response.status_code == 403 and service.calls == 1
