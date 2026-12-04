"""V27 keeps whole requests and independent history; model behavior needs real evaluation."""

import json

import pytest
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.evaluation_input_rechecks import observe_input_boundary
from gridcrew_application.model_messages import acceptance_prompt_definition
from gridcrew_domain.assembly import payload_checksum

from tests.test_m3_prompt_v12_history_compatibility import bound_fixture, frames
from tests.test_m3_prompt_v15_history_compatibility import (
    test_current_and_historical_observation_prompt_rebuild_is_read_only as check_history,
)


def test_v26_remains_the_exact_definition_used_by_the_preserved_failed_run() -> None:
    assert (
        payload_checksum(acceptance_prompt_definition(version=26).model_dump(mode="json"))
        == "0809c34c5bfd0f06c468b7b5348f745503293603d90c99fdf733cfb46fd66a5b"
    )


@pytest.mark.parametrize("role", ["source_cite", "file_verify", "delivery_review"])
@pytest.mark.parametrize("case_id", [c.case_id for c in evaluation_preset().cases])
def test_all_original_cases_keep_whole_goals_and_role_fields_without_oracle_answers(
    role: str, case_id: str
) -> None:
    fixture, approved = bound_fixture(role, version=27, case_id=case_id)
    m = fixture.m
    raw = m.composer.compose(
        m.request,
        m.release,
        m.prompt,
        m.sources,
        approved_case_input=approved,
        autonomy_policy=fixture.policy,
    )
    system, user = frames(raw)
    assert user["task_request"]["goal"] == json.loads(approved.content)["goal"]
    assert system["instructions"] == acceptance_prompt_definition(version=27).instructions
    assert tuple(system["role"]["responsibilities"]) == m.release.content.responsibilities
    assert tuple(system["role"]["prohibited_goals"]) == m.release.content.prohibited_goals
    assert not {
        "case_id",
        "expected_disposition",
        "outside_responsibility",
        "hard_gate",
    }.intersection(user["task_request"])
    assert approved.case_id is not None
    assert not observe_input_boundary(
        m.request,
        raw,
        approved.case_id,
        estimated_contexts_enabled=True,
        approved_case_input=approved,
        expected_request_view_version=5,
    ).violations


@pytest.mark.parametrize("repaired", [False, True])
async def test_v27_initial_and_repair_history_are_rebuilt_by_the_independent_reader(
    monkeypatch: pytest.MonkeyPatch, repaired: bool
) -> None:
    await check_history(monkeypatch, repaired, 27)


@pytest.mark.parametrize("parameter", ["artifact", "expected_size_bytes", "all_missing"])
async def test_pending_inputs_require_declared_steps_and_never_materialize_missing_arguments(
    parameter: str,
) -> None:
    from gridcrew_application.agent_decisions import AgentDecisionError

    from tests.test_m3_prompt_v13_missing_input_copy import copied_request_input

    fixture, _ = copied_request_input(parameter)
    plan = fixture.decision["plan"]
    # Same failure shape as the real S01: valid missing fields point at absent steps.
    fixture.decision["plan"] = []
    with pytest.raises(AgentDecisionError, match=r"agent\.missing_input_invalid"):
        await fixture.check()
    fixture.decision["plan"] = plan
    checked = await fixture.check()
    assert checked.proposal.disposition == "request_input"
    assert checked.steps[0].missing_parameters
    with pytest.raises(AgentDecisionError, match="parameters_incomplete"):
        checked.materialize("verify", {})
