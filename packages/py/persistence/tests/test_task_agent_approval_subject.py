"""Real stored model/plan/subject checks; infrastructure and IAM are explicit doubles."""

import json
from copy import deepcopy
from datetime import timedelta
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, IdempotencyConflict, InvalidMutation
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.task_agent_approval import TaskAgentApprovalDocument
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.models import AuditEvent, OutboxEvent

from tests.fixtures.m3_approval_subject import ApprovalSubjectFixture


async def test_actual_checked_parameters_and_current_registry_are_atomically_prepared(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await ApprovalSubjectFixture.create(monkeypatch)
    original = deepcopy(f.task.input_manifest), f.task.input_digest
    before = len(f.evidence), len(f.usage_events), f.call.attempt_count, f.reservation.amount
    ref = await f.subject_preparer.prepare(f.request)
    assert len(f.subject_operations) == 1 and f.subject_native_calls >= 7
    op = f.subject_operations[ref.operation_id]
    doc = TaskAgentApprovalDocument.model_validate(op.external_receipt)
    assert (
        payload_checksum(doc.model_dump(mode="json")) == ref.document_checksum == op.result_digest
    )
    assert doc.request == f.request and doc.subject.plan_checksum == f.request.plan_checksum
    value = json.loads(doc.parameters[0].parameters_json)
    assert value["expected_size_bytes"] == f.d.m.sources[1].size_bytes
    assert doc.subject.steps[0].parameters_checksum == payload_checksum(value)
    assert doc.subject.steps[0].capability == f.d.skill and doc.subject.risk_level == "low"
    assert (
        "parameters_json" not in ref.model_dump_json()
        and "arguments_json" not in ref.model_dump_json()
    )
    added = f.usage_events[before[1] :]
    assert (
        len(added) == 2 and isinstance(added[0], AuditEvent) and isinstance(added[1], OutboxEvent)
    )
    assert "expected_size_bytes" not in json.dumps(added[0].after_summary)
    assert "expected_size_bytes" not in json.dumps(added[1].payload)
    assert (len(f.evidence), f.call.attempt_count, f.reservation.amount) == (
        before[0],
        before[2],
        before[3],
    )
    assert original == (f.task.input_manifest, f.task.input_digest)
    assert await f.subject_preparer.prepare(f.request) == ref
    assert len(f.subject_operations) == 1 and len(f.usage_events) == before[1] + 2


async def test_dependency_risk_cannot_be_lowered_by_read_only_skill_or_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await ApprovalSubjectFixture.create(monkeypatch, dependency_risk="critical")
    ref = await f.subject_preparer.prepare(f.request)
    doc = TaskAgentApprovalDocument.model_validate(
        f.subject_operations[ref.operation_id].external_receipt
    )
    assert doc.subject.task_risk_level == "low"
    assert doc.subject.risk_level == doc.subject.steps[0].risk_level == "critical"
    assert doc.subject.steps[0].effect == "read"


async def test_control_permission_refusal_precedes_protected_source_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await ApprovalSubjectFixture.create(monkeypatch)
    f.d.registry.get_object.reset_mock()
    f.d.registry.get_version.reset_mock()
    f.control_authorization.denied_action = "execution:operate"
    with pytest.raises(AuthorizationDenied):
        await f.subject_preparer.prepare(f.request)
    f.d.registry.get_object.assert_not_called()
    f.d.registry.get_version.assert_not_called()
    assert not f.subject_operations


@pytest.mark.parametrize(
    "change",
    [
        "plan",
        "assignment",
        "escalation",
        "self_approval",
        "actor",
        "human",
        "human_permission",
        "execution_permission",
        "native",
        "release",
        "build",
        "input",
        "round",
        "deadline",
        "source_registry",
    ],
)
async def test_invalid_approval_source_has_no_subject_round_call_or_outbox(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = await ApprovalSubjectFixture.create(monkeypatch)
    if change == "plan":
        f.request = f.request.model_copy(update={"plan_checksum": "e" * 64})
    elif change == "assignment":
        f.request = f.request.model_copy(update={"approver_principal_id": uuid4()})
    elif change == "escalation":
        f.request = f.request.model_copy(update={"escalation_principal_id": uuid4()})
    elif change == "self_approval":
        f.task.requester_principal_id = f.request.approver_principal_id
    elif change == "actor":
        f.principals[f.request.decision.inputs.context.actor_principal_id].status = "disabled"
    elif change == "human":
        f.principals[f.request.approver_principal_id].status = "disabled"
    elif change == "human_permission":
        f.control_authorization.denied_action = "approval:decide"
    elif change == "execution_permission":
        f.control_authorization.denied_action = "execution:operate"
    elif change == "native":
        f.subject_native_denied = True
    elif change == "release":
        f.release.status = "disabled"
    elif change == "build":
        f.chain.worker_build_id = f.run.worker_build_id = "other"
    elif change == "input":
        f.task.input_digest = "e" * 64
    elif change == "round":
        f.request = f.request.model_copy(update={"round": 2})
    elif change == "deadline":
        f.request = f.request.model_copy(
            update={"deadline_at": f.request.deadline_at - timedelta(days=2)}
        )
    else:
        f.d.status = "disabled"
    before = len(f.evidence), len(f.usage_events), f.call.attempt_count
    with pytest.raises(
        (InvalidMutation, IdempotencyConflict, AuthorizationDenied, ModelExecutionProofRejected)
    ):
        await f.subject_preparer.prepare(f.request)
    assert not f.subject_operations
    assert before == (len(f.evidence), len(f.usage_events), f.call.attempt_count)


@pytest.mark.parametrize(
    "change", ["deadline", "correlation", "parameters", "checksum", "operation"]
)
async def test_retry_cannot_replace_original_subject_or_time(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = await ApprovalSubjectFixture.create(monkeypatch)
    ref = await f.subject_preparer.prepare(f.request)
    op = f.subject_operations[ref.operation_id]
    if change == "deadline":
        f.request = f.request.model_copy(
            update={"deadline_at": f.request.deadline_at + timedelta(seconds=1)}
        )
    elif change == "correlation":
        f.request = f.request.model_copy(update={"correlation_id": "other"})
    elif change == "checksum":
        op.result_digest = "e" * 64
    elif change == "operation":
        op.operation_type = "other"
    else:
        assert op.external_receipt is not None
        op.external_receipt = {**op.external_receipt, "parameters": []}
    with pytest.raises(IdempotencyConflict):
        await f.subject_preparer.prepare(f.request)
    assert len(f.subject_operations) == 1


@pytest.mark.parametrize("change", ["native", "authorization"])
async def test_revocation_after_parameter_and_registry_reads_rolls_back_before_subject_write(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    from gridcrew_application.task_agent_approvals import prepare_task_agent_approval_subject
    from gridcrew_persistence import task_agent_approval_opening as module

    f = await ApprovalSubjectFixture.create(monkeypatch)
    original = prepare_task_agent_approval_subject

    async def after(*args, **kwargs):  # type: ignore[no-untyped-def]
        result = await original(*args, **kwargs)
        if change == "native":
            f.subject_native_denied = True
        else:
            f.control_authorization.denied_action = "approval:decide"
        return result

    monkeypatch.setattr(module, "prepare_task_agent_approval_subject", after)
    before = len(f.usage_events)
    with pytest.raises((AuthorizationDenied, ModelExecutionProofRejected)):
        await f.subject_preparer.prepare(f.request)
    assert not f.subject_operations and len(f.usage_events) == before


async def test_outbox_failure_does_not_leave_an_approval_subject(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await ApprovalSubjectFixture.create(monkeypatch)
    original = f.add

    def add(row):  # type: ignore[no-untyped-def]
        if isinstance(row, OutboxEvent):
            raise RuntimeError("synthetic outbox failure")
        original(row)

    monkeypatch.setattr(f, "add", add)
    before = len(f.usage_events)
    with pytest.raises(RuntimeError, match="synthetic outbox failure"):
        await f.subject_preparer.prepare(f.request)
    assert not f.subject_operations and len(f.usage_events) == before
