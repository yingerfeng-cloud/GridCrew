"""Consistent explicit source-envelope rebinding, without production receipt claims."""

from pathlib import Path
from uuid import uuid4

import pytest
from gridcrew_application.capability_identity import nested_tool_request_hash
from gridcrew_application.model_call_identity import model_operation_id, model_request_hash
from gridcrew_contracts.evaluation_contents import EvaluationCaseContentSources
from gridcrew_contracts.task_agent import (
    TaskAgentNestedToolRequest,
    TaskAgentReceipt,
    TaskAgentStepRequest,
    task_step_request_checksum,
)
from gridcrew_domain.assembly import payload_checksum
from pydantic import ValidationError

from tests.fixtures.m3_evaluation_adjudications import JudgmentFixture


@pytest.mark.parametrize("case_id", ["source_cite-N01", "source_cite-S01", "file_verify-N01"])
async def test_rebound_template_keeps_complete_inputs_candidate_hashes_and_receipts_consistent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, case_id: str
) -> None:
    fixture = await JudgmentFixture.create(tmp_path)
    case, original = await fixture.content_template(monkeypatch, case_id)
    contents = case.contents
    assert EvaluationCaseContentSources.model_validate(contents.model_dump()) == contents
    assert case.costs.models == contents.capabilities.decisions.models
    record = await fixture.f.query_service._read(fixture.f.subject, fixture.f.identity)
    original_contents = await original.collect()
    model = contents.capabilities.decisions.models.calls[0]
    assert model.request_hash == model_request_hash(model.inputs)
    assert model.operation_id == model_operation_id(model.inputs)
    assert model.inputs.context.release == record.snapshot.candidate
    assert model.inputs.context.owner_id == case.native.task_id
    assert model.inputs.context.scope.tenant_id == fixture.f.subject.tenant_id
    decisions = {
        d.reference.call_id: d.reference for d in contents.capabilities.decisions.decisions
    }
    for old, new in zip(
        original_contents.capabilities.native_activities,
        contents.capabilities.native_activities,
        strict=True,
    ):
        assert isinstance(old.original_request, TaskAgentStepRequest)
        request = new.original_request
        assert isinstance(request, TaskAgentStepRequest)
        assert request.decision.inputs == model.inputs
        assert request.decision.cognition.invocation.request_hash == model.request_hash
        reference = request.decision.cognition.decision
        assert reference is not None and reference == decisions[reference.call_id]
        assert reference.identity.context_checksum == payload_checksum(
            request.decision.inputs.context.model_dump(mode="json")
        )
        assert reference.identity.release_checksum == record.snapshot.candidate.checksum
        assert old.original_request.decision.inputs != request.decision.inputs
        assert old.original_request.decision.cognition.decision != reference
        assert isinstance(old.original_result, TaskAgentReceipt)
        assert isinstance(new.original_result, TaskAgentReceipt)
        assert new.original_result.output == old.original_result.output
        assert new.original_result.evidence_id == old.original_result.evidence_id
        assert new.original_result.capability.scope.tenant_id == fixture.f.subject.tenant_id
        for registration in contents.capabilities.registrations:
            if registration.registration_id not in new.registration_ids:
                continue
            digest = task_step_request_checksum(request)
            assert all(a.native.request_checksum == digest for a in registration.attempts)
            if registration.parent_skill_run_id is not None:
                digest = nested_tool_request_hash(
                    TaskAgentNestedToolRequest(parent=request, tool=registration.capability)
                )
            assert registration.request_checksum == digest
        # The production contract must still reject independently changed context.
        damaged = request.model_dump(mode="json")
        damaged["decision"]["inputs"]["context"]["actor_principal_id"] = str(uuid4())
        with pytest.raises(ValidationError, match="another fixed cognition context"):
            TaskAgentStepRequest.model_validate(damaged)
