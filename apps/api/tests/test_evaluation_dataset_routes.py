"""Dataset HTTP guards with explicit service/subject doubles, not native dataset creation."""

from types import SimpleNamespace
from typing import cast
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from gridcrew_api.app import _register_exception_handlers
from gridcrew_api.evaluation_dataset_routes import register_evaluation_dataset_routes
from gridcrew_application import AuthenticationMethod, AuthorizationDenied, AuthorizationSubject
from gridcrew_application.evaluation_datasets import EvaluationDatasetService
from gridcrew_contracts.evaluation_datasets import (
    CreateEvaluationDataset,
    EvaluationDatasetVersionView,
    EvaluationFixtureBinding,
)
from gridcrew_domain import ActorType


class Service:
    def __init__(self) -> None:
        self.calls = 0

    async def create(
        self, _: AuthorizationSubject, __: CreateEvaluationDataset, ___: str
    ) -> EvaluationDatasetVersionView:
        self.calls += 1
        raise AuthorizationDenied("Current dataset permission denied")


def fixture() -> tuple[TestClient, Service, CreateEvaluationDataset]:
    app, service = FastAPI(), Service()
    app.state.runtime = SimpleNamespace(evaluation_datasets=cast(EvaluationDatasetService, service))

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

    register_evaluation_dataset_routes(app, subject)
    _register_exception_handlers(app)
    payload = CreateEvaluationDataset(
        workspace_id=uuid4(),
        business_key="fixture.dataset",
        name="Fixture",
        fixtures=tuple(
            EvaluationFixtureBinding(
                fixture_key=f"fixture.{i}", source_version=1, source_registration_id=uuid4()
            )
            for i in range(20)
        ),
    )
    return TestClient(app), service, payload


def test_missing_idempotency_key_does_not_reach_mutation_service() -> None:
    client, service, payload = fixture()
    with client:
        result = client.post("/api/v1/evaluation-datasets", json=payload.model_dump(mode="json"))
    assert result.status_code == 422 and service.calls == 0


def test_passed_flag_cannot_be_submitted_with_dataset_registration() -> None:
    client, service, payload = fixture()
    with client:
        result = client.post(
            "/api/v1/evaluation-datasets",
            json={**payload.model_dump(mode="json"), "passed": True},
            headers={"Idempotency-Key": "fixture-key"},
        )
    assert result.status_code == 422 and service.calls == 0


def test_current_dataset_permission_denial_is_preserved() -> None:
    client, service, payload = fixture()
    with client:
        result = client.post(
            "/api/v1/evaluation-datasets",
            json=payload.model_dump(mode="json"),
            headers={"Idempotency-Key": "fixture-key"},
        )
    assert result.status_code == 403 and service.calls == 1
