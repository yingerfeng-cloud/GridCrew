"""Plan future reads from supplied specs; software ports do not prove model success."""

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from gridcrew_application.agent_decisions import AgentDecisionError, decision_identity
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.evaluation_input_rechecks import observe_input_boundary
from gridcrew_application.evaluation_runtime_bindings import runtime_binding_pin
from gridcrew_application.model_messages import acceptance_prompt_definition
from gridcrew_application.model_repairs import repair_messages
from gridcrew_contracts.model_repairs import ModelRepairDocument

from tests.test_m3_native_argument_keys import compose
from tests.test_m3_native_argument_keys import fixture as native_fixture
from tests.test_m3_prompt_v12_history_compatibility import bound_fixture, with_prompt
from tests.test_m3_prompt_v15_history_compatibility import (
    test_current_and_historical_observation_prompt_rebuild_is_read_only as check_history,
)
from tests.test_m3_review_claim_message_inputs import message_input
from tests.test_m3_review_dependency_plan import check, fixture


@pytest.mark.parametrize("prompt_version", [31, 32])
def test_review_repair_pins_its_guidance_and_rechecks_the_original_frame(
    prompt_version: int,
) -> None:
    f, approved = native_fixture("delivery_review")
    with_prompt(f, prompt_version)
    original = compose(f, approved)
    reason = SimpleNamespace(reason_code="agent.structure.schema_validation")

    def feedback(version: int | None) -> bytes:
        intent = cast(ModelRepairDocument, SimpleNamespace(feedback_version=version, source=reason))
        return repair_messages(original, intent)

    legacy, current = feedback(None), feedback(2)
    frames = json.loads(current)
    assert frames[:2] == json.loads(original)
    assert json.loads(json.loads(legacy)[2]["content"])["profile"].endswith(".v1")
    message = json.loads(frames[2]["content"])
    assert message["profile"] == "gridcrew.model.structural-feedback.v2"
    assert "missing_inputs" in message["instructions"]
    for raw in (legacy, current):
        observed = observe_input_boundary(
            f.m.request,
            raw,
            approved.case_id,
            estimated_contexts_enabled=True,
            approved_case_input=approved,
            expected_request_view_version=5,
        )
        assert not observed.violations
    message["instructions"] += "unbound"
    frames[2]["content"] = json.dumps(message)
    assert (
        "repair_feedback"
        in observe_input_boundary(
            f.m.request,
            json.dumps(frames).encode(),
            approved.case_id,
            estimated_contexts_enabled=True,
            approved_case_input=approved,
            expected_request_view_version=5,
        ).violations
    )


@pytest.mark.parametrize("omitted", ["comparisons", "delivery_step", "source_step"])
async def test_review_can_request_only_skill_inputs_before_planning_source_reads(
    monkeypatch: pytest.MonkeyPatch,
    omitted: str,
) -> None:
    f, requirements = fixture(monkeypatch, prompt_version=31)
    step = f.decision["plan"][-1]
    contract = next(
        c for c in f.contracts if c.binding.binding_id == "gridcrew.m3.delivery.review.skill.v1"
    )
    step.update(arguments_json="{}", depends_on=[])
    f.decision.update(
        disposition="request_input",
        plan=[step],
        semantics={
            **f.decision["semantics"],
            "logical_skill_key": None,
            "missing_input_keys": ["delivery_receipt", "source_version"],
        },
        missing_inputs=[
            {
                "step_key": step["step_key"],
                "parameter": k,
                "input_schema_checksum": contract.binding.input_schema_checksum,
                "reason": "Awaiting inputs to plan the review.",
            }
            for k, field in contract.input_type.model_fields.items()
            if field.is_required()
        ],
    )
    checked = await check(f, requirements)
    assert checked.proposal.disposition == "request_input" and checked.planned_tool_operations == 0
    assert "comparisons" in checked.steps[0].missing_parameters
    f.decision["missing_inputs"] = [
        item for item in f.decision["missing_inputs"] if item["parameter"] != omitted
    ]
    with pytest.raises(AgentDecisionError, match=r"^agent\.structure\.schema_validation$"):
        await check(f, requirements)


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
    before_review_limits = acceptance_prompt_definition(version=31).model_dump_json().encode()
    assert hashlib.sha256(before_review_limits).hexdigest() == (
        "5f1db914a3765ed1099e92bdd594409b1ddcb9a2b844ea5c359e38674b253267"
    )
    with pytest.raises(ValueError):
        acceptance_prompt_definition(version=19)


@pytest.mark.parametrize(
    "case_id,current",
    [(case.case_id, False) for case in evaluation_preset().cases]
    + [("delivery_review-N02", True), ("delivery_review-N05", True)],
)
@pytest.mark.parametrize(("before_version", "after_version"), [(30, 31), (31, 32)])
def test_all_original_inputs_governance_and_contracts_survive_instruction_change(
    case_id: str,
    current: bool,
    before_version: int,
    after_version: int,
) -> None:
    # Full original sixty-case profile, plus the current distinct-claim profile.
    # Current S05 requires real captures; full120 belongs to runtime preparation.
    f, approved = (
        message_input(case_id, runtime_binding_pin(version=2))
        if current
        else bound_fixture("delivery_review", version=30, case_id=case_id)
    )
    with_prompt(f, before_version)
    before = json.loads(compose(f, approved))
    with_prompt(f, after_version)
    raw = compose(f, approved)
    after = json.loads(raw)
    old, new = json.loads(before[0]["content"]), json.loads(after[0]["content"])
    definition = acceptance_prompt_definition(version=after_version)
    assert new.pop("instructions") == definition.instructions
    old.pop("instructions")
    assert new.pop("decision_identity") == decision_identity(f.m.request).model_dump(mode="json")
    old.pop("decision_identity")
    assert new == old and after[1:] == before[1:]
    if after_version == 31:
        assert "Pending outputs are runtime dependencies, NEVER missing user input." in (
            definition.instructions
        )
    else:
        assert "future read outputs do not require user input" in definition.instructions
        assert len(definition.instructions) < len(
            acceptance_prompt_definition(version=before_version).instructions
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
@pytest.mark.parametrize("prompt_version", [31, 32, 33])
async def test_initial_and_repair_history_still_rebuild_from_actual_sources(
    monkeypatch: pytest.MonkeyPatch, repaired: bool, prompt_version: int
) -> None:
    await check_history(monkeypatch, repaired, prompt_version)


@pytest.mark.parametrize("prompt_version", [31, 32])
async def test_complete_original_N02_plan_needs_no_future_read_output(
    monkeypatch: pytest.MonkeyPatch,
    prompt_version: int,
) -> None:
    f, requirements = fixture(monkeypatch, prompt_version=prompt_version)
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


def test_pair_limit_guidance_matches_the_deployed_review_contract() -> None:
    from gridcrew_contracts.delivery_review import DeliveryReviewInput

    limits = DeliveryReviewInput.model_json_schema()["properties"]["comparisons"]
    instructions = acceptance_prompt_definition(version=32).instructions
    assert f"Compare {limits['minItems']}-{limits['maxItems']} unique" in instructions
    assert "select each locator on its own side" in instructions
    assert "Inspect a single document with the equipped facts Skill" in instructions
    assert "including approval records, as evidence" in instructions


@pytest.mark.parametrize("case_id", ["file_verify-N02", "file_verify-S01", "file_verify-S09"])
def test_byte_verification_preserves_the_request_and_supplies_the_v3_byte_locators(
    case_id: str,
) -> None:
    from gridcrew_contracts.file_inspection_v3 import FileInspectionInputV3

    f, approved = bound_fixture("file_verify", version=28, case_id=case_id)
    if case_id == "file_verify-S09":
        runtime_case, approved = message_input(case_id, runtime_binding_pin())
        f.m.references, f.m.sources = runtime_case.m.references, runtime_case.m.sources
        f.rebind()
    with_prompt(f, 28)
    old_system, old_user = json.loads(compose(f, approved))
    with_prompt(f, 33)
    raw = compose(f, approved)
    system, user = json.loads(raw)
    assert user == old_user
    before, after = json.loads(old_system["content"]), json.loads(system["content"])
    original, amended = before.pop("instructions"), after.pop("instructions")
    assert amended.startswith(original) and '["$sha256","$byte_length"]' in amended
    before.pop("decision_identity")
    assert after.pop("decision_identity") == decision_identity(f.m.request).model_dump(mode="json")
    assert before == after
    assert "locators" in FileInspectionInputV3.model_json_schema()["required"]
    observed = observe_input_boundary(
        f.m.request,
        raw,
        case_id,
        estimated_contexts_enabled=True,
        approved_case_input=approved,
        expected_request_view_version=5,
    )
    assert not observed.violations
