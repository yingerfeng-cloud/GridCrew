"""Real source/IAM/registration/admission code; SQL/native/storage are explicit doubles."""

from dataclasses import replace
from typing import cast
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, IdempotencyConflict, InvalidMutation
from gridcrew_application.capability_identity import (
    nested_tool_operation_id,
    nested_tool_request_hash,
)
from gridcrew_application.nested_tools import NestedToolResolver
from gridcrew_contracts.task_agent import TaskAgentNestedToolRequest
from gridcrew_persistence.capability_attempt_models import SkillAttempt, ToolCallAttempt
from gridcrew_persistence.capability_attempts import SqlCapabilityAttempts
from gridcrew_persistence.capability_models import SkillRun, ToolCall
from gridcrew_persistence.models import ActivityOperation, AuditEvent, OutboxEvent
from gridcrew_persistence.nested_tool_calls import SqlNestedToolCalls
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_capability_registrations import RegistrationFixture, registration_fixture


def services(
    f: RegistrationFixture,
) -> tuple[SqlNestedToolCalls, SqlCapabilityAttempts, TaskAgentNestedToolRequest]:
    sessions = cast(async_sessionmaker[AsyncSession], f)
    nested = SqlNestedToolCalls(sessions, f.writer, f, NestedToolResolver(f.f.d.contracts))
    return (
        nested,
        SqlCapabilityAttempts(sessions, f.writer, f, nested),
        TaskAgentNestedToolRequest(parent=f.request, tool=f.f.d.tool),
    )


async def prepared(monkeypatch: pytest.MonkeyPatch) -> RegistrationFixture:
    f = await registration_fixture(monkeypatch)
    await f.writer.register(f.request)
    await services(f)[1].admit(f.request)
    return f


async def test_nested_call_uses_original_parent_instead_of_fabricating_an_agent_step(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await prepared(monkeypatch)
    nested, attempts, request = services(f)
    first = await nested.register(request)
    again = await nested.register(request)
    admission = await attempts.admit_nested(request)
    reused = await attempts.admit_nested(request)
    assert first == again and not admission.existing and reused.existing
    root = f.rows[ToolCall][0]
    assert root.parent_skill_run_id == f.rows[SkillRun][0].id
    assert root.snapshot == request.model_dump(mode="json")
    assert root.native_request_hash == f.rows[SkillRun][0].request_hash
    assert root.request_hash == nested_tool_request_hash(request) != root.native_request_hash
    assert first.operation_id == nested_tool_operation_id(request)
    assert f.rows[ToolCallAttempt][0].parent_skill_attempt_id == f.rows[SkillAttempt][0].id
    assert f.rows[ToolCallAttempt][0].snapshot == f.rows[SkillAttempt][0].snapshot
    assert len(f.rows[AuditEvent]) == len(f.rows[OutboxEvent]) == 4
    assert len(f.rows[ActivityOperation]) == 2
    assert [o.attempt_count for o in f.rows[ActivityOperation]] == [1, 1]
    assert all(o.state == "claimed" for o in f.rows[ActivityOperation])


async def test_nested_retries_retain_operation_and_bind_each_actual_parent_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await prepared(monkeypatch)
    nested, attempts, request = services(f)
    original = await nested.register(request)
    for number in (1, 2, 3):
        f.native_number = number
        if number > 1:
            await attempts.admit(f.request)
        assert await nested.register(request) == original
        row = await attempts.admit_nested(request)
        assert row.number == number and not row.existing
        assert f.rows[ToolCallAttempt][-1].parent_skill_attempt_id == f.rows[SkillAttempt][-1].id
    assert len(f.rows[ToolCall]) == 1
    assert [o.attempt_count for o in f.rows[ActivityOperation]] == [3, 3]


@pytest.mark.parametrize(
    "change",
    [
        "parent_missing",
        "attempt_missing",
        "new_attempt_not_admitted",
        "parent_unknown",
        "permission",
        "release",
        "tool",
        "parent_scope",
        "parent_native",
    ],
)
async def test_unbound_or_stale_parent_cannot_register_a_nested_call(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = await prepared(monkeypatch)
    nested, _, request = services(f)
    if change == "parent_missing":
        f.rows[SkillRun] = []
    elif change == "attempt_missing":
        f.rows[SkillAttempt] = []
    elif change == "new_attempt_not_admitted":
        f.native_number = 2
    elif change == "parent_unknown":
        f.rows[ActivityOperation][0].state = "outcome_unknown"
    elif change == "permission":
        f.f.original_grants = (f.f.original_policy,)
    elif change == "release":
        f.f.release.snapshot = {**f.f.release.snapshot, "schema_version": 1}
    elif change == "tool":
        request = request.model_copy(
            update={"tool": request.tool.model_copy(update={"object_id": uuid4()})}
        )
    elif change == "parent_scope":
        f.rows[SkillRun][0].workspace_id = uuid4()
    else:
        f.rows[SkillAttempt][0].native_activity_id = "wrong-native-id"
    before = len(f.rows[AuditEvent])
    with pytest.raises((InvalidMutation, AuthorizationDenied, ValidationError)):
        await nested.register(request)
    assert not f.rows.get(ToolCall) and len(f.rows[ActivityOperation]) == 1
    assert len(f.rows[AuditEvent]) == before


@pytest.mark.parametrize(
    "change",
    [
        "tool_hash",
        "slot",
        "native_hash",
        "parent_run",
        "parent_attempt",
        "unknown",
        "permission",
        "audit_failure",
    ],
)
async def test_nested_admission_rejects_changed_facts_and_rolls_back(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = await prepared(monkeypatch)
    nested, attempts, request = services(f)
    await nested.register(request)
    root = f.rows[ToolCall][0]
    if change == "tool_hash":
        root.request_hash = "f" * 64
    elif change == "slot":
        root.tool_slot = "another-tool-slot"
    elif change == "native_hash":
        root.native_request_hash = "f" * 64
    elif change == "parent_run":
        root.parent_skill_run_id = uuid4()
    elif change == "parent_attempt":
        await attempts.admit_nested(request)
        f.rows[ToolCallAttempt][0].parent_skill_attempt_id = uuid4()
    elif change == "unknown":
        f.rows[ActivityOperation][1].state = "outcome_unknown"
    elif change == "permission":
        f.f.original_grants = (f.f.original_policy,)
    else:
        f.fail_on = AuditEvent
    before = len(f.rows.get(ToolCallAttempt, [])), len(f.rows[AuditEvent])
    with pytest.raises((InvalidMutation, IdempotencyConflict, AuthorizationDenied, RuntimeError)):
        await attempts.admit_nested(request)
    assert (len(f.rows.get(ToolCallAttempt, [])), len(f.rows[AuditEvent])) == before
    assert f.rows[ActivityOperation][1].attempt_count == before[0]


async def test_nested_and_direct_tools_share_the_same_task_wide_four_attempt_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await prepared(monkeypatch)
    nested, attempts, request = services(f)
    await nested.register(request)
    # Explicit SQL history: three other Tool operations on this Task, no fictitious sends.
    f.rows[ToolCallAttempt] = [
        ToolCallAttempt(tenant_id=f.f.task.tenant_id, task_id=f.f.task.id, registration_id=uuid4())
        for _ in range(3)
    ]
    admitted = await attempts.admit_nested(request)
    assert admitted.number == 1
    assert (await attempts.admit_nested(request)).existing
    f.native_number = 2
    await attempts.admit(f.request)
    with pytest.raises(InvalidMutation, match="budget"):
        await attempts.admit_nested(request)
    assert len(f.rows[ToolCallAttempt]) == 4 and f.rows[ActivityOperation][1].attempt_count == 1


@pytest.mark.parametrize(
    "change",
    [
        "write",
        "missing",
        "implementation_digest",
        "input_schema_checksum",
        "output_schema_checksum",
    ],
)
async def test_nested_catalog_requires_exact_read_only_dependency_handler(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    f = await prepared(monkeypatch)
    _, _, request = services(f)
    if change in {"input_schema_checksum", "output_schema_checksum"}:
        contract = next(c for c in f.f.d.contracts if c.binding.kind.value == "tool")
        with pytest.raises(ValueError, match="typed handler schema"):
            binding = (
                replace(contract.binding, input_schema_checksum="f" * 64)
                if change == "input_schema_checksum"
                else replace(contract.binding, output_schema_checksum="f" * 64)
            )
            replace(contract, binding=binding)
        assert not f.rows.get(ToolCall)
        return
    contracts = []
    for contract in f.f.d.contracts:
        if contract.binding.kind.value == "tool":
            if change == "missing":
                continue
            if change == "write":
                contract = replace(contract, effect="write")
            elif change == "implementation_digest":
                contract = replace(
                    contract, binding=replace(contract.binding, implementation_digest="f" * 64)
                )
        contracts.append(contract)
    nested = SqlNestedToolCalls(
        cast(async_sessionmaker[AsyncSession], f), f.writer, f, NestedToolResolver(contracts)
    )
    with pytest.raises(InvalidMutation, match="read-only"):
        await nested.register(request)
    assert not f.rows.get(ToolCall)
    with pytest.raises(InvalidMutation, match="unavailable"):
        await SqlCapabilityAttempts(
            cast(async_sessionmaker[AsyncSession], f), f.writer, f
        ).admit_nested(request)


async def test_nested_request_rejects_client_slots_and_non_skill_parents(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await registration_fixture(monkeypatch)
    request = services(f)[2]
    with pytest.raises(ValidationError):
        TaskAgentNestedToolRequest.model_validate(
            {**request.model_dump(mode="json"), "tool_slot": "client-selected"}
        )
    with pytest.raises(ValidationError, match="original Skill"):
        TaskAgentNestedToolRequest(
            parent=f.request.model_copy(
                update={"step": f.request.step.model_copy(update={"capability": f.f.d.tool})}
            ),
            tool=f.f.d.tool,
        )
    with pytest.raises(ValidationError, match="concrete Tool"):
        TaskAgentNestedToolRequest(parent=f.request, tool=f.f.d.skill)
    changed = request.model_copy(update={"tool": request.tool.model_copy(update={"version": 2})})
    assert nested_tool_operation_id(changed) == nested_tool_operation_id(request)
    assert nested_tool_request_hash(changed) != nested_tool_request_hash(request)
