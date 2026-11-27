"""Suite HTTP guards with explicit service/subject doubles, not native suite creation."""

from types import SimpleNamespace
from typing import cast
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from gridcrew_api.app import _register_exception_handlers
from gridcrew_api.evaluation_suite_routes import register_evaluation_suite_routes
from gridcrew_application import AuthenticationMethod, AuthorizationDenied, AuthorizationSubject
from gridcrew_application.evaluation_suites import EvaluationSuiteService
from gridcrew_contracts.assembly import AssetScopeContract, AssetVersionContract
from gridcrew_contracts.evaluation_suites import (
    CreateEvaluationSuite,
    DatasetVersionReference,
    EvaluationSuiteDefinition,
    EvaluationSuiteVersionView,
    EvaluationSuiteView,
)
from gridcrew_domain import ActorType


class Service:
    def __init__(self) -> None:
        self.calls = 0
        self.list_requests: list[tuple[int, UUID | None]] = []

    async def recent(
        self, _: AuthorizationSubject, limit: int, workspace_id: UUID | None
    ) -> tuple[tuple[EvaluationSuiteView, ...], bool]:
        self.list_requests.append((limit, workspace_id))
        return (), False

    async def create(
        self, _: AuthorizationSubject, __: CreateEvaluationSuite, ___: str
    ) -> EvaluationSuiteVersionView:
        self.calls += 1
        raise AuthorizationDenied("Current suite permission denied")


def fixture() -> tuple[TestClient, Service, CreateEvaluationSuite]:
    app, service = FastAPI(), Service()
    app.state.runtime = SimpleNamespace(evaluation_suites=cast(EvaluationSuiteService, service))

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

    register_evaluation_suite_routes(app, subject)
    _register_exception_handlers(app)
    scope = AssetScopeContract(tenant_id=uuid4())
    payload = CreateEvaluationSuite(
        workspace_id=uuid4(),
        business_key="fixture.suite",
        name="Fixture",
        definition=EvaluationSuiteDefinition(
            dataset=DatasetVersionReference(dataset_id=uuid4(), version=1, checksum="b" * 64),
            candidate_position_key="source_cite",
            model_policy=AssetVersionContract(
                kind="model_policy", scope=scope, object_id=uuid4(), version=1, checksum="c" * 64
            ),
            autonomy_policy=AssetVersionContract(
                kind="autonomy_policy", scope=scope, object_id=uuid4(), version=1, checksum="d" * 64
            ),
            environments=(
                AssetVersionContract(
                    kind="connector_environment",
                    scope=scope,
                    object_id=uuid4(),
                    version=1,
                    checksum="e" * 64,
                ),
            ),
        ),
    )
    return TestClient(app), service, payload


def test_missing_idempotency_key_does_not_reach_mutation_service() -> None:
    client, service, payload = fixture()
    with client:
        result = client.post("/api/v1/evaluation-suites", json=payload.model_dump(mode="json"))
    assert result.status_code == 422 and service.calls == 0


@pytest.mark.parametrize("scoped", [False, True])
def test_list_passes_optional_workspace_to_authorized_service(scoped: bool) -> None:
    client, service, _ = fixture()
    workspace_id = uuid4() if scoped else None
    params = {"workspace_id": str(workspace_id)} if scoped else {}
    with client:
        result = client.get("/api/v1/evaluation-suites", params=params)
    assert result.status_code == 200 and result.json() == {"items": [], "has_more": False}
    assert service.list_requests == [(20, workspace_id)]


def test_passed_flag_cannot_be_submitted_with_suite_registration() -> None:
    client, service, payload = fixture()
    with client:
        result = client.post(
            "/api/v1/evaluation-suites",
            json={**payload.model_dump(mode="json"), "passed": True},
            headers={"Idempotency-Key": "fixture-key"},
        )
    assert result.status_code == 422 and service.calls == 0


def test_current_suite_permission_denial_is_preserved() -> None:
    client, service, payload = fixture()
    with client:
        result = client.post(
            "/api/v1/evaluation-suites",
            json=payload.model_dump(mode="json"),
            headers={"Idempotency-Key": "fixture-key"},
        )
    assert result.status_code == 403 and service.calls == 1
