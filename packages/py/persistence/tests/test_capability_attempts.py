"""Actual admission/source/IAM code with explicit SQL/native/storage boundaries."""

from typing import cast
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, IdempotencyConflict, InvalidMutation
from gridcrew_contracts.model_execution import ModelExecutionBinding
from gridcrew_contracts.task_agent import TaskAgentNativeAttempt, TaskAgentStepRequest
from gridcrew_contracts.task_publication_previews import PREVIEW_OPERATION
from gridcrew_persistence.capability_attempt_models import SkillAttempt, ToolCallAttempt
from gridcrew_persistence.capability_attempts import SqlCapabilityAttempts
from gridcrew_persistence.models import ActivityOperation, AuditEvent, OutboxEvent
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_capability_registrations import registration_fixture


@pytest.mark.parametrize("tool", [False, True])
async def test_native_attempt_is_admitted_once_and_reuse_does_not_add_another_action(
    monkeypatch: pytest.MonkeyPatch, tool: bool
) -> None:
    f = await registration_fixture(monkeypatch, tool=tool)
    await f.writer.register(f.request)
    attempts = SqlCapabilityAttempts(cast(async_sessionmaker[AsyncSession], f), f.writer, f)
    first = await attempts.admit(f.request)
    again = await attempts.admit(f.request)
    model = ToolCallAttempt if tool else SkillAttempt
    assert not first.existing and again.existing
    assert (first.attempt_id, first.number) == (again.attempt_id, again.number)
    assert len(f.rows[model]) == 1 and f.rows[ActivityOperation][0].attempt_count == 1
    assert len(f.rows[AuditEvent]) == len(f.rows[OutboxEvent]) == 2
    assert "task_token" not in str(f.rows[model][0].snapshot)
    assert f.rows[ActivityOperation][0].state == "claimed"


@pytest.mark.parametrize("tool", [False, True])
async def test_each_actual_native_retry_counts_without_resetting_the_operation(
    monkeypatch: pytest.MonkeyPatch, tool: bool
) -> None:
    f = await registration_fixture(monkeypatch, tool=tool)
    root = await f.writer.register(f.request)
    attempts = SqlCapabilityAttempts(cast(async_sessionmaker[AsyncSession], f), f.writer, f)
    for number in (1, 2, 3):
        f.native_number = number
        result = await attempts.admit(f.request)
        assert result.registration_id == root.id and result.number == number and not result.existing
    assert f.rows[ActivityOperation][0].operation_id == root.operation_id
    assert f.rows[ActivityOperation][0].attempt_count == 3
    assert len(f.rows[ToolCallAttempt if tool else SkillAttempt]) == 3


@pytest.mark.parametrize(
    "change",
    ["missing", "permission", "native_change", "counter", "root", "unknown", "audit_failure"],
)
async def test_invalid_or_interrupted_admission_never_leaves_an_attempt_fact(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = await registration_fixture(monkeypatch)
    if change != "missing":
        await f.writer.register(f.request)
    attempts = SqlCapabilityAttempts(cast(async_sessionmaker[AsyncSession], f), f.writer, f)
    if change == "permission":
        f.f.original_grants = (f.f.original_policy,)
    elif change == "native_change":
        f.change_attempt_on = 2
    elif change == "counter":
        f.rows[ActivityOperation][0].attempt_count = 1
    elif change == "root":
        f.rows[ActivityOperation][0].request_hash = "f" * 64
    elif change == "unknown":
        f.rows[ActivityOperation][0].state = "outcome_unknown"
    elif change == "audit_failure":
        f.fail_on = AuditEvent
    before = len(f.rows.get(AuditEvent, [])), len(f.rows.get(OutboxEvent, []))
    with pytest.raises((InvalidMutation, AuthorizationDenied, IdempotencyConflict, RuntimeError)):
        await attempts.admit(f.request)
    assert not f.rows.get(SkillAttempt)
    assert (len(f.rows.get(AuditEvent, [])), len(f.rows.get(OutboxEvent, []))) == before
    if change == "audit_failure":
        assert f.rows[ActivityOperation][0].attempt_count == 0


@pytest.mark.parametrize("change", ["checksum", "number", "native", "actor"])
async def test_attempt_reuse_rejects_changed_immutable_facts(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = await registration_fixture(monkeypatch)
    await f.writer.register(f.request)
    attempts = SqlCapabilityAttempts(cast(async_sessionmaker[AsyncSession], f), f.writer, f)
    await attempts.admit(f.request)
    row = f.rows[SkillAttempt][0]
    if change == "checksum":
        row.checksum = "f" * 64
    elif change == "number":
        row.number = 2
    elif change == "native":
        row.native_attempt = 2
    else:
        row.admitted_by = uuid4()
    with pytest.raises(IdempotencyConflict):
        await attempts.admit(f.request)
    assert len(f.rows[SkillAttempt]) == 1


@pytest.mark.parametrize("preview_slots", [0, 1])
async def test_task_tool_budget_counts_other_registrations(
    monkeypatch: pytest.MonkeyPatch, preview_slots: int
) -> None:
    f = await registration_fixture(monkeypatch, tool=True)
    await f.writer.register(f.request)
    # Explicit SQL-history double: four admissions on other calls of this same Task.
    f.rows[ToolCallAttempt] = [
        ToolCallAttempt(tenant_id=f.f.task.tenant_id, task_id=f.f.task.id, registration_id=uuid4())
        for _ in range(4 - preview_slots)
    ]
    if preview_slots:
        f.rows[ActivityOperation].append(
            ActivityOperation(
                tenant_id=f.f.task.tenant_id,
                task_id=f.f.task.id,
                operation_type=PREVIEW_OPERATION,
                attempt_count=1,
            )
        )
    attempts = SqlCapabilityAttempts(cast(async_sessionmaker[AsyncSession], f), f.writer, f)
    with pytest.raises(InvalidMutation, match="budget"):
        await attempts.admit(f.request)
    assert (
        len(f.rows[ToolCallAttempt]) == 4 - preview_slots
        and f.rows[ActivityOperation][0].attempt_count == 0
    )


async def test_three_admissions_cannot_be_reset_by_a_new_native_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await registration_fixture(monkeypatch)
    await f.writer.register(f.request)
    attempts = SqlCapabilityAttempts(cast(async_sessionmaker[AsyncSession], f), f.writer, f)
    for number in (1, 2, 3):
        f.native_number = number
        await attempts.admit(f.request)
    # Explicit native-boundary double; no claim of implemented Continue-As-New.
    f.native_activity_id = "software-another-native-identity"
    f.native_number = 1
    with pytest.raises(InvalidMutation, match="three attempts"):
        await attempts.admit(f.request)
    assert len(f.rows[SkillAttempt]) == 3


@pytest.mark.parametrize("change", ["permission", "request_hash"])
async def test_post_probe_permission_or_request_change_cannot_commit_an_admission(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = await registration_fixture(monkeypatch)
    await f.writer.register(f.request)
    original = f.native_attempt

    async def probe(
        binding: ModelExecutionBinding, request: TaskAgentStepRequest
    ) -> TaskAgentNativeAttempt:
        native = await original(binding, request)
        if change == "permission":
            f.f.original_grants = (f.f.original_policy,)
        else:
            native = native.model_copy(update={"request_checksum": "f" * 64})
        return native

    monkeypatch.setattr(f, "native_attempt", probe)
    attempts = SqlCapabilityAttempts(cast(async_sessionmaker[AsyncSession], f), f.writer, f)
    with pytest.raises((InvalidMutation, AuthorizationDenied)):
        await attempts.admit(f.request)
    assert not f.rows.get(SkillAttempt) and f.rows[ActivityOperation][0].attempt_count == 0


async def test_same_admission_reuses_original_fact_even_when_task_tool_budget_is_full(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await registration_fixture(monkeypatch, tool=True)
    await f.writer.register(f.request)
    attempts = SqlCapabilityAttempts(cast(async_sessionmaker[AsyncSession], f), f.writer, f)
    first = await attempts.admit(f.request)
    f.rows[ToolCallAttempt].extend(
        ToolCallAttempt(tenant_id=f.f.task.tenant_id, task_id=f.f.task.id, registration_id=uuid4())
        for _ in range(3)
    )
    again = await attempts.admit(f.request)
    assert again.existing and again.attempt_id == first.attempt_id
    assert len(f.rows[ToolCallAttempt]) == 4
