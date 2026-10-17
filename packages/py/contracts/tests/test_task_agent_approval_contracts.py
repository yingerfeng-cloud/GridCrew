"""Protected approval facts, actor separation and digest coverage, never a permit."""

from datetime import timedelta
from uuid import UUID

import pytest
from gridcrew_contracts.task_agent_approval import (
    TaskAgentApprovalDocument,
    TaskAgentApprovalOpenRequest,
    task_agent_approval_open_checksum,
    task_agent_approval_subject_checksum,
)
from gridcrew_contracts.task_agent_inputs import TaskAgentInputManifest
from pydantic import ValidationError

from tests.fixtures.m3_approval_subject import ApprovalSubjectFixture


@pytest.mark.parametrize(
    "change", ["nil", "self", "same_escalation", "round", "bool", "time", "operation"]
)
async def test_invalid_approval_opening_is_rejected(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = await ApprovalSubjectFixture.create(monkeypatch)
    data = f.request.model_dump()
    if change == "nil":
        data["approver_principal_id"] = UUID(int=0)
    elif change == "self":
        data["approver_principal_id"] = f.request.decision.inputs.context.actor_principal_id
    elif change == "same_escalation":
        data["escalation_principal_id"] = data["approver_principal_id"]
    elif change == "round":
        data["round"] = 7
    elif change == "bool":
        data["round"] = True
    elif change == "time":
        data["deadline_at"] = f.request.deadline_at.replace(tzinfo=None)
    else:
        data["decision"]["inputs"]["operation"] = "understand"
    with pytest.raises(ValidationError):
        TaskAgentApprovalOpenRequest.model_validate(data)


@pytest.mark.parametrize(
    "change", ["arguments", "sources", "revision", "risk", "write", "scope", "step", "deadline"]
)
async def test_subject_document_cannot_replace_exact_parameters_or_identity(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = await ApprovalSubjectFixture.create(monkeypatch)
    ref = await f.subject_preparer.prepare(f.request)
    op = f.subject_operations[ref.operation_id]
    assert op.external_receipt is not None
    data = TaskAgentApprovalDocument.model_validate(op.external_receipt).model_dump(mode="json")
    if change == "arguments":
        data["parameters"][0]["parameters_json"] = "{}"
    elif change == "sources":
        data["subject"]["sources"] = data["subject"]["sources"][:1]
    elif change == "revision":
        data["subject"]["input_revision"] = 2
    elif change == "risk":
        data["subject"]["risk_level"] = "critical"
    elif change == "write":
        data["subject"]["steps"][0]["effect"] = "write"
    elif change == "scope":
        data["subject"]["scope"]["workspace_id"] = str(UUID(int=123))
    elif change == "step":
        data["subject"]["steps"][0]["step_key"] = "other"
    else:
        data["prepared_at"] = data["request"]["decision"]["inputs"]["deadline"]
    with pytest.raises(ValidationError):
        TaskAgentApprovalDocument.model_validate(data)


async def test_approval_digest_covers_round_assignment_and_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await ApprovalSubjectFixture.create(monkeypatch)
    reference = await f.subject_preparer.prepare(f.request)
    doc = TaskAgentApprovalDocument.model_validate(
        f.subject_operations[reference.operation_id].external_receipt
    )
    changed = doc.model_copy(
        update={
            "request": f.request.model_copy(
                update={"deadline_at": f.request.deadline_at + timedelta(seconds=1)}
            )
        }
    )
    assert (
        task_agent_approval_subject_checksum(changed, reference.approval_id)
        != reference.subject_checksum
    )
    assert task_agent_approval_open_checksum(changed.request) != task_agent_approval_open_checksum(
        f.request
    )


async def test_optional_assignment_does_not_rewrite_old_manifest_wire(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await ApprovalSubjectFixture.create(monkeypatch)
    old = f.manifest.model_dump()
    old.pop("approver_principal_id")
    old.pop("escalation_principal_id")
    assert TaskAgentInputManifest.model_validate(old).model_dump() == old
