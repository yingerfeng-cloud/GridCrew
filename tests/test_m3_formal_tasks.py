"""Actual formal Task service/SQL on declared software ports; not runtime acceptance."""

from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from gridcrew_api.app import (
    _platform_subject,
    _register_exception_handlers,
    _register_middleware,
    _register_routes,
)
from gridcrew_application import (
    AuthorizationDenied,
    IdempotencyConflict,
    InvalidMutation,
    MutationMetadata,
    ResourceConflict,
    ResourceNotFound,
    StartDispatch,
)
from gridcrew_application.formal_tasks import FormalTaskUnavailable
from gridcrew_contracts.employee_activations import (
    DisableEmployeeRequest,
    RevokeEmployeeReleaseRequest,
)
from gridcrew_domain import ActorType
from gridcrew_observability import create_noop_observability
from gridcrew_persistence.assembly_models import (
    EmployeeActivationEvent,
)
from gridcrew_persistence.formal_task_models import FormalTaskBinding
from gridcrew_persistence.formal_task_sources import (
    formal_task_start_source,
    read_formal_task_binding,
    require_current_formal_task,
    require_formal_requester,
)
from gridcrew_persistence.model_budget_models import (
    ModelBudgetAccount,
    ModelBudgetPool,
    ModelBudgetTaskBinding,
)
from gridcrew_persistence.models import (
    AuditEvent,
    Organization,
    OutboxEvent,
    Position,
    Task,
    TemporalDispatchRecord,
    WorkspaceMembership,
)
from gridcrew_persistence.tasks import SqlTaskStore
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from tests.fixtures.m3_formal_tasks import FormalTaskFixture


def counts(f: FormalTaskFixture) -> dict[str, int]:
    models = (
        Task,
        FormalTaskBinding,
        ModelBudgetTaskBinding,
        ModelBudgetAccount,
        TemporalDispatchRecord,
        AuditEvent,
        OutboxEvent,
    )
    with f.sql.engine.connect() as db:
        return {
            model.__tablename__: db.execute(select(func.count()).select_from(model)).scalar_one()
            for model in models
        }


async def test_formal_task_atomically_keeps_original_sources_and_replays(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FormalTaskFixture(monkeypatch)
    await f.activate()
    request = await f.formal_request()
    record = await f.formal.create(f.subject, request, "formal-first")
    assert record.employee_release_id == request.employee_release_id
    assert record.dispatch_status == "pending" and record.inputs
    async with f.sessions() as session:
        task = await session.get(Task, record.id)
        assert task is not None
        doc = await read_formal_task_binding(session, task)
    assert doc.request == request and doc.input_manifest.purpose == "formal"
    assert (
        doc.input_manifest.execution_principal_id
        == f.right.candidate.receipt.snapshot.employee.principal_id
    )
    replay = await f.formal.create(f.subject, request, "formal-first")
    assert replay == record


async def test_formal_release_qualification_reads_original_binding_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FormalTaskFixture(monkeypatch)
    await f.activate()
    request = await f.formal_request()
    record = await f.formal.create(f.subject, request, "formal-qualification")
    calls = []

    async with f.sessions() as session:
        task = await session.get(Task, record.id)
        assert task is not None
        expected = await read_formal_task_binding(session, task)

        async def track_read(current_session: AsyncSession, current_task: Task) -> Any:
            calls.append(current_task.id)
            return await read_formal_task_binding(current_session, current_task)

        monkeypatch.setattr(
            "gridcrew_persistence.formal_task_sources.read_formal_task_binding", track_read
        )
        assert await require_current_formal_task(session, task) == expected

    assert calls == [record.id]


async def test_gray_switch_preserves_old_bound_use_and_new_selection_is_explicit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FormalTaskFixture(monkeypatch)
    await f.activate()
    original = await f.formal_request()
    record = await f.formal.create(f.subject, original, "before-gray")
    switch = await f.activation_request(spaces=(f.spaces[0],), left=False)
    await f.governance.change(
        f.subject, f.employee, "rollout", switch, expected_version=2, key="gray-for-new-task"
    )
    current = await f.qualification.get_release_qualification(
        f.subject.tenant_id, original.employee_release_id, workspace_id=f.spaces[0]
    )
    assert current is not None and current.facts.activated_workspace_id is None
    bound = await f.qualification.get_release_qualification(
        f.subject.tenant_id,
        original.employee_release_id,
        workspace_id=f.spaces[0],
        task_id=record.id,
    )
    assert bound is not None and bound.facts.activated_workspace_id == f.spaces[0]
    with pytest.raises(ResourceConflict):
        await f.formal.create(
            f.subject, original.model_copy(update={"business_key": "stale"}), "new-stale"
        )
    next_request = await f.formal_request(key="after-gray")
    newer = await f.formal.create(f.subject, next_request, "after-gray")
    assert newer.employee_release_id != record.employee_release_id
    async with f.sessions() as session:
        newer_task = await session.get(Task, newer.id)
        old_task = await session.get(Task, record.id)
        assert newer_task is not None and old_task is not None
        old_binding = await require_current_formal_task(session, old_task)
        new_binding = await require_current_formal_task(session, newer_task)
        assert new_binding.round_account_id == old_binding.round_account_id
    assert (await f.formal.create(f.subject, original, "before-gray")).id == record.id


async def test_denied_create_and_global_stop_do_not_issue_new_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FormalTaskFixture(monkeypatch)
    await f.activate()
    request = await f.formal_request()
    f.denied_actions.add("task:create")
    with pytest.raises(AuthorizationDenied):
        await f.formal.create(f.subject, request, "denied")
    f.denied_actions.clear()
    record = await f.formal.create(f.subject, request, "before-stop")
    await f.governance.change(
        f.subject,
        f.employee,
        "disable",
        DisableEmployeeRequest(reason="停止新的使用"),
        expected_version=2,
        key="stop-after-task",
    )
    qualified = await f.qualification.get_release_qualification(
        f.subject.tenant_id,
        request.employee_release_id,
        workspace_id=f.spaces[0],
        task_id=record.id,
    )
    assert qualified is None
    assert (await f.formal.create(f.subject, request, "before-stop")).id == record.id


@pytest.mark.parametrize(
    "action",
    [
        "task:create",
        "artifact:read",
        "artifact:download",
        "model_policy:read",
        "employee_release:read",
        "digital_employee:read",
        "workspace:read",
    ],
)
async def test_each_creation_source_permission_precedes_writes_and_byte_reads(
    monkeypatch: pytest.MonkeyPatch,
    action: str,
) -> None:
    f = FormalTaskFixture(monkeypatch)
    await f.activate()
    request = await f.formal_request()
    before = counts(f)
    f.denied_actions.add(action)
    with pytest.raises(AuthorizationDenied):
        await f.formal.create(f.subject, request, "source-denied")
    assert counts(f) == before and f.bytes.reads == 0


async def test_one_key_cannot_change_inputs_or_budget_group(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FormalTaskFixture(monkeypatch)
    await f.activate()
    request = await f.formal_request()
    await f.formal.create(f.subject, request, "fixed-request")
    before = counts(f)
    for changed in (
        request.model_copy(update={"budget_round_key": "another-round"}),
        request.model_copy(update={"sources": ()}),
    ):
        with pytest.raises(IdempotencyConflict):
            await f.formal.create(f.subject, changed, "fixed-request")
    assert counts(f) == before


async def test_legacy_writer_cannot_reuse_the_formal_request_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gridcrew_persistence.models import EmployeeRelease

    f = FormalTaskFixture(monkeypatch)
    await f.activate()
    request = await f.formal_request()
    record = await f.formal.create(f.subject, request, "shared-versioned-key")
    async with f.sessions() as session:
        task = await session.get(Task, record.id)
        release = await session.get(EmployeeRelease, record.employee_release_id)
        assert task is not None and release is not None
        source = await formal_task_start_source(session, task, release)
    permissions = await f.formal.permissions(f.subject)
    before = counts(f)
    with pytest.raises(IdempotencyConflict):
        await SqlTaskStore(f.sessions).create_task(
            context=permissions.context,
            source=source,
            business_key="another-contract",
            goal=request.goal,
            risk_level="low",
            input_manifest={"schema_version": 1},
            input_digest="a" * 64,
            metadata=MutationMetadata(
                "task:create",
                "shared-versioned-key",
                "f" * 64,
                permissions.context.policy_versions,
            ),
        )
    assert counts(f) == before


async def test_target_scope_is_authorized_before_detailed_selection_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FormalTaskFixture(monkeypatch)
    await f.activate()
    request = await f.formal_request()
    other_org = uuid4()
    with f.sql.engine.begin() as db:
        db.execute(
            f.sql.schema.tables[Organization.__tablename__].insert(),
            {
                "id": other_org,
                "tenant_id": f.subject.tenant_id,
                "status": "active",
                "business_key": "other-org",
                "name": "另一个软件组织",
                "version": 1,
            },
        )
        db.execute(update(Position).values(organization_id=other_org))
    before = counts(f)
    detailed = 0
    original = f.formal_store.source

    async def inspect_source(*args: Any) -> Any:
        nonlocal detailed
        detailed += 1
        return await original(*args)

    monkeypatch.setattr(f.formal_store, "source", inspect_source)
    with pytest.raises(ResourceNotFound, match="actual workspace"):
        await f.formal.create(f.subject, request, "other-organization")
    assert detailed == 0 and f.bytes.reads == 0 and counts(f) == before


async def test_space_operator_can_create_for_its_actual_employee_membership(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FormalTaskFixture(monkeypatch)
    await f.activate()
    request = await f.formal_request()
    f.iam.workspace_only = True
    f.permission_spaces = {f.spaces[0]}
    record = await f.formal.create(f.subject, request, "space-scoped-operator")
    assert record.workspace_id == f.spaces[0]
    assert f.policy_readers and set(f.policy_readers) == {
        f.right.candidate.receipt.snapshot.employee.principal_id
    }


async def test_missing_pool_does_not_create_partial_facts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FormalTaskFixture(monkeypatch)
    await f.activate()
    request = await f.formal_request()
    with f.sql.engine.begin() as db:
        db.execute(delete(ModelBudgetPool))
    before = counts(f)
    with pytest.raises(ResourceNotFound):
        await f.formal.create(f.subject, request, "no-pool")
    assert counts(f) == before


async def test_outbox_failure_rolls_back_task_pin_round_and_start_intent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FormalTaskFixture(monkeypatch)
    await f.activate()
    request = await f.formal_request()
    before = counts(f)

    async def fail(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("Explicit failed atomic Task Outbox port")

    monkeypatch.setattr("gridcrew_persistence.formal_tasks.append_change", fail)
    with pytest.raises(RuntimeError, match="atomic"):
        await f.formal.create(f.subject, request, "rolled-back")
    assert counts(f) == before


async def test_last_fence_rejects_withdrawn_authority(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FormalTaskFixture(monkeypatch)
    await f.activate()
    request = await f.formal_request()
    before = counts(f)
    original = f.formal.qualify
    calls = 0

    async def withdraw(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 2:
            f.denied_actions.add("task:create")
        return await original(*args, **kwargs)

    monkeypatch.setattr(f.formal, "qualify", withdraw)
    with pytest.raises(AuthorizationDenied):
        await f.formal.create(f.subject, request, "withdraw-at-commit")
    assert calls == 2 and counts(f) == before


@pytest.mark.parametrize(
    "damage",
    [
        "binding_hash",
        "request_body",
        "task_input",
        "activation_event",
        "activation_audit",
        "publication_audit",
        "budget_binding",
    ],
)
async def test_original_source_corruption_cannot_be_reused(
    monkeypatch: pytest.MonkeyPatch,
    damage: str,
) -> None:
    f = FormalTaskFixture(monkeypatch)
    await f.activate()
    request = await f.formal_request()
    record = await f.formal.create(f.subject, request, "corruption")
    async with f.sessions() as session:
        task = await session.get(Task, record.id)
        assert task is not None
        binding = await read_formal_task_binding(session, task)
    with f.sql.engine.begin() as db:
        if damage == "binding_hash":
            db.execute(update(FormalTaskBinding).values(checksum="0" * 64))
        elif damage == "request_body":
            db.execute(update(FormalTaskBinding).values(document={"schema_version": 1}))
        elif damage == "task_input":
            db.execute(update(Task).where(Task.id == record.id).values(input_digest="0" * 64))
        elif damage == "activation_event":
            db.execute(
                delete(EmployeeActivationEvent).where(
                    EmployeeActivationEvent.id == binding.activation_event_id
                )
            )
        elif damage == "budget_binding":
            db.execute(
                update(ModelBudgetTaskBinding)
                .where(ModelBudgetTaskBinding.task_id == record.id)
                .values(round_account_id=UUID(int=12))
            )
        else:
            object_type = (
                "employee_activation_operation"
                if damage == "activation_audit"
                else "employee_publication_operation"
            )
            db.execute(delete(AuditEvent).where(AuditEvent.object_type == object_type))
    with pytest.raises(InvalidMutation):
        await f.formal.create(f.subject, request, "corruption")


async def test_selected_space_stop_and_removed_membership_block_later_use(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FormalTaskFixture(monkeypatch)
    await f.activate()
    request = await f.formal_request()
    record = await f.formal.create(f.subject, request, "space-stop")
    current = await f.activation_request(spaces=(f.spaces[0],))
    await f.governance.change(
        f.subject,
        f.employee,
        "disable",
        DisableEmployeeRequest(reason="仅停止本空间", stop_employee=False, targets=current.targets),
        expected_version=2,
        key="space-stop",
    )
    async with f.sessions() as session:
        task = await session.get(Task, record.id)
        assert task is not None
        with pytest.raises(InvalidMutation):
            await require_current_formal_task(session, task)
    other = await f.qualification.get_release_qualification(
        f.subject.tenant_id, request.employee_release_id, workspace_id=f.spaces[1]
    )
    assert other is not None and other.facts.activated_workspace_id == f.spaces[1]
    with f.sql.engine.begin() as db:
        db.execute(
            update(WorkspaceMembership)
            .where(WorkspaceMembership.workspace_id == f.spaces[1])
            .values(status="disabled")
        )
    other = await f.qualification.get_release_qualification(
        f.subject.tenant_id, request.employee_release_id, workspace_id=f.spaces[1]
    )
    assert other is not None and other.facts.activated_workspace_id is None


async def test_revocation_preserves_original_task_but_denies_new_use(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FormalTaskFixture(monkeypatch)
    await f.activate()
    request = await f.formal_request()
    record = await f.formal.create(f.subject, request, "before-revocation")
    await f.governance.change(
        f.subject,
        f.employee,
        "revoke",
        RevokeEmployeeReleaseRequest(
            candidate_checksum=request.release_checksum, reason="撤销本版本"
        ),
        expected_version=2,
        key="revoke-formal",
        release=request.employee_release_id,
    )
    async with f.sessions() as session:
        task = await session.get(Task, record.id)
        assert task is not None
        original = await read_formal_task_binding(session, task)
        assert original.request.employee_release_id == record.employee_release_id
        with pytest.raises(InvalidMutation):
            await require_current_formal_task(session, task)
    assert (await f.formal.create(f.subject, request, "before-revocation")).id == record.id


async def test_original_requester_permission_is_checked_again_for_actual_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FormalTaskFixture(monkeypatch)
    await f.activate()
    request = await f.formal_request()
    record = await f.formal.create(f.subject, request, "requester-live")
    async with f.sessions() as session:
        task = await session.get(Task, record.id)
        assert task is not None
        await require_formal_requester(session, task, f.iam.authorization, "source", "a" * 32)
        f.denied_actions.add("task:create")
        with pytest.raises(AuthorizationDenied):
            await require_formal_requester(session, task, f.iam.authorization, "source", "a" * 32)


async def test_formal_creation_timeout_keeps_original_retry_semantics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    f = FormalTaskFixture(monkeypatch)
    await f.activate()
    request = await f.formal_request()
    before = counts(f)

    async def wait(*args: Any) -> Any:
        await asyncio.Future()

    monkeypatch.setattr(f.formal_store, "source", wait)
    monkeypatch.setattr("gridcrew_application.formal_tasks.CREATION_SECONDS", 0.01)
    with pytest.raises(FormalTaskUnavailable, match="same original request"):
        await f.formal.create(f.subject, request, "timeout-original")
    assert counts(f) == before


async def test_actual_start_qualification_keeps_the_pinned_version_after_gray(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FormalTaskFixture(monkeypatch)
    await f.activate()
    request = await f.formal_request()
    record = await f.formal.create(f.subject, request, "original-dispatch")
    async with f.sessions() as session:
        row = await session.scalar(
            select(TemporalDispatchRecord).where(TemporalDispatchRecord.target_id == record.id)
        )
        assert row is not None
        dispatch = StartDispatch(
            row.id,
            row.tenant_id,
            record.id,
            row.command_id,
            row.actor_id,
            ActorType.HUMAN,
            record.organization_id,
            record.workspace_id,
            record.owner_principal_id,
            "executable",
            "assembly",
            request.release_checksum,
            row.payload,
            row.payload_hash,
            row.attempt_count,
            row.expires_at,
        )
    await f.start.require_current(dispatch)
    switch = await f.activation_request(spaces=(f.spaces[0],), left=False)
    await f.governance.change(
        f.subject, f.employee, "rollout", switch, expected_version=2, key="start-after-gray"
    )
    await f.start.require_current(dispatch)
    f.denied_actions.add("artifact:download")
    with pytest.raises(AuthorizationDenied):
        await f.start.require_current(dispatch)


async def test_actual_task_post_accepts_formal_contract_and_keeps_legacy_branch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FormalTaskFixture(monkeypatch)
    await f.activate()
    request = await f.formal_request()
    app = FastAPI()
    app.state.runtime = SimpleNamespace(observability=create_noop_observability(), tasks=f.tasks)
    app.state.settings = SimpleNamespace(api_maintenance_mode=False)
    _register_exception_handlers(app)
    _register_middleware(app)
    _register_routes(app)

    async def subject() -> Any:
        return f.subject

    app.dependency_overrides[_platform_subject] = subject
    monkeypatch.setattr("gridcrew_api.app.formal_task_service", lambda request: f.formal)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        body = request.model_dump(mode="json")
        response = await client.post(
            "/api/v1/tasks", json=body, headers={"Idempotency-Key": "formal-http"}
        )
        assert response.status_code == 202, response.text
        location = response.headers["location"]
        assert response.headers["cache-control"] == "no-store"
        created = response.json()
        assert created["input_manifest"]["purpose"] == "formal"
        assert created["employee_release_id"] == str(request.employee_release_id)
        loaded = await client.get(location)
        assert loaded.status_code == 200 and loaded.json()["id"] == created["id"]
        before = counts(f)
        for extra in (
            {"tenant_id": str(uuid4())},
            {"purpose": "evaluation"},
            {"execution_principal_id": str(uuid4())},
            {"passed": True},
            {"round_account_id": str(uuid4())},
            {"budget_limit": 999},
        ):
            rejected = await client.post(
                "/api/v1/tasks",
                json={**body, **extra},
                headers={"Idempotency-Key": "forbidden-fields"},
            )
            assert rejected.status_code == 422
            assert rejected.headers["cache-control"] == "no-store"
        assert counts(f) == before
        legacy = {
            "business_key": "legacy-cannot-promote-assembly",
            "workspace_id": str(request.workspace_id),
            "employee_release_id": str(request.employee_release_id),
            "goal": request.goal,
            "risk_level": "low",
            "artifact_id": str(request.goal_input.artifact_id),
            "artifact_version": request.goal_input.artifact_version,
            "expected_checksum": request.goal_input.checksum,
            "reason": "原验收路径不晋级",
        }
        old_branch = await client.post(
            "/api/v1/tasks", json=legacy, headers={"Idempotency-Key": "legacy-assembly"}
        )
        assert old_branch.status_code == 422 and counts(f) == before
        f.denied_actions.add("task:create")
        denied = await client.post(
            "/api/v1/tasks", json=body, headers={"Idempotency-Key": "revoked-http"}
        )
        assert denied.status_code == 403 and denied.headers["cache-control"] == "no-store"
