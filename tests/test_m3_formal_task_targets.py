"""Actual target read/service/SQL on declared software ports; no runtime acceptance."""

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from gridcrew_api.app import (
    _platform_subject,
    _register_exception_handlers,
    _register_middleware,
    _register_routes,
)
from gridcrew_application import AuthorizationDenied, InvalidMutation, ResourceNotFound
from gridcrew_contracts.employee_activations import (
    DisableEmployeeRequest,
    RevokeEmployeeReleaseRequest,
)
from gridcrew_observability import create_noop_observability
from gridcrew_persistence.models import AuditEvent, WorkspaceMembership
from sqlalchemy import delete, update

from tests.fixtures.m3_formal_tasks import FormalTaskFixture


def facts(f: FormalTaskFixture) -> tuple[int, ...]:
    return tuple(
        f.count(n)
        for n in (
            "tasks",
            "formal_task_bindings",
            "model_budget_accounts",
            "audit_events",
            "outbox_events",
            "temporal_dispatch_records",
        )
    )


async def test_space_scoped_targets_refer_to_actual_atomic_selection_without_writes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FormalTaskFixture(monkeypatch)
    await f.activate()
    request = await f.formal_request()
    f.iam.workspace_only = True
    f.permission_spaces = {f.spaces[0]}
    before = facts(f)
    value = await f.formal.targets(f.subject, f.spaces[0])
    assert value.scope.tenant_id == f.subject.tenant_id
    assert value.scope.workspace_id == f.spaces[0] and len(value.items) == 1
    item = value.items[0]
    assert (
        item.employee_id,
        item.employee_release_id,
        item.release_checksum,
        item.activation_revision,
    ) == (
        request.employee_id,
        request.employee_release_id,
        request.release_checksum,
        request.activation_revision,
    )
    assert f.bytes.reads == 0 and not f.policy_readers and facts(f) == before
    assert not (await f.formal.targets(f.subject, f.spaces[0], cursor=item.employee_id)).items
    with pytest.raises(AuthorizationDenied):
        await f.formal.targets(f.subject, f.spaces[1])


@pytest.mark.parametrize(
    "action", ["task:create", "digital_employee:read", "employee_release:read"]
)
async def test_each_current_target_permission_filters_before_full_source_reads(
    monkeypatch: pytest.MonkeyPatch,
    action: str,
) -> None:
    f = FormalTaskFixture(monkeypatch)
    await f.activate()
    before = facts(f)
    calls = 0
    original = f.formal_store.verify_target

    async def inspect(*args: Any) -> None:
        nonlocal calls
        calls += 1
        await original(*args)

    monkeypatch.setattr(f.formal_store, "verify_target", inspect)
    f.denied_actions.add(action)
    assert not (await f.formal.targets(f.subject, f.spaces[0])).items
    assert calls == f.bytes.reads == 0 and facts(f) == before


async def test_target_read_follows_explicit_gray_and_stop_but_does_not_create_tasks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FormalTaskFixture(monkeypatch)
    await f.activate()
    first = (await f.formal.targets(f.subject, f.spaces[0])).items[0]
    switch = await f.activation_request(spaces=(f.spaces[0],), left=False)
    await f.governance.change(
        f.subject, f.employee, "rollout", switch, expected_version=2, key="target-gray"
    )
    second = (await f.formal.targets(f.subject, f.spaces[0])).items[0]
    assert second.employee_release_id != first.employee_release_id
    assert second.activation_revision == first.activation_revision + 1
    current = await f.activation_request(spaces=(f.spaces[0],), left=False)
    await f.governance.change(
        f.subject,
        f.employee,
        "disable",
        DisableEmployeeRequest(
            reason="停止本空间的新建任务", stop_employee=False, targets=current.targets
        ),
        expected_version=3,
        key="target-stop",
    )
    assert not (await f.formal.targets(f.subject, f.spaces[0])).items
    assert (await f.formal.targets(f.subject, f.spaces[1])).items[
        0
    ].employee_release_id == first.employee_release_id
    assert f.count("formal_task_bindings") == 0 and f.bytes.reads == 0


async def test_current_membership_and_original_publication_sources_are_required(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FormalTaskFixture(monkeypatch)
    await f.activate()
    with f.sql.engine.begin() as db:
        db.execute(
            update(WorkspaceMembership)
            .where(
                WorkspaceMembership.workspace_id == f.spaces[0],
            )
            .values(status="disabled")
        )
    with pytest.raises(AuthorizationDenied):
        await f.formal.targets(f.subject, f.spaces[0])
    with f.sql.engine.begin() as db:
        db.execute(delete(AuditEvent))
    with pytest.raises(InvalidMutation):
        await f.formal.targets(f.subject, f.spaces[1])
    assert f.bytes.reads == 0 and f.count("formal_task_bindings") == 0


async def test_revoked_release_and_foreign_workspace_are_not_returned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FormalTaskFixture(monkeypatch)
    await f.activate()
    item = (await f.formal.targets(f.subject, f.spaces[0])).items[0]
    await f.governance.change(
        f.subject,
        f.employee,
        "revoke",
        RevokeEmployeeReleaseRequest(
            candidate_checksum=item.release_checksum, reason="撤销当前版本"
        ),
        expected_version=2,
        key="target-revoke",
        release=item.employee_release_id,
    )
    assert not (await f.formal.targets(f.subject, f.spaces[0])).items
    with pytest.raises(ResourceNotFound):
        await f.formal.targets(f.subject, uuid4())


async def test_target_permission_change_during_source_read_discards_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FormalTaskFixture(monkeypatch)
    await f.activate()
    original = f.formal_store.verify_target

    async def withdraw(*args: Any) -> None:
        await original(*args)
        f.denied_actions.add("task:create")

    monkeypatch.setattr(f.formal_store, "verify_target", withdraw)
    with pytest.raises(AuthorizationDenied, match="changed during"):
        await f.formal.targets(f.subject, f.spaces[0])
    assert f.bytes.reads == 0 and f.count("formal_task_bindings") == 0


async def test_actual_target_route_is_private_for_success_denial_and_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FormalTaskFixture(monkeypatch)
    await f.activate()
    app = FastAPI()
    app.state.runtime = SimpleNamespace(observability=create_noop_observability())
    app.state.settings = SimpleNamespace(api_maintenance_mode=False)
    _register_exception_handlers(app)
    _register_middleware(app)
    _register_routes(app)

    async def subject() -> Any:
        return f.subject

    app.dependency_overrides[_platform_subject] = subject
    monkeypatch.setattr("gridcrew_api.app.formal_task_service", lambda request: f.formal)
    path = f"/api/v1/workspaces/{f.spaces[0]}/formal-task-targets"
    before = facts(f)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get(path)
        assert response.status_code == 200 and len(response.json()["items"]) == 1
        for parameters in ({"limit": 0}, {"limit": 101}, {"cursor": "invalid"}):
            failed = await client.get(path, params=parameters)
            assert failed.status_code == 422 and failed.headers["cache-control"] == "no-store"
        f.denied_actions.add("workspace:read")
        denied = await client.get(path)
        assert denied.status_code == 403 and denied.headers["cache-control"] == "no-store"
        assert (
            response.headers["cache-control"] == "no-store" and "Cookie" in response.headers["vary"]
        )
    assert facts(f) == before and f.bytes.reads == 0
