"""Server-only read scheduling hints; doubles never grant execution permission."""

import hashlib
from dataclasses import replace
from uuid import uuid4

import pytest
from gridcrew_application.task_agent_plans import task_agent_plan
from gridcrew_contracts.agent_evidence import AgentDecisionEvidenceReference
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.task_agent import READ_EXECUTION_PROFILE, task_plan_request_checksum
from pydantic import ValidationError

from tests.fixtures.m3_agent_decisions import DecisionFixture
from tests.fixtures.m3_model_call_inputs import inputs
from tests.fixtures.m3_task_plan import plan_request


async def test_hint_requires_explicit_new_protocol_and_complete_server_checked_read() -> None:
    f = DecisionFixture()
    checked = await f.check()
    evidence = AgentDecisionEvidenceReference(
        evidence_id=uuid4(),
        evidence_checksum="b" * 64,
        call_id=uuid4(),
        receipt_id=uuid4(),
        identity=checked.proposal.identity,
        result="checked_candidate",
        reason_code="agent.decision.checked_candidate",
    )
    legacy = task_agent_plan(evidence, checked)
    assert legacy.read_execution_profile is None
    assert "read_execution_profile" not in legacy.model_dump(mode="json")
    current = task_agent_plan(evidence, checked, read_execution_profile=READ_EXECUTION_PROFILE)
    assert current.read_execution_profile == READ_EXECUTION_PROFILE
    assert current.steps == legacy.steps
    assert current.model_dump(exclude={"read_execution_profile"}) == legacy.model_dump()
    for step in checked.steps:
        assert step.contract.effect == "read" and not step.missing_parameters
    blocked = replace(checked, requires_approval=True)
    assert (
        task_agent_plan(
            evidence, blocked, read_execution_profile=READ_EXECUTION_PROFILE
        ).read_execution_profile
        is None
    )
    draft = replace(
        checked,
        steps=tuple(
            replace(s, contract=replace(s.contract, effect="draft")) for s in checked.steps
        ),
    )
    assert (
        task_agent_plan(
            evidence, draft, read_execution_profile=READ_EXECUTION_PROFILE
        ).read_execution_profile
        is None
    )


def test_absent_protocol_preserves_exact_legacy_request_bytes_and_checksum() -> None:
    request = plan_request(inputs())
    original = request.model_dump(mode="json")
    assert "read_execution_profile" not in original
    assert (
        task_plan_request_checksum(request) == hashlib.sha256(assembly_bytes(original)).hexdigest()
    )
    current = request.model_copy(update={"read_execution_profile": READ_EXECUTION_PROFILE})
    assert current.model_dump(exclude={"read_execution_profile"}) == request.model_dump()
    assert task_plan_request_checksum(current) != task_plan_request_checksum(request)
    with pytest.raises(ValidationError):
        type(request).model_validate({**original, "read_execution_profile": "allow-all-writes"})
