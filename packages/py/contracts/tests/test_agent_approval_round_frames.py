"""Typed child frames bind protected references and remain distinct from file delivery."""

from typing import cast

import pytest
from gridcrew_contracts.task_agent_approval import TaskAgentApprovalDocument
from gridcrew_contracts.task_agent_approval_round import (
    HumanApprovalInput,
    TaskAgentApprovalWorkflowInput,
    agent_approval_workflow_input,
)
from gridcrew_temporal_workflows import DATA_CONVERTER

from tests.fixtures.m3_approval_round import ApprovalRoundFixture


async def test_actual_temporal_converter_preserves_the_agent_branch_and_reference_only_shape(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await ApprovalRoundFixture.create(monkeypatch)
    payloads = await DATA_CONVERTER.encode([f.frame])
    decoded = await DATA_CONVERTER.decode(payloads, [cast(type, HumanApprovalInput)])
    assert decoded == [f.frame] and isinstance(decoded[0], TaskAgentApprovalWorkflowInput)
    wire = f.frame.model_dump_json()
    assert all(
        name not in wire
        for name in ("source_checksum", "output_checksum", "parameters_json", "candidate_b64")
    )


@pytest.mark.parametrize("field", ["document_checksum", "subject_checksum"])
async def test_child_builder_refuses_a_reference_to_different_protected_bytes(
    monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    f = await ApprovalRoundFixture.create(monkeypatch)
    document = TaskAgentApprovalDocument.model_validate(
        f.subject_operations[f.frame.preparation.operation_id].external_receipt
    )
    with pytest.raises(ValueError, match="reference differs"):
        agent_approval_workflow_input(
            document, f.frame.preparation.model_copy(update={field: "f" * 64})
        )
