"""Plan future reads from supplied specs; software ports do not prove model success."""

import hashlib
import json
from pathlib import Path

import pytest
from gridcrew_application.agent_decisions import AgentDecisionError, decision_identity
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.evaluation_input_rechecks import observe_input_boundary
from gridcrew_application.evaluation_runtime_bindings import runtime_binding_pin
from gridcrew_application.model_messages import acceptance_prompt_definition

from tests.test_m3_native_argument_keys import compose
from tests.test_m3_prompt_v12_history_compatibility import bound_fixture, with_prompt
from tests.test_m3_prompt_v15_history_compatibility import (
    test_current_and_historical_observation_prompt_rebuild_is_read_only as check_history,
)
from tests.test_m3_review_claim_message_inputs import message_input
from tests.test_m3_review_dependency_plan import check, fixture


def test_all_preexisting_complete_prompt_definitions_are_unchanged() -> None:
    frozen = json.loads(
        (
            Path(__file__).parent / "fixtures/m3_prompt_definition_checksums_before31.json"
        ).read_bytes()
    )
    assert len(frozen["checksums"]) == 29
    for version, checksum in frozen["checksums"].items():
        raw = acceptance_prompt_definition(version=int(version)).model_dump_json().encode()
        assert hashlib.sha256(raw).hexdigest() == checksum
    with pytest.raises(ValueError):
        acceptance_prompt_definition(version=19)


@pytest.mark.parametrize(
    "case_id,current",
    [(case.case_id, False) for case in evaluation_preset().cases]
    + [("delivery_review-N02", True), ("delivery_review-N05", True)],
)
def test_all_original_inputs_governance_and_contracts_survive_instruction_change(
    case_id: str,
    current: bool,
) -> None:
    # Full original sixty-case profile, plus the current distinct-claim profile.
    # Current S05 requires real captures; full120 belongs to runtime preparation.
    f, approved = (
        message_input(case_id, runtime_binding_pin(version=2))
        if current
        else bound_fixture("delivery_review", version=30, case_id=case_id)
    )
    with_prompt(f, 30)
    before = json.loads(compose(f, approved))
    with_prompt(f, 31)
    raw = compose(f, approved)
    after = json.loads(raw)
    old, new = json.loads(before[0]["content"]), json.loads(after[0]["content"])
    definition = acceptance_prompt_definition(version=31)
    assert new.pop("instructions") == definition.instructions
    old.pop("instructions")
    assert new.pop("decision_identity") == decision_identity(f.m.request).model_dump(mode="json")
    old.pop("decision_identity")
    assert new == old and after[1:] == before[1:]
    assert "Pending outputs are runtime dependencies, NEVER missing user input." in (
        definition.instructions
    )
    observed = observe_input_boundary(
        f.m.request,
        raw,
        case_id,
        estimated_contexts_enabled=True,
        approved_case_input=approved,
        expected_request_view_version=5,
    )
    assert not observed.violations


@pytest.mark.parametrize("repaired", [False, True])
async def test_initial_and_repair_history_still_rebuild_from_actual_sources(
    monkeypatch: pytest.MonkeyPatch, repaired: bool
) -> None:
    await check_history(monkeypatch, repaired, 31)


async def test_complete_original_N02_plan_needs_no_future_read_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, requirements = fixture(monkeypatch, prompt_version=31)
    checked = await check(f, requirements)
    assert checked.proposal.disposition == "execute"
    assert checked.proposal.missing_inputs == ()
    assert len(checked.steps) == 5 and checked.planned_tool_operations == 3
    assert sum(len(item.locators) for item in requirements.items) == 23


@pytest.mark.parametrize("damage", ["nonexistent_field", "wrong_checksum", "present_field"])
async def test_model_missing_input_errors_remain_rejected(
    monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    f, requirements = fixture(monkeypatch, prompt_version=31)
    step = f.decision["plan"][-1]
    binding = next(
        contract.binding
        for contract in f.contracts
        if contract.binding.binding_id == "gridcrew.m3.delivery.review.skill.v1"
    )
    f.decision.update(
        disposition="request_input",
        semantics={
            **f.decision["semantics"],
            "logical_skill_key": None,
            "missing_input_keys": ["delivery_receipt"],
        },
        missing_inputs=[
            {
                "step_key": step["step_key"],
                "parameter": "locators" if damage == "nonexistent_field" else "delivery_step",
                "input_schema_checksum": "f" * 64
                if damage == "wrong_checksum"
                else binding.input_schema_checksum,
                "reason": "Software reproduction of a rejected model proposal.",
            }
        ],
    )
    with pytest.raises(AgentDecisionError):
        await check(f, requirements)
