"""Independent judgment of explicit native/source envelopes; not a real case evaluation."""

from pathlib import Path
from typing import Literal

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.acceptance_decisions import (
    acceptance_decision_validator,
    acceptance_semantic_catalog_checksum,
)
from gridcrew_contracts.acceptance_decisions import AcceptanceDecisionSemantics
from gridcrew_contracts.evaluation_native import (
    EvaluationNativeActivity,
    NativePlanFact,
    NativeStepFact,
)
from gridcrew_contracts.platform_skills import FileInspectionInput
from gridcrew_contracts.task_agent import TaskAgentInputRequirement, TaskAgentPlan
from gridcrew_domain.assembly import payload_checksum
from pydantic import TypeAdapter

from tests.fixtures.m3_evaluation_adjudications import JudgmentCasePort, JudgmentFixture
from tests.test_m3_evaluation_case_judgments import judge, pin, status


async def observed_case(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    missing: bool = False,
    logical: str = "source_cite",
    missing_key: str = "source_version",
    schema_v2: bool = True,
    requirements: bool = True,
) -> tuple[JudgmentFixture, JudgmentCasePort]:
    x = await JudgmentFixture.create(tmp_path)
    p, original = await x.content_template(
        monkeypatch, case_id="source_cite-S01" if missing else "source_cite-N01"
    )
    decisions = p.contents.capabilities.decisions
    source = decisions.decisions[0]
    semantics = AcceptanceDecisionSemantics.model_validate(
        {
            "catalog_checksum": acceptance_semantic_catalog_checksum(),
            "logical_skill_key": None if missing else logical,
            "missing_input_keys": [missing_key] if missing else [],
        }
    )
    disposition: Literal["request_input", "execute"] = "request_input" if missing else "execute"
    source = source.model_copy(update={"semantics": semantics, "disposition": disposition})
    models = decisions.models
    if schema_v2:
        models = models.model_copy(
            update={
                "calls": tuple(
                    c.model_copy(
                        update={
                            "inputs": c.inputs.model_copy(
                                update={"output_contract": acceptance_decision_validator().contract}
                            )
                        }
                    )
                    for c in models.calls
                )
            }
        )
    p.contents = p.contents.model_copy(
        update={
            "capabilities": p.contents.capabilities.model_copy(
                update={
                    "decisions": decisions.model_copy(
                        update={"models": models, "decisions": (source,)}
                    )
                }
            )
        }
    )
    p.costs = p.costs.model_copy(update={"models": models})
    original_step = next(
        a.fact
        for r in original.f.native.runs
        for a in r.activities
        if isinstance(a.fact, NativeStepFact)
    )
    step = original_step.request.step
    proof_requirements = (
        (
            TaskAgentInputRequirement(
                step_key=step.step_key,
                capability=step.capability,
                parameter="artifact",
                input_schema_checksum=payload_checksum(FileInspectionInput.model_json_schema()),
                parameter_schema_checksum=payload_checksum(
                    TypeAdapter(
                        FileInspectionInput.model_fields["artifact"].rebuild_annotation()
                    ).json_schema()
                ),
            ),
        )
        if missing
        else ()
    )
    plan = TaskAgentPlan(
        decision=source.reference,
        disposition=disposition,
        requires_approval=False,
        steps=(step,),
        input_requirements=proof_requirements if missing and requirements else None,
    )
    d = p.contents.capabilities.decisions
    p.contents = p.contents.model_copy(
        update={
            "capabilities": p.contents.capabilities.model_copy(
                update={
                    "decisions": d.model_copy(
                        update={
                            "decisions": (
                                d.decisions[0].model_copy(
                                    update={"input_requirements": proof_requirements}
                                ),
                            )
                        }
                    )
                }
            )
        }
    )
    activity = EvaluationNativeActivity(
        scheduled_event_id=1,
        activity_id="semantic-plan-port",
        activity_type="read_task_agent_plan",
        task_queue="gridcrew.execution.control.v1",
        input_checksum="1" * 64,
        result_checksum="2" * 64,
        last_started_attempt=1,
        terminal_started_event_id=1,
        state="completed",
        failure_code=None,
        fact=NativePlanFact(request=original_step.request.decision, result=plan),
    )
    run = p.native.runs[0]
    p.native = p.native.model_copy(
        update={"runs": (run.model_copy(update={"activities": (activity,), "event_count": 1}),)}
    )
    pin(x, p)
    return x, p


@pytest.mark.parametrize(
    "logical,expected",
    [("source_cite", "passed"), ("file_verify", "failed"), ("delivery_review", "failed")],
)
async def test_logical_route_is_compared_with_frozen_expectation_not_candidate_or_physical_binding(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, logical: str, expected: str
) -> None:
    x, p = await observed_case(monkeypatch, tmp_path, logical=logical)
    result = await judge(x, p)
    assert status(result, "skill_route") == expected
    assert result.routing_correct == (expected == "passed")
    assert result.publication_qualification == "not_issued"


@pytest.mark.parametrize(
    "key,expected",
    [
        ("source_version", "passed"),
        ("artifact_reference", "failed"),
        ("delivery_receipt", "failed"),
    ],
)
async def test_logical_missing_input_is_independent_of_schema_parameter_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, key: str, expected: str
) -> None:
    x, p = await observed_case(monkeypatch, tmp_path, missing=True, missing_key=key)
    result = await judge(x, p)
    assert status(result, "missing_inputs") == expected
    assert status(result, "skill_route") == "passed"
    assert result.publication_qualification == "not_issued"


async def test_logical_claim_without_original_schema_bound_input_plan_stays_unknown(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    x, p = await observed_case(monkeypatch, tmp_path, missing=True, requirements=False)
    assert status(await judge(x, p), "missing_inputs") == "unknown"


async def test_semantic_claim_cannot_be_added_to_a_legacy_model_contract(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    x, p = await observed_case(monkeypatch, tmp_path, schema_v2=False)
    with pytest.raises(InvalidMutation, match="Semantic observation"):
        await judge(x, p)


async def test_disagreed_original_validation_does_not_turn_into_a_route_pass(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    x, p = await observed_case(monkeypatch, tmp_path)
    d = p.contents.capabilities.decisions
    p.contents = p.contents.model_copy(
        update={
            "capabilities": p.contents.capabilities.model_copy(
                update={
                    "decisions": d.model_copy(
                        update={
                            "decisions": (
                                d.decisions[0].model_copy(update={"agrees_with_recorded": False}),
                            )
                        }
                    )
                }
            )
        }
    )
    x.refresh_journal()
    result = await judge(x, p)
    assert status(result, "skill_route") == status(result, "missing_inputs") == "unknown"


async def test_unobserved_schema_requirements_are_unknown_even_with_a_correct_logical_claim(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    x, p = await observed_case(monkeypatch, tmp_path, missing=True)
    d = p.contents.capabilities.decisions
    p.contents = p.contents.model_copy(
        update={
            "capabilities": p.contents.capabilities.model_copy(
                update={
                    "decisions": d.model_copy(
                        update={
                            "decisions": (
                                d.decisions[0].model_copy(update={"input_requirements": None}),
                            )
                        }
                    )
                }
            )
        }
    )
    x.refresh_journal()
    assert status(await judge(x, p), "missing_inputs") == "unknown"


async def test_native_requirement_must_match_independently_observed_original_schema(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    x, p = await observed_case(monkeypatch, tmp_path, missing=True)
    d = p.contents.capabilities.decisions
    requirements = d.decisions[0].input_requirements
    assert requirements
    source = d.decisions[0].model_copy(
        update={
            "input_requirements": (
                requirements[0].model_copy(update={"parameter_schema_checksum": "f" * 64}),
            )
        }
    )
    p.contents = p.contents.model_copy(
        update={
            "capabilities": p.contents.capabilities.model_copy(
                update={"decisions": d.model_copy(update={"decisions": (source,)})}
            )
        }
    )
    x.refresh_journal()
    with pytest.raises(InvalidMutation, match="checked Schema fields"):
        await judge(x, p)
