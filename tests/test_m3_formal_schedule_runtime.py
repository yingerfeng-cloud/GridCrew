"""Atomic formal occurrence/Task paths on declared software source ports."""

from typing import Any
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation, ResourceConflict
from gridcrew_contracts.employee_activations import DisableEmployeeRequest
from gridcrew_persistence.formal_schedule_models import FormalScheduleOccurrenceSource
from gridcrew_persistence.formal_schedule_occurrence_sources import read_formal_schedule_occurrence
from gridcrew_persistence.formal_task_models import FormalTaskBinding
from gridcrew_persistence.formal_task_sources import read_formal_task_binding
from gridcrew_persistence.model_budget_models import ModelBudgetAccount, ModelBudgetTaskBinding
from gridcrew_persistence.models import (
    AuditEvent,
    DigitalEmployee,
    OutboxEvent,
    Principal,
    ScheduleOccurrence,
    ServiceIdentity,
    Task,
    TemporalDispatchRecord,
    TenantMembership,
    WorkspaceMembership,
)
from sqlalchemy import delete, func, select, update

from tests.fixtures.m3_formal_schedule_runtime import FormalScheduleRuntimeFixture


def counts(f: FormalScheduleRuntimeFixture) -> dict[str, int]:
    with f.sql.engine.connect() as db:
        return {
            m.__tablename__: db.execute(select(func.count()).select_from(m)).scalar_one()
            for m in (
                Task,
                FormalTaskBinding,
                FormalScheduleOccurrenceSource,
                ScheduleOccurrence,
                ModelBudgetTaskBinding,
                ModelBudgetAccount,
                AuditEvent,
                OutboxEvent,
                TemporalDispatchRecord,
            )
        }


async def test_native_occurrence_atomically_creates_one_formal_task_and_recovers_past_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FormalScheduleRuntimeFixture(monkeypatch)
    await f.prepare_occurrence()
    before = counts(f)
    created = await f.runtime.start(f.occurrence_request(), activity_id="start-formal-occurrence")
    after = counts(f)
    assert {k: after[k] - before[k] for k in before} == {k: 1 for k in before}
    async with f.sessions() as session:
        task = await session.get(Task, created.task.id)
        assert task is not None
        binding = await read_formal_task_binding(session, task)
        assert await read_formal_schedule_occurrence(session, task, binding) == created.origin
        assert (
            binding.request.employee_release_id
            == f.configuration.document.request.employee_release_id
        )
        assert (
            binding.requested_by == f.scheduler
            and binding.request.reason == "Scheduled employee occurrence"
        )
    reads = f.bytes.reads
    f.denied_by_actor[f.scheduler] = {"task:create"}
    recovered = await f.runtime.start(f.occurrence_request(), activity_id="start-formal-occurrence")
    assert recovered.task.id == created.task.id and recovered.origin == created.origin
    assert counts(f) == after and f.bytes.reads == reads


async def test_gray_keeps_old_native_revision_and_reuses_original_budget_group(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FormalScheduleRuntimeFixture(monkeypatch)
    await f.prepare_occurrence()
    first = await f.runtime.start(f.occurrence_request(), activity_id="start-formal-occurrence")
    change = await f.activation_request(spaces=(f.spaces[0],), left=False)
    await f.governance.change(
        f.subject, f.employee, "rollout", change, expected_version=2, key="runtime-gray"
    )
    f.advance()
    second = await f.runtime.start(f.occurrence_request(), activity_id="start-formal-occurrence")
    assert first.task.id != second.task.id
    assert second.task.employee_release_id == first.task.employee_release_id
    with f.sql.engine.connect() as db:
        rounds = list(
            db.execute(
                select(ModelBudgetTaskBinding.round_account_id).where(
                    ModelBudgetTaskBinding.task_id.in_((first.task.id, second.task.id))
                )
            ).scalars()
        )
    assert len(rounds) == 2 and rounds[0] == rounds[1]
    with pytest.raises(ResourceConflict):
        await f.formal.create(
            f.subject,
            f.configuration.document.request.model_copy(
                update={"business_key": "stale-direct-task"}
            ),
            "stale-direct-key",
        )


async def test_disable_preserves_old_ack_but_rejects_a_new_native_slot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FormalScheduleRuntimeFixture(monkeypatch)
    await f.prepare_occurrence()
    original = await f.runtime.start(f.occurrence_request(), activity_id="start-formal-occurrence")
    await f.governance.change(
        f.subject,
        f.employee,
        "disable",
        DisableEmployeeRequest(reason="合成停止新触发"),
        expected_version=2,
        key="runtime-disable",
    )
    before = counts(f)
    assert (
        await f.runtime.start(f.occurrence_request(), activity_id="start-formal-occurrence")
    ).task.id == original.task.id
    f.advance()
    with pytest.raises((AuthorizationDenied, InvalidMutation, ResourceConflict)):
        await f.runtime.start(f.occurrence_request(), activity_id="start-formal-occurrence")
    assert counts(f) == before


async def test_native_and_current_permission_final_fences_leave_zero_partial_facts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FormalScheduleRuntimeFixture(monkeypatch)
    await f.prepare_occurrence()
    before = counts(f)
    f.native.fail_at = 2
    with pytest.raises(ValueError, match="native-source"):
        await f.runtime.start(f.occurrence_request(), activity_id="start-formal-occurrence")
    assert counts(f) == before
    f.native.fail_at = None
    original = f.formal.qualify_selection
    calls = 0

    async def revoke(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 2:
            f.denied_by_actor[f.scheduler] = {"task:create"}
        return await original(*args, **kwargs)

    monkeypatch.setattr(f.formal, "qualify_selection", revoke)
    with pytest.raises(AuthorizationDenied):
        await f.runtime.start(f.occurrence_request(), activity_id="start-formal-occurrence")
    assert counts(f) == before


@pytest.mark.parametrize(
    "model", [Principal, ServiceIdentity, TenantMembership, WorkspaceMembership]
)
async def test_physical_service_membership_withdrawal_preserves_past_but_blocks_new_slot(
    monkeypatch: pytest.MonkeyPatch, model: Any
) -> None:
    f = FormalScheduleRuntimeFixture(monkeypatch)
    await f.prepare_occurrence()
    first = await f.runtime.start(f.occurrence_request(), activity_id="start-formal-occurrence")
    before = counts(f)
    with f.sql.engine.begin() as db:
        principal = model.id if model is Principal else model.principal_id
        db.execute(update(model).where(principal == f.scheduler).values(status="inactive"))
    past = await f.runtime.start(f.occurrence_request(), activity_id="start-formal-occurrence")
    assert past == first
    f.advance()
    with pytest.raises((AuthorizationDenied, InvalidMutation, ResourceConflict)):
        await f.runtime.start(f.occurrence_request(), activity_id="start-formal-occurrence")
    assert counts(f) == before


async def test_owner_transfer_preserves_original_ack_and_requires_explicit_new_schedule_revision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FormalScheduleRuntimeFixture(monkeypatch)
    await f.prepare_occurrence()
    first = await f.runtime.start(f.occurrence_request(), activity_id="start-formal-occurrence")
    owner = uuid4()
    with f.sql.engine.begin() as db:
        db.execute(
            f.sql.schema.tables[Principal.__tablename__].insert(),
            {
                "id": owner,
                "actor_type": "human",
                "status": "active",
                "display_name": "合成受让责任人",
                "version": 1,
            },
        )
        db.execute(
            f.sql.schema.tables[TenantMembership.__tablename__].insert(),
            {
                "id": uuid4(),
                "tenant_id": f.subject.tenant_id,
                "principal_id": owner,
                "status": "active",
                "version": 1,
            },
        )
        db.execute(
            update(DigitalEmployee)
            .where(DigitalEmployee.id == f.employee)
            .values(owner_principal_id=owner, version=DigitalEmployee.version + 1)
        )
    before = counts(f)
    assert (
        await f.runtime.start(f.occurrence_request(), activity_id="start-formal-occurrence")
        == first
    )
    f.advance()
    with pytest.raises((AuthorizationDenied, InvalidMutation, ResourceConflict)):
        await f.runtime.start(f.occurrence_request(), activity_id="start-formal-occurrence")
    assert counts(f) == before


@pytest.mark.parametrize(
    "corruption", ["origin", "revision_checksum", "occurrence", "task_outbox", "missing_source"]
)
async def test_committed_origin_cannot_be_replaced_by_missing_or_self_reported_provenance(
    monkeypatch: pytest.MonkeyPatch,
    corruption: str,
) -> None:
    f = FormalScheduleRuntimeFixture(monkeypatch)
    await f.prepare_occurrence()
    created = await f.runtime.start(f.occurrence_request(), activity_id="start-formal-occurrence")
    with f.sql.engine.begin() as db:
        if corruption in {"origin", "revision_checksum"}:
            db.execute(
                update(FormalScheduleOccurrenceSource)
                .where(FormalScheduleOccurrenceSource.task_id == created.task.id)
                .values(
                    **(
                        {"checksum": "b" * 64}
                        if corruption == "origin"
                        else {"revision_checksum": "b" * 64}
                    )
                )
            )
        elif corruption == "occurrence":
            db.execute(
                delete(ScheduleOccurrence).where(ScheduleOccurrence.task_id == created.task.id)
            )
        elif corruption == "task_outbox":
            db.execute(delete(OutboxEvent).where(OutboxEvent.aggregate_id == created.task.id))
        else:
            db.execute(
                delete(FormalScheduleOccurrenceSource).where(
                    FormalScheduleOccurrenceSource.task_id == created.task.id
                )
            )
    async with f.sessions() as session:
        task = await session.get(Task, created.task.id)
        assert task is not None
        with pytest.raises(InvalidMutation):
            await read_formal_task_binding(session, task)
