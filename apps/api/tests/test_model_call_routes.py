"""HTTP pagination/envelope guards with an explicit history service double."""

from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from gridcrew_api.app import _register_exception_handlers
from gridcrew_api.model_call_routes import register_model_call_routes
from gridcrew_application import AuthenticationMethod, AuthorizationDenied, AuthorizationSubject
from gridcrew_contracts.model_call_views import TaskModelCallList, TaskModelReceiptList
from gridcrew_domain import ActorType


class Service:
    def __init__(self) -> None:
        self.seen: list[tuple[object, ...]] = []
        self.deny = False

    async def calls(
        self, subject: AuthorizationSubject, task: UUID, limit: int, cursor: UUID | None
    ) -> TaskModelCallList:
        self.seen.append((subject, task, limit, cursor))
        if self.deny:
            raise AuthorizationDenied("History permission revoked")
        return TaskModelCallList(tenant_id=subject.tenant_id, task_id=task, items=())

    async def receipts(
        self, subject: AuthorizationSubject, task: UUID, call: UUID, limit: int, cursor: UUID | None
    ) -> TaskModelReceiptList:
        self.seen.append((subject, task, call, limit, cursor))
        if self.deny:
            raise AuthorizationDenied("History permission revoked")
        return TaskModelReceiptList(
            tenant_id=subject.tenant_id, task_id=task, call_id=call, items=()
        )


def fixture() -> tuple[TestClient, Service, AuthorizationSubject]:
    app, service = FastAPI(), Service()
    subject = AuthorizationSubject(
        uuid4(),
        ActorType.HUMAN,
        AuthenticationMethod.BROWSER_SESSION,
        uuid4(),
        "software",
        "software",
        "a" * 32,
    )

    async def dependency() -> AuthorizationSubject:
        return subject

    app.state.runtime = SimpleNamespace(model_calls=service)
    register_model_call_routes(app, dependency)
    _register_exception_handlers(app)
    return TestClient(app), service, subject


@pytest.mark.parametrize("kind", ["calls", "receipts"])
def test_history_returns_only_scoped_no_store_page_and_passes_exact_cursor(kind: str) -> None:
    client, service, subject = fixture()
    task, call, cursor = uuid4(), uuid4(), uuid4()
    path = f"/api/v1/tasks/{task}/model-calls" + (f"/{call}/receipts" if kind == "receipts" else "")
    with client:
        result = client.get(path, params={"cursor": str(cursor), "limit": 7})
    assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
    assert result.json()["items"] == [] and result.json()["task_id"] == str(task)
    assert (
        service.seen == [(subject, task, call, 7, cursor)]
        if kind == "receipts"
        else service.seen == [(subject, task, 7, cursor)]
    )


@pytest.mark.parametrize("kind", ["calls", "receipts"])
@pytest.mark.parametrize("query", ["limit=0", "limit=51", "cursor=invalid"])
def test_invalid_page_does_not_reach_history_store(kind: str, query: str) -> None:
    client, service, _ = fixture()
    path = f"/api/v1/tasks/{uuid4()}/model-calls" + (
        f"/{uuid4()}/receipts" if kind == "receipts" else ""
    )
    with client:
        result = client.get(path + "?" + query)
    assert result.status_code == 422 and service.seen == []


@pytest.mark.parametrize("kind", ["calls", "receipts"])
def test_permission_denial_remains_a_denial_without_fabricated_empty_page(kind: str) -> None:
    client, service, _ = fixture()
    service.deny = True
    path = f"/api/v1/tasks/{uuid4()}/model-calls" + (
        f"/{uuid4()}/receipts" if kind == "receipts" else ""
    )
    with client:
        result = client.get(path)
    assert result.status_code == 403 and "items" not in result.json()
