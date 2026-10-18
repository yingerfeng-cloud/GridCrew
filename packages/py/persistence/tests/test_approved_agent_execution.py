"""Original decisions and raw source rechecks under explicit SQL/native/IAM doubles."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_contracts.task_agent_approval_execution import TaskAgentApprovalExecution
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence import task_agent_approved_plans as module
from gridcrew_persistence.task_agent_approval_rounds import SqlTaskAgentApprovalSubjects
from pydantic import ValidationError

from tests.fixtures.m3_approved_execution import approved_step


@pytest.mark.parametrize("limit", [None, 4096])
async def test_actual_approved_step_reads_original_plan_without_rewriting_model_or_making_new_facts(
    monkeypatch: pytest.MonkeyPatch, limit: int | None
) -> None:
    f, reader, request, native = await approved_step(monkeypatch, limit=limit)
    before = (
        len(f.decisions),
        len(f.command_receipts),
        len(f.subject_operations),
        len(f.evidence),
        f.blobs.writes,
    )
    original = payload_checksum(f.decision_request.inputs.model_dump(mode="json"))
    checked = await reader.read(request)
    assert checked.request == request and checked.step.proposal.step_key == request.step.step_key
    assert request.approval is not None
    assert native.calls >= 3 and request.approval.max_output_bytes == limit
    assert original == payload_checksum(f.decision_request.inputs.model_dump(mode="json"))
    assert before == (
        len(f.decisions),
        len(f.command_receipts),
        len(f.subject_operations),
        len(f.evidence),
        f.blobs.writes,
    )


@pytest.mark.parametrize(
    "change",
    [
        "child",
        "subject",
        "plan",
        "outcome",
        "risk",
        "permission",
        "allowed",
        "receipt",
        "native",
        "input",
        "condition",
        "command_scope",
        "command_expiry",
        "command_subject",
        "command_decision",
        "command_conditions",
    ],
)
async def test_stale_or_fabricated_approval_cannot_authorize_a_capability(monkeypatch, change):  # type: ignore[no-untyped-def]
    f, reader, request, native = await approved_step(monkeypatch, limit=4096)
    ref = request.approval
    assert ref is not None
    if change in {"child", "subject", "plan", "outcome", "condition"}:
        field, value = {
            "child": ("child_run_id", "other-child"),
            "subject": ("subject_digest", "f" * 64),
            "plan": ("plan_checksum", "f" * 64),
            "outcome": ("outcome_checksum", "f" * 64),
            "condition": ("max_output_bytes", 9999),
        }[change]
        changed = ref.model_copy(update={field: value})
        request = request.model_copy(update={"approval": changed})
    elif change == "risk":
        f.task.risk_level = "critical"
    elif change == "permission":
        f.control_authorization.denied_action = "approval:decide"
    elif change == "allowed":
        f.decisions[0].authorization_result = {"allowed": False}
    elif change == "receipt":
        f.command_receipts.clear()
    elif change == "native":
        native.denied = True
    elif change.startswith("command_"):
        command = f.commands[f.decisions[0].command_id]
        if change == "command_scope":
            command.workspace_id = uuid4()
        elif change == "command_expiry":
            command.expires_at = f.decisions[0].decided_at
        else:
            key, value = {
                "command_subject": ("subject_digest", "f" * 64),
                "command_decision": ("decision", "rejected"),
                "command_conditions": ("conditions", None),
            }[change]
            command.payload = {**command.payload, key: value}
    else:
        monkeypatch.setattr(
            module,
            "_latest_revision",
            AsyncMock(return_value=SimpleNamespace(input_digest="f" * 64, id=uuid4())),
        )
    with pytest.raises((InvalidMutation, AuthorizationDenied, ValueError)):
        await reader.read(request)


async def test_task_risk_change_after_source_io_cannot_leave_a_stale_approval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, reader, request, _ = await approved_step(monkeypatch)
    original = SqlTaskAgentApprovalSubjects._sources

    async def change(*args, **kwargs):  # type: ignore[no-untyped-def]
        value = await original(*args, **kwargs)
        f.task.risk_level = "critical"
        return value

    monkeypatch.setattr(SqlTaskAgentApprovalSubjects, "_sources", change)
    with pytest.raises(InvalidMutation, match="changed during captured source"):
        await reader.read(request)


def test_credit_cannot_be_reset_or_reassigned_by_a_continuation_body() -> None:
    now = datetime.now(UTC)
    body = {
        "approval_id": str(uuid4()),
        "round": 1,
        "subject_digest": "a" * 64,
        "preparation_operation_id": str(uuid4()),
        "preparation_checksum": "b" * 64,
        "plan_checksum": "c" * 64,
        "child_workflow_id": "actual-child",
        "child_run_id": "actual-run",
        "outcome_checksum": "d" * 64,
        "original_deadline": now + timedelta(seconds=60),
        "approval_deadline": now + timedelta(days=1),
        "paused_at": now,
        "resumed_at": now + timedelta(hours=1),
        "remaining_microseconds": 60_000_000,
        "deadline": now + timedelta(hours=1, seconds=60),
    }
    valid = TaskAgentApprovalExecution.model_validate(body)
    assert valid.remaining_microseconds == 60_000_000
    for field, value in (
        ("remaining_microseconds", 300_000_000),
        ("deadline", now + timedelta(hours=2)),
        ("original_deadline", now + timedelta(seconds=61)),
    ):
        with pytest.raises(ValidationError):
            TaskAgentApprovalExecution.model_validate({**body, field: value})


@pytest.mark.parametrize(
    "fact",
    [
        "round",
        "decision",
        "receipt",
        "command",
        "preparation",
        "run",
        "generation",
        "removed_receipt",
    ],
)
async def test_approval_facts_are_reloaded_after_slow_source_reads(
    monkeypatch: pytest.MonkeyPatch,
    fact: str,
) -> None:
    f, reader, request, _ = await approved_step(monkeypatch)
    original = SqlTaskAgentApprovalSubjects._sources

    async def changed(*args, **kwargs):  # type: ignore[no-untyped-def]
        value = await original(*args, **kwargs)
        if fact == "round":
            f.rounds[f.frame.approval_id, 1].status_view = "rejected"
        elif fact == "decision":
            f.decisions[0].authorization_result = {"allowed": False}
        elif fact == "receipt":
            f.command_receipts[-1].result_code = "rejected"
        elif fact == "command":
            command = f.commands[f.decisions[0].command_id]
            command.payload = {**command.payload, "decision": "rejected"}
        elif fact == "preparation":
            f.subject_operations[f.frame.preparation.operation_id].result_digest = "f" * 64
        elif fact == "run":
            f.run.close_status = "cancelled"
        elif fact == "generation":
            f.chain.current_generation += 1
        else:
            f.command_receipts.clear()
        return value

    monkeypatch.setattr(SqlTaskAgentApprovalSubjects, "_sources", changed)
    with pytest.raises(InvalidMutation):
        await reader.read(request)
