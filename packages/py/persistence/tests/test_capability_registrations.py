"""Transactional intent code with explicit SQL/native/storage doubles, not real calls."""

from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, IdempotencyConflict, InvalidMutation
from gridcrew_application.capability_identity import (
    capability_operation_id,
    capability_request_hash,
)
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.task_agent import TaskAgentStepRequest
from gridcrew_persistence.capability_models import SkillRun, ToolCall
from gridcrew_persistence.models import ActivityOperation, AuditEvent, OutboxEvent

from tests.fixtures.m3_capability_registrations import registration_fixture
from tests.fixtures.m3_task_plan import plan_request


@pytest.mark.parametrize("tool", [False, True])
async def test_registration_and_original_operation_audit_outbox_are_written_once(
    monkeypatch: pytest.MonkeyPatch, tool: bool
) -> None:
    f = await registration_fixture(monkeypatch, tool=tool)
    before = len(f.f.evidence), dict(f.f.blobs.data), len(f.f.audit)
    first = await f.writer.register(f.request)
    second = await f.writer.register(f.request)
    model = ToolCall if tool else SkillRun
    assert first == second and len(f.rows[model]) == 1
    assert (
        len(f.rows[ActivityOperation]) == len(f.rows[AuditEvent]) == len(f.rows[OutboxEvent]) == 1
    )
    op = f.rows[ActivityOperation][0]
    assert op.operation_id == first.operation_id and op.state == "claimed" and op.attempt_count == 0
    assert op.external_receipt is None and f.native_calls >= 6
    assert f.rows[model][0].snapshot == f.request.model_dump(mode="json")
    assert (len(f.f.evidence), dict(f.f.blobs.data), len(f.f.audit)) == before
    assert ("tool_call" if tool else "skill_run") == first.kind


@pytest.mark.parametrize("change", ["permission", "actor", "scope", "native"])
async def test_refusal_never_creates_registration_operation_or_outbox(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = await registration_fixture(monkeypatch)
    if change == "permission":
        f.f.original_grants = (f.f.original_policy,)
    elif change == "actor":
        f.actor.status = "disabled"
    elif change == "scope":
        f.f.task.workspace_id = uuid4()
    else:
        f.deny_native = True
    with pytest.raises((AuthorizationDenied, InvalidMutation, ModelExecutionProofRejected)):
        await f.writer.register(f.request)
    assert not f.rows
    if change != "native":
        assert not f.native_calls


@pytest.mark.parametrize(
    "change", ["snapshot", "operation_hash", "missing_operation", "decision", "version", "actor"]
)
async def test_registration_reuse_rejects_tampered_or_orphan_facts(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = await registration_fixture(monkeypatch)
    await f.writer.register(f.request)
    row, op = f.rows[SkillRun][0], f.rows[ActivityOperation][0]
    if change == "snapshot":
        row.snapshot = {"changed": True}
    elif change == "operation_hash":
        op.request_hash = "f" * 64
    elif change == "missing_operation":
        f.rows[ActivityOperation] = []
    elif change == "decision":
        row.decision_evidence_id = uuid4()
    elif change == "version":
        row.capability_version += 1
    else:
        row.created_by = uuid4()
    before = len(f.rows[AuditEvent]), len(f.rows[OutboxEvent])
    with pytest.raises(IdempotencyConflict):
        await f.writer.register(f.request)
    assert (len(f.rows[AuditEvent]), len(f.rows[OutboxEvent])) == before


@pytest.mark.parametrize("model", [SkillRun, AuditEvent, OutboxEvent])
async def test_failed_transaction_does_not_leave_partial_registration(
    monkeypatch: pytest.MonkeyPatch, model: type[object]
) -> None:
    f = await registration_fixture(monkeypatch)
    f.fail_on = model
    with pytest.raises(RuntimeError):
        await f.writer.register(f.request)
    assert not f.rows


@pytest.mark.parametrize("revoke_on", [1, 2])
async def test_permission_is_rechecked_after_source_reads_before_business_writes(
    monkeypatch: pytest.MonkeyPatch, revoke_on: int
) -> None:
    f = await registration_fixture(monkeypatch)
    source = f.writer._source.read
    reads = 0

    async def read(request: TaskAgentStepRequest):  # type: ignore[no-untyped-def]
        nonlocal reads
        result = await source(request)
        reads += 1
        if reads == revoke_on:
            f.f.original_grants = (f.f.original_policy,)
        return result

    monkeypatch.setattr(f.writer._source, "read", read)
    with pytest.raises(AuthorizationDenied):
        await f.writer.register(f.request)
    assert reads == revoke_on and not f.rows


async def test_existing_operation_without_registration_is_not_adopted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await registration_fixture(monkeypatch)
    await f.writer.register(f.request)
    f.rows[SkillRun] = []
    with pytest.raises(IdempotencyConflict, match="no matching registration"):
        await f.writer.register(f.request)
    assert not f.rows[SkillRun] and len(f.rows[AuditEvent]) == 1


@pytest.mark.parametrize("field,value", [("input_revision", 2), ("logical_step", "new.goal")])
async def test_new_semantic_input_or_logical_operation_has_a_distinct_identity(
    monkeypatch: pytest.MonkeyPatch, field: str, value: object
) -> None:
    f = await registration_fixture(monkeypatch)
    context = f.request.decision.inputs.context.model_copy(update={field: value})
    inputs = f.request.decision.inputs.model_copy(update={"context": context})
    changed = TaskAgentStepRequest(decision=plan_request(inputs), step=f.request.step)
    assert capability_operation_id(changed) != capability_operation_id(f.request)


@pytest.mark.parametrize("change", ["generation", "capability", "digest", "decision"])
async def test_stable_operation_does_not_change_with_run_or_mutated_original_semantics(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = await registration_fixture(monkeypatch)
    original = f.request
    context = original.decision.inputs.context
    if change in {"generation", "digest"}:
        context = context.model_copy(
            update={"run_generation": context.run_generation + 1}
            if change == "generation"
            else {"input_digest": "f" * 64}
        )
        inputs = original.decision.inputs.model_copy(update={"context": context})
        # Rebuild the synthetic evidence identity so structural validation succeeds;
        # the real source reader would reject this changed decision, never mint a retry.
        from gridcrew_application.agent_decisions import decision_identity

        decision = original.decision.cognition.decision
        assert decision is not None
        cognition = original.decision.cognition.model_copy(
            update={"decision": decision.model_copy(update={"identity": decision_identity(inputs)})}
        )
        changed = original.model_copy(
            update={
                "decision": original.decision.model_copy(
                    update={"inputs": inputs, "cognition": cognition}
                )
            }
        )
    elif change == "capability":
        changed = original.model_copy(
            update={
                "step": original.step.model_copy(
                    update={
                        "capability": original.step.capability.model_copy(update={"version": 2})
                    }
                )
            }
        )
    else:
        candidate = original.decision.cognition.decision
        assert candidate is not None
        candidate = candidate.model_copy(update={"evidence_checksum": "f" * 64})
        changed = original.model_copy(
            update={
                "decision": original.decision.model_copy(
                    update={
                        "cognition": original.decision.cognition.model_copy(
                            update={"decision": candidate}
                        )
                    }
                )
            }
        )
    assert capability_operation_id(original) == capability_operation_id(changed)
    assert capability_request_hash(original) != capability_request_hash(changed)
