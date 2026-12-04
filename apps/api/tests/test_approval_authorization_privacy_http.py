"""Real approval read handlers and SQL projections over synthetic decided rows.

The human decision uses actual IAM and decision production. Only SQL row lookup
and authentication are software ports; no original service is contacted.
"""

from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import httpx
import pytest
from gridcrew_api import create_app
from gridcrew_api.app import _platform_subject
from gridcrew_application import (
    AuthenticationMethod,
    TaskCommandService,
    TaskRecord,
    TaskStore,
)
from gridcrew_contracts.approval_authorizations import HumanDecision
from gridcrew_domain import ActorType
from gridcrew_persistence.models import Approval, ApprovalDecision, ApprovalRound
from gridcrew_persistence.task_commands import SqlTaskCommandStore
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from apps.api.tests.test_app import FakeRuntime, settings
from tests.fixtures.m3_approval_authorizations import approval_authorization_fixture
from tests.test_m3_approval_authorization_boundaries import assert_no_private_iam


class ApprovalReadRows:
    def __init__(self, fixture: Any) -> None:
        self.f = fixture.f
        self.queries = 0

    def __call__(self) -> "ApprovalReadRows":
        return self

    async def __aenter__(self) -> "ApprovalReadRows":
        return self

    async def __aexit__(self, *_: object) -> None:
        pass

    async def scalar(self, query: Any) -> Any:
        self.queries += 1
        value = await self.f.scalar(query)
        params = query.compile().params
        if value is not None:
            for key in ("tenant_id_1", "task_id_1", "id_1", "command_id_1"):
                if key in params and getattr(value, key.rsplit("_", 1)[0]) != params[key]:
                    return None
        return value

    async def scalars(self, query: Any) -> Any:
        self.queries += 1
        model = query.column_descriptions[0]["entity"]
        params = query.compile().params
        if model is Approval:
            rows = [
                row
                for row in self.f.approvals.values()
                if row.tenant_id == params["tenant_id_1"]
                and any(
                    item.approval_id == row.id
                    and item.approver_principal_id == params["approver_principal_id_1"]
                    for item in self.f.rounds.values()
                )
            ]
        elif model in {ApprovalRound, ApprovalDecision}:
            candidates = self.f.rounds.values() if model is ApprovalRound else self.f.decisions
            rows = [
                row
                for row in candidates
                if (row.tenant_id, row.approval_id)
                == (params["tenant_id_1"], params["approval_id_1"])
            ]
        else:
            raise AssertionError("Unexpected approval HTTP software SQL query")
        return SimpleNamespace(all=lambda: rows)

    async def get_task(self, tenant_id: UUID, task_id: UUID) -> TaskRecord | None:
        task = self.f.task
        if (task.tenant_id, task.id) != (tenant_id, task_id):
            return None
        return TaskRecord(
            id=task.id,
            tenant_id=task.tenant_id,
            business_key="synthetic-original-approval",
            organization_id=task.organization_id,
            workspace_id=task.workspace_id,
            requester_principal_id=task.requester_principal_id,
            owner_principal_id=task.owner_principal_id,
            employee_release_id=task.employee_release_id,
            goal="Read the original synthetic approval",
            risk_level=task.risk_level,
            input_manifest=task.input_manifest,
            input_digest=task.input_digest,
            version=task.version,
            created_at=task.created_at or datetime.now(UTC),
            dispatch_id=UUID(int=111),
            dispatch_status="acknowledged",
            inputs=(),
            deliverables=(),
            execution=None,
        )


def application(fixture: Any) -> tuple[Any, ApprovalReadRows]:
    rows = ApprovalReadRows(fixture)
    runtime = FakeRuntime()
    runtime.task_commands = TaskCommandService(
        fixture.authorization,
        cast(TaskStore, rows),
        SqlTaskCommandStore(cast(async_sessionmaker[AsyncSession], rows)),
    )
    subject = replace(
        fixture.f.collector,
        principal_id=fixture.command.actor_id,
        actor_type=ActorType.HUMAN,
        authentication_method=AuthenticationMethod.BROWSER_SESSION,
    )
    app = create_app(settings(), runtime_override=runtime)
    app.dependency_overrides[_platform_subject] = lambda: subject
    return app, rows


@pytest.mark.parametrize(
    "decision", ["approved", "rejected", "changes_requested", "conditionally_approved"]
)
@pytest.mark.parametrize("extra_private_fields", [False, True])
async def test_approval_detail_list_and_receipt_never_serialize_original_iam(
    monkeypatch: pytest.MonkeyPatch,
    decision: HumanDecision,
    extra_private_fields: bool,
) -> None:
    f = await approval_authorization_fixture(monkeypatch, decision=decision)
    if extra_private_fields:
        f.decision.authorization_result = {
            **f.decision.authorization_result,
            "unrecognized_private_material": f.envelope.model_dump(mode="json"),
            "synthetic_private_sentinel": "private-approval-original-never-http",
        }
    app, rows = application(f)
    paths = (
        "/api/v1/approvals",
        f"/api/v1/approvals/{f.message.approval_id}",
        f"/api/v1/tasks/{f.message.task_id}/commands/{f.message.command_id}/receipt",
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client,
    ):
        responses = [await client.get(path) for path in paths]
    for response in responses:
        assert response.status_code == 200
        assert_no_private_iam(response.text, f)
        assert "private-approval-original-never-http" not in response.text
    assert responses[0].json()["items"][0]["rounds"][0]["decision"] == decision
    assert responses[1].json()["rounds"][0]["decision"] == decision
    assert responses[2].json()["phase"] == "completed"
    assert responses[2].json()["result_code"] == decision
    assert rows.queries >= 7


@pytest.mark.parametrize("endpoint", ["list", "detail", "receipt"])
async def test_historical_http_requires_current_reader_even_with_original_allowed_iam(
    monkeypatch: pytest.MonkeyPatch, endpoint: str
) -> None:
    f = await approval_authorization_fixture(monkeypatch)
    app, _ = application(f)

    async def no_membership(**_: Any) -> None:
        return None

    monkeypatch.setattr(f.iam, "load", no_membership)
    path = {
        "list": "/api/v1/approvals",
        "detail": f"/api/v1/approvals/{f.message.approval_id}",
        "receipt": f"/api/v1/tasks/{f.message.task_id}/commands/{f.message.command_id}/receipt",
    }[endpoint]
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client,
    ):
        response = await client.get(path)
    assert response.status_code == (200 if endpoint == "list" else 403)
    if endpoint == "list":
        assert response.json()["items"] == []
    assert_no_private_iam(response.text, f)
