"""Real checked write-plan projection; no preview, approval or external operation occurs."""

import json
from uuid import uuid4

import pytest
from gridcrew_application.agent_decisions import AgentDecisionError, CheckedAgentDecision
from gridcrew_application.task_agent_plans import task_agent_plan
from gridcrew_contracts.agent_evidence import AgentDecisionEvidenceReference
from gridcrew_contracts.document_publications import PUBLICATION_TOOL_BINDING
from gridcrew_contracts.runtime_policies import AutonomyPolicyDefinition
from gridcrew_contracts.task_agent import TaskAgentPlan
from gridcrew_domain.assembly import payload_checksum

from tests.fixtures.m3_publication_plan import publication_plan_fixture


def evidence(checked: CheckedAgentDecision) -> AgentDecisionEvidenceReference:
    return AgentDecisionEvidenceReference(
        call_id=uuid4(),
        receipt_id=uuid4(),
        evidence_id=uuid4(),
        evidence_checksum="b" * 64,
        identity=checked.proposal.identity,
        result="checked_candidate",
        reason_code="agent.checked",
    )


@pytest.mark.parametrize("disposition", ["execute", "request_approval", "request_input"])
async def test_actual_checked_write_requires_preview_and_independent_approval(
    disposition: str,
) -> None:
    f = publication_plan_fixture()
    publication_contract = next(
        c for c in f.contracts if c.binding.binding_id == PUBLICATION_TOOL_BINDING
    )
    f.decision["disposition"] = disposition
    if disposition == "execute":
        with pytest.raises(AgentDecisionError, match="approval_required"):
            await f.check()
        return
    if disposition == "request_input":
        step = f.decision["plan"][1]
        arguments = json.loads(step["arguments_json"])
        arguments.pop("expected_version")
        step["arguments_json"] = json.dumps(arguments)
        f.decision["missing_inputs"] = [
            {
                "step_key": "publish",
                "parameter": "expected_version",
                "input_schema_checksum": publication_contract.binding.input_schema_checksum,
                "reason": "Synthetic missing current version",
            }
        ]
    checked = await f.check()
    plan = task_agent_plan(evidence(checked), checked)
    assert plan.requires_approval and plan.preview_requirements is not None
    assert len(plan.preview_requirements) == 1 and sum(s.tool_operations for s in plan.steps) == 4
    ref = plan.preview_requirements[0]
    assert ref.step_key == "publish" and ref.capability == checked.steps[1].proposal.capability
    assert (ref.binding_id, ref.input_schema_checksum) == (
        publication_contract.binding.binding_id,
        publication_contract.binding.input_schema_checksum,
    )
    assert "synthetic.publication.private" not in plan.model_dump_json()
    assert "arguments_json" not in plan.model_dump_json()
    if disposition == "request_input":
        assert plan.input_requirements is not None


@pytest.mark.parametrize(
    "change", ["unplanned", "capability", "duplicate", "no_approval", "refusal"]
)
async def test_preview_requirement_cannot_refer_to_another_step_or_grant_permission(
    change: str,
) -> None:
    checked = await publication_plan_fixture().check()
    plan = task_agent_plan(evidence(checked), checked)
    body = plan.model_dump(mode="json")
    requirement = body["preview_requirements"][0]
    if change == "unplanned":
        requirement["step_key"] = "unplanned"
    elif change == "capability":
        requirement["capability"]["object_id"] = str(uuid4())
    elif change == "duplicate":
        body["preview_requirements"].append(requirement)
    elif change == "no_approval":
        body["requires_approval"] = False
    else:
        body["disposition"] = "refuse"
    with pytest.raises(ValueError):
        TaskAgentPlan.model_validate(body)


async def test_default_read_plan_and_legacy_history_keep_omitted_unknown_preview_bytes() -> None:
    from tests.fixtures.m3_agent_decisions import DecisionFixture

    checked = await DecisionFixture().check()
    plan = task_agent_plan(evidence(checked), checked)
    assert plan.preview_requirements is None and "preview_requirements" not in plan.model_dump(
        mode="json"
    )
    old = plan.model_dump(mode="json")
    assert TaskAgentPlan.model_validate(old).model_dump(mode="json") == old
    assert payload_checksum(
        TaskAgentPlan.model_validate(old).model_dump(mode="json")
    ) == payload_checksum(old)


async def test_lower_autonomy_still_refuses_actual_write_before_any_preview() -> None:
    f = publication_plan_fixture()
    f.autonomy = AutonomyPolicyDefinition(name="Synthetic L2", maximum_level="L2")
    f.set_policy()
    f.rebind()
    from gridcrew_application.agent_decisions import decision_identity

    f.decision["identity"] = decision_identity(f.m.request).model_dump(mode="json")
    with pytest.raises(AgentDecisionError, match="autonomy_exceeded"):
        await f.check()


async def test_model_cannot_inject_a_server_preview_declaration() -> None:
    from gridcrew_application.gateways import StructuredOutputError

    f = publication_plan_fixture()
    f.decision["preview_requirements"] = []
    with pytest.raises(StructuredOutputError):
        await f.check()
