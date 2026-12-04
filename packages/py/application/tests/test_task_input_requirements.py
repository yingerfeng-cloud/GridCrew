"""Server-derived missing fields; explicit source/IAM/native doubles, no human wait."""

from dataclasses import replace
from uuid import uuid4

import pytest
from gridcrew_application.agent_decisions import AgentDecisionError, CheckedAgentDecision
from gridcrew_application.task_agent_plans import task_agent_plan
from gridcrew_contracts.agent_evidence import AgentDecisionEvidenceReference
from gridcrew_domain.assembly import payload_checksum
from pydantic import TypeAdapter

from tests.fixtures.m3_agent_decisions import DecisionFixture


def evidence(checked: CheckedAgentDecision) -> AgentDecisionEvidenceReference:
    return AgentDecisionEvidenceReference(
        evidence_id=uuid4(),
        evidence_checksum="a" * 64,
        call_id=uuid4(),
        receipt_id=uuid4(),
        identity=checked.proposal.identity,
        result="checked_candidate",
        reason_code="agent.decision.checked_candidate",
    )


async def test_checked_parameters_retain_exact_deployed_schemas_without_model_text() -> None:
    f = DecisionFixture()
    f.request_input("expected_size_bytes", "expected_media_type")
    checked = await f.check()
    plan = task_agent_plan(evidence(checked), checked)
    assert plan.input_requirements is not None
    assert [(r.step_key, r.parameter) for r in plan.input_requirements] == [
        ("verify", "expected_media_type"),
        ("verify", "expected_size_bytes"),
    ]
    contract = checked.steps[0].contract
    for requirement in plan.input_requirements:
        assert requirement.capability == f.skill
        assert requirement.input_schema_checksum == contract.binding.input_schema_checksum
        assert requirement.parameter_schema_checksum == payload_checksum(
            TypeAdapter(
                contract.input_type.model_fields[requirement.parameter].rebuild_annotation()
            ).json_schema()
        )
    assert f.native_calls == 2
    serialized = plan.model_dump_json()
    for raw in ("synthetic-private", "goal_summary", "arguments_json", "rationale", '"reason":'):
        assert raw not in serialized
    with pytest.raises(AgentDecisionError, match="parameters_incomplete"):
        checked.materialize("verify", {})


async def test_same_field_in_two_steps_stays_two_distinct_requirements() -> None:
    f = DecisionFixture()
    f.decision["plan"] = [f.step("second"), f.step("first")]
    f.request_input("expected_size_bytes", step_key="second")
    f.request_input("expected_size_bytes", step_key="first")
    checked = await f.check()
    ref = evidence(checked)
    plan = task_agent_plan(ref, checked)
    assert [s.step_key for s in plan.steps] == ["second", "first"]
    assert plan.input_requirements is not None
    assert [(r.step_key, r.parameter) for r in plan.input_requirements] == [
        ("first", "expected_size_bytes"),
        ("second", "expected_size_bytes"),
    ]
    reordered = replace(
        checked,
        proposal=checked.proposal.model_copy(
            update={"missing_inputs": tuple(reversed(checked.proposal.missing_inputs))}
        ),
    )
    assert task_agent_plan(ref, reordered) == plan


@pytest.mark.parametrize("disposition", ["execute", "refuse", "handoff", "request_approval"])
async def test_other_dispositions_do_not_gain_an_empty_missing_fields_placeholder(
    disposition: str,
) -> None:
    f = DecisionFixture()
    f.decision["disposition"] = disposition
    if disposition in {"refuse", "handoff"}:
        f.decision["plan"] = []
    checked = await f.check()
    plan = task_agent_plan(evidence(checked), checked)
    assert plan.input_requirements is None
    assert "input_requirements" not in plan.model_dump()


@pytest.mark.parametrize(
    "change",
    [
        "identity",
        "unchecked_evidence",
        "duplicate",
        "missing_checked_field",
        "extra_checked_field",
        "unknown_field",
        "different_schema",
        "other_step",
        "checked_step_changed",
        "deployed_schema_changed",
    ],
)
async def test_inconsistent_internal_metadata_cannot_describe_a_human_input_field(
    change: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = DecisionFixture()
    f.request_input("expected_size_bytes")
    checked = await f.check()
    ref = evidence(checked)
    requirement = checked.proposal.missing_inputs[0]
    if change == "identity":
        ref = ref.model_copy(
            update={"identity": ref.identity.model_copy(update={"input_revision": 2})}
        )
    elif change == "unchecked_evidence":
        ref = ref.model_copy(update={"result": "rejected"})
    elif change == "duplicate":
        checked = replace(
            checked,
            proposal=checked.proposal.model_copy(update={"missing_inputs": (requirement,) * 2}),
        )
    elif change in {"missing_checked_field", "extra_checked_field"}:
        names = () if change == "missing_checked_field" else ("expected_size_bytes", "artifact")
        checked = replace(checked, steps=(replace(checked.steps[0], missing_parameters=names),))
    elif change in {"unknown_field", "other_step", "different_schema"}:
        field, value = {
            "unknown_field": ("parameter", "secret"),
            "other_step": ("step_key", "other"),
            "different_schema": ("input_schema_checksum", "f" * 64),
        }[change]
        checked = replace(
            checked,
            proposal=checked.proposal.model_copy(
                update={"missing_inputs": (requirement.model_copy(update={field: value}),)}
            ),
        )
        if change == "unknown_field":
            checked = replace(
                checked, steps=(replace(checked.steps[0], missing_parameters=("secret",)),)
            )
    elif change == "checked_step_changed":
        checked = replace(
            checked,
            steps=(
                replace(
                    checked.steps[0],
                    proposal=checked.steps[0].proposal.model_copy(update={"step_key": "other"}),
                ),
            ),
        )
    else:
        monkeypatch.setattr(checked.steps[0].contract.input_type, "model_json_schema", lambda: {})
    with pytest.raises(AgentDecisionError, match=r"agent\.input_requirements_mismatch"):
        task_agent_plan(ref, checked)
