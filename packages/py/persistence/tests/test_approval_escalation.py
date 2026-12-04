"""Real original-timeout escalation, source revocation and exact atomic preparation."""

from dataclasses import replace
from datetime import timedelta
from typing import cast
from uuid import uuid4

import pytest
from gridcrew_application import (
    AuthorizationDenied,
    InvalidMutation,
    ResourceConflict,
    ResourceNotFound,
)
from gridcrew_contracts import ApprovalCommandMessage
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.task_agent_approval import TaskAgentApprovalDocument
from gridcrew_contracts.task_agent_approval_round import agent_approval_workflow_input
from gridcrew_contracts.task_agent_escalation import TaskAgentEscalationRequest
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.models import ActivityOperation, AuditEvent, OutboxEvent
from gridcrew_persistence.task_agent_approval_documents import load_approval_document
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from tests.fixtures.m3_approval_escalation import EscalationFixture
from tests.fixtures.m3_approval_review import ApprovalReviewFixture


async def test_escalation_reuses_actual_original_plan_without_new_model_or_approval_decision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EscalationFixture.create(monkeypatch)
    r = await f.timed_out(monkeypatch)
    before = (
        len(f.evidence),
        f.blobs.writes,
        len(f.command_receipts),
        len(f.decisions),
        len(f.rounds),
    )
    ref = await f.escalations.prepare(r)
    assert await f.escalations.prepare(r) == ref
    assert ref.approval_id == r.source.approval_id and ref.round == 2
    doc, actual = await load_approval_document(cast(AsyncSession, f), f.task, ref.operation_id)
    assert actual == ref and doc.request.approver_principal_id == f.manifest.escalation_principal_id
    assert doc.request.escalation_principal_id is None and doc.escalation_origin == r.origin()
    assert (
        doc.request.decision == f.decision_request
        and doc.request.plan_checksum == f.request.plan_checksum
    )
    assert before == (
        len(f.evidence),
        f.blobs.writes,
        len(f.command_receipts),
        len(f.decisions),
        len(f.rounds),
    )
    assert f.rounds[r.source.approval_id, 1].status_view == "timed_out"
    assert (
        f.decisions[0].decision == "timed_out"
        and f.decisions[0].authorization_result["allowed"] is False
    )
    assert (
        len(
            [
                o
                for o in f.subject_operations.values()
                if o.operation_type == "task_agent_approval_escalate"
            ]
        )
        == 1
    )
    assert ref.subject_checksum != r.source.subject_digest
    assert f.bootstrap.inputs.deadline == r.original_deadline


async def test_preassigned_escalation_can_start_after_original_primary_is_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EscalationFixture.create(monkeypatch)
    request = await f.timed_out(monkeypatch)
    assert f.manifest.approver_principal_id is not None
    f.principals[f.manifest.approver_principal_id].status = "disabled"
    reference = await f.escalations.prepare(request)
    document, _ = await load_approval_document(
        cast(AsyncSession, f), f.task, reference.operation_id
    )
    f.frame = agent_approval_workflow_input(document, reference)
    await f.open_round()
    assert f.frame.round == 2 and f.frame.escalation_principal_id is None
    command = f.command("approved")
    command.expires_at = f.clock_time + timedelta(hours=1)
    accepted = await f.approval_store.decide(
        ApprovalCommandMessage(
            tenant_id=f.task.tenant_id,
            task_id=f.task.id,
            approval_id=f.frame.approval_id,
            round=2,
            command_id=command.command_id,
        ),
        workflow_id=f.frame.child_workflow_id,
        run_id="synthetic-child-run",
    )
    assert accepted.phase == "completed" and accepted.approval_outcome is not None
    assert accepted.approval_outcome.decided_by == f.manifest.escalation_principal_id
    assert f.decisions[0].decision == "timed_out" and f.decisions[1].decision == "approved"


@pytest.mark.parametrize(
    "change",
    [
        "winner",
        "receipt",
        "receipt_run",
        "receipt_generation",
        "command",
        "command_hash",
        "source_doc",
        "primary",
        "escalation",
        "actor",
        "permission",
        "native",
        "late_native",
        "input_digest",
        "scope",
        "risk",
    ],
)
async def test_invalid_escalation_cannot_write_preparation_audit_or_model_facts(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = await EscalationFixture.create(monkeypatch)
    r = await f.timed_out(monkeypatch)
    if change == "winner":
        f.decisions[0].decision = "approved"
    elif change == "receipt":
        f.command_receipts[-1].result_code = "approved"
    elif change == "receipt_run":
        f.command_receipts[-1].run_id = "another-child"
    elif change == "receipt_generation":
        f.command_receipts[-1].run_generation += 1
    elif change == "command":
        f.commands[r.outcome.command_id].payload["source"] = "user"
    elif change == "command_hash":
        f.commands[r.outcome.command_id].payload_hash = "e" * 64
    elif change == "source_doc":
        f.subject_operations[r.source.preparation.operation_id].result_digest = "e" * 64
    elif change == "primary":
        f.task.input_manifest = {**f.task.input_manifest, "approver_principal_id": str(uuid4())}
    elif change == "escalation":
        assert r.source.escalation_principal_id is not None
        f.principals[r.source.escalation_principal_id].status = "disabled"
    elif change == "actor":
        f.principals[r.source.execution_principal_id].status = "disabled"
    elif change == "permission":
        f.control_authorization.denied_action = "approval:decide"
    elif change == "native":
        f.escalation_native.denied_at = 1
    elif change == "late_native":
        f.escalation_native.denied_at = 4
    elif change == "input_digest":
        f.task.input_digest = "e" * 64
    elif change == "scope":
        f.task.workspace_id = uuid4()
    elif change == "risk":
        f.task.risk_level = "high"
    before = len(f.subject_operations), len(f.usage_events), len(f.evidence), f.blobs.writes
    with pytest.raises(
        (
            AuthorizationDenied,
            InvalidMutation,
            ResourceConflict,
            ResourceNotFound,
            ModelExecutionProofRejected,
            ValueError,
        )
    ):
        await f.escalations.prepare(r)
    assert before == (
        len(f.subject_operations),
        len(f.usage_events),
        len(f.evidence),
        f.blobs.writes,
    )
    assert len(f.rounds) == 1


@pytest.mark.parametrize("kind", [ActivityOperation, AuditEvent, OutboxEvent])
async def test_escalation_operation_and_audit_outbox_rollback_together(
    monkeypatch: pytest.MonkeyPatch, kind: type[object]
) -> None:
    f = await EscalationFixture.create(monkeypatch)
    r = await f.timed_out(monkeypatch)
    before = len(f.subject_operations), len(f.usage_events)
    f.fail_on = kind
    with pytest.raises(RuntimeError):
        await f.escalations.prepare(r)
    assert before == (len(f.subject_operations), len(f.usage_events))
    f.fail_on = None
    assert (await f.escalations.prepare(r)).round == 2


@pytest.mark.parametrize(
    "change", ["source_round", "source_repeated", "positive", "deadline", "selected", "nil_command"]
)
async def test_escalation_request_cannot_convert_other_outcomes_or_chain(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = await EscalationFixture.create(monkeypatch)
    r = await f.timed_out(monkeypatch)
    data = r.model_dump(mode="json")
    if change == "source_round":
        data["source"]["round"] = 2
    elif change == "source_repeated":
        data["source"]["preparation"]["escalation_origin"] = r.origin().model_dump(mode="json")
        data["source"]["round"] = data["source"]["preparation"]["round"] = 2
        data["outcome"]["round"] = 2
    elif change == "positive":
        data["outcome"]["decision"] = "approved"
    elif change == "deadline":
        data["deadline_at"] = (r.selected_at + timedelta(days=1, seconds=1)).isoformat()
    elif change == "selected":
        data["selected_at"] = (r.source.deadline_at - timedelta(seconds=1)).isoformat()
    elif change == "nil_command":
        data["outcome"]["command_id"] = "00000000-0000-0000-0000-000000000000"
    with pytest.raises(ValidationError):
        TaskAgentEscalationRequest.model_validate(data)


@pytest.mark.parametrize(
    "change",
    [
        "original_timeout",
        "original_command",
        "document_origin",
        "audit",
        "event",
        "audit_actor",
        "event_scope",
    ],
)
async def test_reuse_and_read_revalidate_actual_origin_and_complete_graph(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = await EscalationFixture.create(monkeypatch)
    r = await f.timed_out(monkeypatch)
    ref = await f.escalations.prepare(r)
    if change == "original_timeout":
        f.decisions[0].decision = "rejected"
    elif change == "original_command":
        f.commands[r.outcome.command_id].payload["subject_digest"] = "e" * 64
    elif change == "document_origin":
        op = f.subject_operations[ref.operation_id]
        body = TaskAgentApprovalDocument.model_validate(op.external_receipt).model_dump(mode="json")
        body["escalation_origin"]["source_child_run_id"] = "another-child"
        op.external_receipt = body
        op.result_digest = payload_checksum(body)
    elif change in {"audit", "audit_actor"}:
        audit = next(
            e
            for e in f.usage_events
            if isinstance(e, AuditEvent) and e.action == "approval:escalation_prepared"
        )
        if change == "audit":
            audit.after_summary = {}
        else:
            audit.actor_id = uuid4()
    elif change in {"event", "event_scope"}:
        event = next(
            e
            for e in f.usage_events
            if isinstance(e, OutboxEvent)
            and e.event_type == "gridcrew.approval.escalation_prepared.v1"
        )
        if change == "event":
            event.payload = {}
        else:
            event.workspace_id = uuid4()
    with pytest.raises((InvalidMutation, ResourceConflict)):
        await f.escalations.prepare(r)
    if change not in {"audit", "event", "audit_actor", "event_scope"}:
        with pytest.raises(InvalidMutation):
            await load_approval_document(cast(AsyncSession, f), f.task, ref.operation_id)


class EscalationReviewFixture(EscalationFixture, ApprovalReviewFixture):
    """Reuse actual escalation and read stores with their explicit metadata doubles."""


async def test_assigned_escalation_human_reads_current_recorded_plan_under_current_rights(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = cast(EscalationReviewFixture, await EscalationReviewFixture.review(monkeypatch))
    original_viewer = f.viewer
    await f.escalated(monkeypatch)
    await f.open_round()
    viewer = replace(original_viewer, principal_id=f.frame.approver_principal_id)
    before = len(f.commands), len(f.decisions), f.blobs.reads, f.blobs.writes
    result = await f.reviews.read(viewer, f.frame.approval_id, 2)
    assert result.subject_digest == f.frame.subject_digest
    assert result.input_status == "current" and result.sources[0].title == "合成审批资料 0"
    assert before == (len(f.commands), len(f.decisions), f.blobs.reads, f.blobs.writes)
    with pytest.raises(ResourceNotFound):
        await f.reviews.read(original_viewer, f.frame.approval_id, 2)
    f.control_authorization.denied_action = "approval:read"
    with pytest.raises(AuthorizationDenied):
        await f.reviews.read(viewer, f.frame.approval_id, 2)
