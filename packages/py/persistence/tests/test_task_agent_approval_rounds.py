"""Actual old approval store consumes protected Agent subjects; infrastructure is doubled."""

from datetime import datetime, timedelta
from typing import cast
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_contracts import ApprovalCommandMessage
from gridcrew_persistence import model_execution
from gridcrew_persistence.models import ActivityOperation, OutboxEvent
from sqlalchemy.ext.asyncio import AsyncSession

from tests.fixtures.m3_approval_round import ApprovalRoundFixture


async def test_actual_round_begin_rechecks_sources_and_reuses_exact_preparation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await ApprovalRoundFixture.create(monkeypatch)
    before = len(f.subject_operations), len(f.evidence), len(f.usage_events)
    opened = await f.open_round()
    assert opened == f.frame
    assert f.approvals[opened.approval_id].approval_type == "agent_plan"
    record = f.rounds[opened.approval_id, opened.round]
    assert record.target_action == "task:execute_agent_plan" and record.status_view == "pending"
    assert await f.open_round() == opened
    assert (len(f.subject_operations), len(f.evidence), len(f.usage_events)) == (
        before[0],
        before[1],
        before[2] + 2,
    )
    events = [
        e
        for e in f.usage_events
        if isinstance(e, OutboxEvent) and e.event_type == "gridcrew.approval.round_opened.v1"
    ]
    assert len(events) == 1
    assert "parameters_json" not in str(events[0].payload)
    assert len(f.rounds) == 1 and not f.decisions and not f.command_receipts
    assert f.round_native_calls >= 6


@pytest.mark.parametrize(
    "decision", ["approved", "rejected", "changes_requested", "conditionally_approved"]
)
async def test_original_human_command_records_one_agent_subject_decision_and_receipt(
    monkeypatch: pytest.MonkeyPatch,
    decision: str,
) -> None:
    f = await ApprovalRoundFixture.create(monkeypatch)
    await f.open_round()
    command = f.command(decision)
    message = ApprovalCommandMessage(
        tenant_id=f.task.tenant_id,
        task_id=f.task.id,
        approval_id=f.frame.approval_id,
        command_id=command.command_id,
        round=1,
    )
    first = await f.approval_store.decide(
        message, workflow_id=f.frame.child_workflow_id, run_id="synthetic-child-run"
    )
    assert first.phase == "completed" and first.approval_outcome is not None
    assert first.approval_outcome.subject_digest == f.frame.subject_digest
    assert first.approval_outcome.decision == decision
    assert len(f.decisions) == 1 and len(f.command_receipts) == 2
    assert (
        await f.approval_store.decide(
            message, workflow_id=f.frame.child_workflow_id, run_id="synthetic-child-run"
        )
        == first
    )
    assert len(f.decisions) == 1 and len(f.command_receipts) == 2
    operation = await f.get(ActivityOperation, (f.task.tenant_id, f.frame.preparation.operation_id))
    assert operation.operation_type == "task_agent_approval_prepare"


@pytest.mark.parametrize("action", ["approval:decide", "execution:operate"])
async def test_round_revocation_precedes_protected_byte_reads(
    monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    f = await ApprovalRoundFixture.create(monkeypatch)
    f.control_authorization.denied_action = action
    before = f.blobs.reads
    with pytest.raises(AuthorizationDenied):
        await f.open_round()
    assert f.blobs.reads == before and not f.rounds and not f.approvals


@pytest.mark.parametrize(
    "change",
    [
        "source_bytes",
        "decision_metadata",
        "preparation_hash",
        "current_generation",
        "input_digest",
        "assignee",
        "release_status",
        "native_cancel",
        "checker_drift",
        "task_risk",
    ],
)
async def test_original_round_refuses_changed_source_or_current_facts_without_registration(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = await ApprovalRoundFixture.create(monkeypatch)
    candidate = f.decision_request.cognition.decision
    assert candidate is not None
    if change == "source_bytes":
        source = f.evidence[candidate.evidence_id]
        key = source.verification_details["object_key"]
        assert isinstance(key, str)
        f.blobs.data[key] += b"changed"
    elif change == "decision_metadata":
        f.evidence[candidate.evidence_id].checksum = "f" * 64
    elif change == "preparation_hash":
        f.subject_operations[f.frame.preparation.operation_id].result_digest = "f" * 64
    elif change == "current_generation":
        f.chain.current_generation += 1
    elif change == "input_digest":
        f.task.input_digest = "f" * 64
    elif change == "assignee":
        f.task.input_manifest = {**f.task.input_manifest, "approver_principal_id": str(uuid4())}
    elif change == "release_status":
        f.release.status = "revoked"
    elif change == "native_cancel":
        f.round_native_denied = True
    elif change == "checker_drift":
        f.producer._checker_checksum = "f" * 64
    else:
        f.task.risk_level = "critical"
    with pytest.raises((ValueError, InvalidMutation, AuthorizationDenied)):
        await f.open_round()
    assert not f.rounds and not f.approvals and not f.decisions and not f.command_receipts


async def test_expired_model_deadline_stays_closed_while_the_human_subject_remains_readable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await ApprovalRoundFixture.create(monkeypatch)
    deadline = f.decision_request.inputs.deadline

    class Later(datetime):
        @classmethod
        def now(cls, tz=None):  # type: ignore[no-untyped-def]
            return deadline + timedelta(seconds=1)

    monkeypatch.setattr(model_execution, "datetime", Later)
    with pytest.raises(InvalidMutation, match="deadline"):
        await model_execution._binding(
            cast(AsyncSession, f), f.task, f.decision_request.inputs, "claim"
        )
    assert await f.open_round() == f.frame
    assert f.decision_request.inputs.deadline == deadline and len(f.receipts) == 1


async def test_timeout_records_negative_fact_even_after_source_or_permission_revocation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await ApprovalRoundFixture.create(monkeypatch)
    await f.open_round()
    f.control_authorization.denied_action = "approval:decide"
    f.release.status = "revoked"
    f.blobs.data.clear()
    outcome = await f.approval_store.timeout(
        f.frame, workflow_id=f.frame.child_workflow_id, run_id="synthetic-child-run"
    )
    assert outcome.decision == "timed_out"
    assert (
        await f.approval_store.timeout(
            f.frame, workflow_id=f.frame.child_workflow_id, run_id="synthetic-child-run"
        )
        == outcome
    )
    assert len(f.decisions) == 1 and len(f.command_receipts) == 1


async def test_late_native_cancel_and_outbox_failure_do_not_commit_a_human_decision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await ApprovalRoundFixture.create(monkeypatch)
    await f.open_round()
    command = f.command()
    message = ApprovalCommandMessage(
        tenant_id=f.task.tenant_id,
        task_id=f.task.id,
        approval_id=f.frame.approval_id,
        command_id=command.command_id,
        round=1,
    )
    add = f.add

    def fail_outbox(row):  # type: ignore[no-untyped-def]
        if isinstance(row, OutboxEvent):
            raise RuntimeError("synthetic-outbox-down")
        add(row)

    monkeypatch.setattr(f, "add", fail_outbox)
    with pytest.raises(RuntimeError, match="synthetic-outbox"):
        await f.approval_store.decide(
            message, workflow_id=f.frame.child_workflow_id, run_id="synthetic-child-run"
        )
    assert not f.decisions and not f.command_receipts
    assert f.rounds[f.frame.approval_id, 1].status_view == "pending"
    monkeypatch.setattr(f, "add", add)
    monkeypatch.setattr(
        f.round_reader.native, "verify", AsyncMock(side_effect=ValueError("synthetic-cancelled"))
    )
    denied = await f.approval_store.decide(
        message, workflow_id=f.frame.child_workflow_id, run_id="synthetic-child-run"
    )
    assert denied.phase == "rejected" and not f.decisions
    assert f.rounds[f.frame.approval_id, 1].status_view == "pending"


@pytest.mark.parametrize("late_change", ["cancel", "permission"])
async def test_last_fence_rolls_back_decision_receipts_audit_and_outbox_after_fact_io(
    monkeypatch: pytest.MonkeyPatch,
    late_change: str,
) -> None:
    f = await ApprovalRoundFixture.create(monkeypatch)
    await f.open_round()
    before = len(f.usage_events)
    command = f.command()
    message = ApprovalCommandMessage(
        tenant_id=f.task.tenant_id,
        task_id=f.task.id,
        approval_id=f.frame.approval_id,
        command_id=command.command_id,
        round=1,
    )
    assert f.round_reader.native is not None
    native = f.round_reader.native.verify

    async def after_facts(frame, phase):  # type: ignore[no-untyped-def]
        if f.decisions:
            if late_change == "cancel":
                raise ValueError("synthetic-cancel-after-fact-io")
            f.control_authorization.denied_action = "approval:decide"
        await native(frame, phase)

    if late_change == "cancel":
        monkeypatch.setattr(f.round_reader.native, "verify", after_facts)
    else:
        add = f.add

        def revoke_after_outbox(row):  # type: ignore[no-untyped-def]
            add(row)
            if isinstance(row, OutboxEvent):
                f.control_authorization.denied_action = "approval:decide"

        monkeypatch.setattr(f, "add", revoke_after_outbox)
    with pytest.raises((ValueError, AuthorizationDenied)):
        await f.approval_store.decide(
            message, workflow_id=f.frame.child_workflow_id, run_id="synthetic-child-run"
        )
    assert not f.decisions and not f.command_receipts and len(f.usage_events) == before
    assert f.rounds[f.frame.approval_id, 1].status_view == "pending"


async def test_opposite_command_after_a_winner_is_rejected_without_replacing_its_fact(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await ApprovalRoundFixture.create(monkeypatch)
    await f.open_round()
    for decision in ("approved", "rejected"):
        command = f.command(decision)
        result = await f.approval_store.decide(
            ApprovalCommandMessage(
                tenant_id=f.task.tenant_id,
                task_id=f.task.id,
                approval_id=f.frame.approval_id,
                command_id=command.command_id,
                round=1,
            ),
            workflow_id=f.frame.child_workflow_id,
            run_id="synthetic-child-run",
        )
        assert result.phase == ("completed" if decision == "approved" else "rejected")
    assert len(f.decisions) == 1 and f.decisions[0].decision == "approved"


async def test_execution_requester_still_requires_a_distinct_human_approver(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await ApprovalRoundFixture.create(monkeypatch)
    f.task.requester_principal_id = f.manifest.execution_principal_id
    assert await f.open_round() == f.frame


async def test_open_round_outbox_failure_rolls_back_approval_round_and_audit_together(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await ApprovalRoundFixture.create(monkeypatch)
    before = len(f.usage_events)
    add = f.add

    def fail_opened(row):  # type: ignore[no-untyped-def]
        if isinstance(row, OutboxEvent) and row.event_type == "gridcrew.approval.round_opened.v1":
            raise RuntimeError("synthetic-round-outbox-down")
        add(row)

    monkeypatch.setattr(f, "add", fail_opened)
    with pytest.raises(RuntimeError, match="synthetic-round-outbox"):
        await f.open_round()
    assert not f.approvals and not f.rounds and len(f.usage_events) == before
