"""Actual checked-parameter/Registry projection with explicit source services."""

import json
from dataclasses import replace

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.agent_decisions import CheckedAgentStep
from gridcrew_application.task_agent_approvals import prepare_task_agent_approval_subject
from gridcrew_contracts.agent_decisions import AgentInputReference, AgentStepInput

from tests.fixtures.m3_approval_subject import ApprovalSubjectFixture
from tests.fixtures.m3_publication_plan import publication_plan_fixture


async def test_read_plan_cannot_prepare_approval_without_an_actual_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await ApprovalSubjectFixture.create(monkeypatch)
    plan, checked = await f.plan_reader.read_checked(f.decision_request)
    with pytest.raises(InvalidMutation, match="checked plan"):
        await prepare_task_agent_approval_subject(
            f.request,
            plan,
            checked,
            f.d.m.release,
            f.d.checker._registry,
            f.d.subject,
            task_risk_level="low",
            require_approval=False,
            input_revision_id=None,
        )


@pytest.mark.parametrize("change", ["write", "deferred"])
async def test_approval_cannot_replace_real_preview_or_materialized_values(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    from gridcrew_application.task_agent_plans import task_agent_plan
    from gridcrew_domain.assembly import payload_checksum

    if change == "write":
        monkeypatch.setattr(
            "tests.fixtures.m3_approval_subject.DecisionFixture", publication_plan_fixture
        )
    f = await ApprovalSubjectFixture.create(monkeypatch)
    _plan, checked = await f.plan_reader.read_checked(f.decision_request)
    step = checked.steps[0]
    steps: tuple[CheckedAgentStep, ...]
    if change == "write":
        assert checked.steps[1].proposal.capability.kind == "tool"
        assert checked.steps[1].contract.effect == "write"
        steps = checked.steps
    else:
        producer = replace(step, proposal=step.proposal.model_copy(update={"step_key": "prior"}))
        values = json.loads(step.arguments_json)
        values.pop("artifact")
        proposal = step.proposal.model_copy(
            update={
                "arguments_json": json.dumps(values),
                "depends_on": ("prior",),
                "input_references": (
                    AgentInputReference(
                        parameter="artifact",
                        value=AgentStepInput(step_key="prior", path=("artifact",)),
                    ),
                ),
            }
        )
        step = replace(step, proposal=proposal, arguments_json=json.dumps(values))
        steps = (producer, step)
    checked = replace(
        checked,
        steps=steps,
        proposal=checked.proposal.model_copy(update={"plan": tuple(s.proposal for s in steps)}),
    )
    candidate = f.decision_request.cognition.decision
    assert candidate is not None
    plan = task_agent_plan(candidate, checked)
    frame = f.request.model_copy(
        update={"plan_checksum": payload_checksum(plan.model_dump(mode="json"))}
    )
    with pytest.raises(InvalidMutation, match=r"preview|materialized"):
        await prepare_task_agent_approval_subject(
            frame,
            plan,
            checked,
            f.d.m.release,
            f.d.checker._registry,
            f.d.subject,
            task_risk_level="low",
            require_approval=True,
            input_revision_id=None,
        )
