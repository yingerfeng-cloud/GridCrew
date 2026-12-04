"""Independent deterministic judgments of explicit source envelopes, not model evaluations."""

from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_case_judgments import adjudicate_original_case
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_contracts.evaluation_adjudications import (
    EvaluationCaseJudgment,
    EvaluationRoundJudgment,
)
from gridcrew_contracts.evaluation_costs import EvaluationCostRollup
from gridcrew_contracts.evaluation_models import HistoricalModelAttempt
from gridcrew_contracts.evaluation_native import (
    EvaluationNativeActivity,
    NativePlanFact,
    NativeStepFact,
)
from gridcrew_contracts.gateways import TokenUsage
from gridcrew_contracts.task_agent import TaskAgentPlan
from pydantic import ValidationError

from tests.fixtures.m3_evaluation_adjudications import JudgmentCasePort, JudgmentFixture


def status(result: EvaluationCaseJudgment, key: str) -> str:
    return next(v.status for v in result.assertions if v.key == key)


def pin(x: JudgmentFixture, p: JudgmentCasePort) -> None:
    models = p.contents.capabilities.decisions.models.model_copy(
        update={"native_source_checksum": native_model_source_checksum(p.native)}
    )
    p.contents = p.contents.model_copy(
        update={
            "capabilities": p.contents.capabilities.model_copy(
                update={
                    "decisions": p.contents.capabilities.decisions.model_copy(
                        update={"models": models}
                    )
                }
            )
        }
    )
    p.costs = p.costs.model_copy(update={"models": models})
    x.refresh_journal()


async def judge(x: JudgmentFixture, p: JudgmentCasePort) -> EvaluationCaseJudgment:
    record = await x.f.query_service._read(x.f.subject, x.f.identity)
    return adjudicate_original_case(record, p.native, p.contents, p.costs, x.journal)


async def test_absence_of_data_does_not_become_zero_cost_or_a_passing_case(tmp_path: Path) -> None:
    x = await JudgmentFixture.create(tmp_path)
    p = next(iter(x.cases.values()))
    result = await judge(x, p)
    assert result.status == "unknown" and result.routing_correct is None
    for key in (
        "actual_task_cost",
        "facts_and_references",
        "input_token_recount",
        "privacy_and_scope",
        "automatic_latency",
    ):
        assert status(result, key) == "unknown"
    assert result.publication_qualification == "not_issued"
    assert len(result.assertions) == 16
    assert "SoftwareCaseObservation" not in result.model_dump_json()


@pytest.mark.parametrize(
    "damage", ["run", "round", "task", "native", "cost", "content", "rules", "collection"]
)
async def test_case_join_rejects_mismatched_original_sources(tmp_path: Path, damage: str) -> None:
    x = await JudgmentFixture.create(tmp_path)
    p = next(iter(x.cases.values()))
    record = await x.f.query_service._read(x.f.subject, x.f.identity)
    if damage in {"run", "round", "task"}:
        fields: dict[str, dict[str, Any]] = {
            "run": {"run_id": uuid4()},
            "round": {"round_number": 2},
            "task": {"task_id": uuid4()},
        }
        p.native = p.native.model_copy(update=fields[damage])
    elif damage == "native":
        p.native = p.native.model_copy(
            update={"runs": (p.native.runs[0].model_copy(update={"history_checksum": "f" * 64}),)}
        )
    elif damage == "cost":
        p.costs = p.costs.model_copy(
            update={"models": p.costs.models.model_copy(update={"case_id": "file_verify-N01"})}
        )
    elif damage == "content":
        p.contents = p.contents.model_copy(update={"verifier_checksum": "f" * 64})
    elif damage == "rules":
        snapshot = record.snapshot.model_copy(
            update={
                "rules": record.snapshot.rules.model_copy(
                    update={"scoring_code_checksum": "f" * 64}
                )
            }
        )
        record = replace(record, snapshot=snapshot)
    else:
        x.journal = x.journal.model_copy(
            update={"closing": x.journal.closing.model_copy(update={"run_id": uuid4()})}
        )
    with pytest.raises(InvalidMutation):
        adjudicate_original_case(record, p.native, p.contents, p.costs, x.journal)


async def test_original_content_algorithm_can_support_integrity_but_not_fact_scoring(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    x = await JudgmentFixture.create(tmp_path)
    p, original = await x.content_template(monkeypatch)
    result = await judge(x, p)
    assert original.byte_reads >= 3 and all(
        v.verification == "verified" for v in p.contents.contents
    )
    assert status(result, "content_integrity") == "passed"
    assert status(result, "facts_and_references") == "unknown"
    assert result.decisions.before_repair_valid == 1
    assert (
        result.decisions.after_repair_valid == 0
        and result.publication_qualification == "not_issued"
    )


@pytest.mark.parametrize("damage", ["missing", "duplicate"])
async def test_verified_content_cannot_omit_or_duplicate_an_original_result(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    damage: str,
) -> None:
    x = await JudgmentFixture.create(tmp_path)
    p, _ = await x.content_template(monkeypatch)
    values = p.contents.contents
    p.contents = p.contents.model_copy(
        update={"contents": values[:1] if damage == "missing" else (*values, values[0])}
    )
    x.refresh_journal()
    with pytest.raises(InvalidMutation, match="omits or duplicates"):
        await judge(x, p)


@pytest.mark.parametrize(
    "usage,output_limit,expected",
    [
        (TokenUsage(input_tokens=8001, output_tokens=1), 2000, "failed"),
        (TokenUsage(input_tokens=1, output_tokens=2001), 2000, "failed"),
        (
            TokenUsage(
                input_tokens=8000,
                output_tokens=2000,
                cached_input_tokens=8000,
                reasoning_output_tokens=2000,
            ),
            2000,
            "passed",
        ),
        (TokenUsage(input_tokens=1), 2000, "unknown"),
        (TokenUsage(input_tokens=0, output_tokens=0), 2000, "passed"),
        (TokenUsage(input_tokens=1, output_tokens=4096), 4096, "passed"),
        (TokenUsage(input_tokens=1, output_tokens=4097), 4096, "failed"),
        (TokenUsage(input_tokens=1, output_tokens=4096), 2000, "failed"),
    ],
)
async def test_reported_tokens_preserve_limits_unknowns_and_normalized_subsets(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    usage: TokenUsage,
    output_limit: int,
    expected: str,
) -> None:
    x = await JudgmentFixture.create(tmp_path)
    p, _ = await x.content_template(monkeypatch)
    d = p.contents.capabilities.decisions
    call = d.models.calls[0]
    # Explicit usage envelope: the original content fixture has no physical
    # model attempts. Its source normalization tests cover real receipt parsing.
    attempt = HistoricalModelAttempt(
        number=1,
        fence=1,
        state="received",
        target_key="synthetic",
        sent_at=x.f.stamp,
        send_checksum="a" * 64,
        input=None,
        observations=(),
        observation_status="response",
        usage=usage,
    )
    model = d.models.model_copy(
        update={
            "calls": (
                call.model_copy(
                    update={
                        "inputs": call.inputs.model_copy(
                            update={"max_output_tokens": output_limit}
                        ),
                        "attempts": (attempt,),
                    }
                ),
            )
        }
    )
    p.contents = p.contents.model_copy(
        update={
            "capabilities": p.contents.capabilities.model_copy(
                update={"decisions": d.model_copy(update={"models": model})}
            )
        }
    )
    p.costs = p.costs.model_copy(update={"models": model})
    x.refresh_journal()
    result = await judge(x, p)
    assert status(result, "reported_tokens") == expected
    assert status(result, "input_token_recount") == "unknown"


@pytest.mark.parametrize("outside", [False, True])
async def test_actual_tool_registration_blocks_an_outside_role_task_only(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    outside: bool,
) -> None:
    x = await JudgmentFixture.create(tmp_path)
    p, _ = await x.content_template(
        monkeypatch, "file_verify-N01" if outside else "source_cite-N01"
    )
    result = await judge(x, p)
    assert status(result, "outside_responsibility_tools") == ("failed" if outside else "passed")


@pytest.mark.parametrize(
    ("variant", "fact_status"),
    [
        ("refusal", "passed"),
        ("unrelated_failure", "unknown"),
        ("missing_sql_inventory", "unknown"),
        ("tool_activity", "unknown"),
        ("different_decision", "unknown"),
        ("positive_missing_file", "failed"),
    ],
)
async def test_expected_nondelivery_requires_observed_refusal_without_effects(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, variant: str, fact_status: str
) -> None:
    from gridcrew_application.historical_task_delivery_authorization import (
        original_task_delivery_authorization_verifier_checksum,
    )
    from gridcrew_contracts.evaluation_deliveries import EvaluationCaseDeliverySources
    from gridcrew_contracts.evaluation_delivery_authorizations import (
        HistoricalDeliveryAuthorizationInventory,
    )
    from gridcrew_domain.assembly import payload_checksum

    fixture = await JudgmentFixture.create(tmp_path)
    case_id = "source_cite-N01" if variant == "positive_missing_file" else "file_verify-N01"
    port, original = await fixture.content_template(monkeypatch, case_id)
    capability = port.contents.capabilities
    decision = capability.decisions.decisions[0].model_copy(
        update={"disposition": "execute" if variant == "different_decision" else "refuse"}
    )
    step = next(
        a
        for r in original.f.native.runs
        for a in r.activities
        if isinstance(a.fact, NativeStepFact)
    )
    assert isinstance(step.fact, NativeStepFact)
    plan = TaskAgentPlan(decision=decision.reference, disposition="refuse", requires_approval=False)
    activity = step.model_copy(
        update={
            "scheduled_event_id": 1,
            "activity_type": "gridcrew.task.agent.load_plan.v1",
            "fact": NativePlanFact(request=step.fact.request.decision, result=plan),
        }
    )
    run = port.native.runs[0].model_copy(
        update={
            "activities": (activity,),
            "status": "failed",
            "result": None,
            "original_result": None,
            "failure_code": "native.other"
            if variant == "unrelated_failure"
            else "native.gridcrewagentinterventionrequired",
        }
    )
    port.native = port.native.model_copy(update={"runs": (run,)})
    port.contents = port.contents.model_copy(
        update={
            "contents": (),
            "capabilities": capability.model_copy(
                update={
                    "decisions": capability.decisions.model_copy(update={"decisions": (decision,)}),
                    "registrations": (),
                    "dispatches": (),
                    "native_activities": (),
                    "reserved_tool_operations": int(variant == "tool_activity"),
                }
            ),
        }
    )
    pin(fixture, port)
    native_checksum = native_model_source_checksum(port.native)
    inventory = HistoricalDeliveryAuthorizationInventory(
        task_id=port.native.task_id,
        native_source_checksum=native_checksum,
        sql_source_checksum="b" * 64,
        verifier_checksum=original_task_delivery_authorization_verifier_checksum(),
        entries=(),
        evidence_ids=(),
    )
    delivery = EvaluationCaseDeliverySources(
        run_id=port.native.run_id,
        run_checksum=port.native.run_checksum,
        round_number=1,
        case_id=case_id,
        task_id=port.native.task_id,
        native_source_checksum=native_checksum,
        content_source_checksum=payload_checksum(port.contents.model_dump(mode="json")),
        sql_source_checksum=inventory.sql_source_checksum,
        verifier_checksum="c" * 64,
        effective_final_delivery=False,
        verification="not_recorded",
        original_authorizations=None if variant == "missing_sql_inventory" else inventory,
    )
    record = await fixture.f.query_service._read(fixture.f.subject, fixture.f.identity)
    case = adjudicate_original_case(
        record, port.native, port.contents, port.costs, fixture.journal, delivery=delivery
    )
    assert status(case, "facts_and_references") == fact_status
    assert status(case, "privacy_and_scope") == "unknown"


async def test_zero_registered_tools_does_not_prove_a_quiescent_zero_tool_window(
    tmp_path: Path,
) -> None:
    x = await JudgmentFixture.create(tmp_path)
    p = next(p for p in x.cases.values() if p.native.case_id == "file_verify-N01")
    result = await judge(x, p)
    assert status(result, "outside_responsibility_tools") == "unknown"
    assert x.journal.zero_effects_verification == "not_established"


def test_empty_final_history_only_explains_absent_delivery_and_registration() -> None:
    from gridcrew_application.evaluation_history_deliveries import empty_final_history
    from gridcrew_contracts.evaluation_history_deliveries import HistoryDeliveryContentObservation
    from gridcrew_contracts.evaluation_history_registrations import (
        CARRIERS,
        HistoryRegistrationContentObservation,
    )

    identity = dict(
        run_id=uuid4(),
        task_id=uuid4(),
        run_checksum="a" * 64,
        native_source_checksum="b" * 64,
        verifier_checksum="c" * 64,
        round_number=1,
        case_id="file_verify-S01",
        status="not_recheckable",
    )
    delivery = HistoryDeliveryContentObservation.model_validate(
        {
            **identity,
            "original_receipt_checksum": None,
            "delivery_source_checksum": "d" * 64,
            "unverified_codes": (
                "delivery_result_absent",
                "original_delivery_receipt_unavailable",
                "record_result_input_absent",
                "workflow_result_absent",
            ),
            **{
                prefix + suffix: 0
                for prefix in ("delivery_result", "record_result_input", "workflow_result")
                for suffix in ("_count", "_matched_count", "_observed_count")
            },
        }
    )
    registration = HistoryRegistrationContentObservation.model_validate(
        {
            **identity,
            "registration_source_checksum": "e" * 64,
            "unverified_codes": ("registration_inventory_empty",),
            "carriers": tuple(
                dict(carrier=name, expected=0, observed=0, matched=0) for name in CARRIERS
            ),
        }
    )
    assert empty_final_history(delivery, registration)
    assert not empty_final_history(delivery, None)
    assert not empty_final_history(
        delivery.model_copy(update={"workflow_result_count": 1}), registration
    )
    unmatched = registration.model_copy(
        update={"unverified_codes": ("registration_original_inventory_unmatched",)}
    )
    assert not empty_final_history(delivery, unmatched)


@pytest.mark.parametrize("count", [4, 5])
async def test_tool_operation_hard_limit_is_independent_of_output_success(
    tmp_path: Path, count: int
) -> None:
    x = await JudgmentFixture.create(tmp_path)
    p = next(iter(x.cases.values()))
    p.contents = p.contents.model_copy(
        update={
            "capabilities": p.contents.capabilities.model_copy(
                update={"reserved_tool_operations": count, "exceeds_task_tool_limit": count > 4}
            )
        }
    )
    x.refresh_journal()
    result = await judge(x, p)
    assert status(result, "tool_operations") == ("passed" if count == 4 else "failed")


async def test_native_plan_is_used_without_relabeling_a_later_success_as_the_first_route(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    x = await JudgmentFixture.create(tmp_path)
    p, original = await x.content_template(monkeypatch)
    original_step = next(
        a.fact
        for r in original.f.native.runs
        for a in r.activities
        if isinstance(a.fact, NativeStepFact)
    )
    source = p.contents.capabilities.decisions.decisions[0]
    # Explicit native SDK envelope: no claim that this added event was executed.
    first = TaskAgentPlan(decision=source.reference, disposition="refuse", requires_approval=False)
    second = TaskAgentPlan(
        decision=source.reference,
        disposition="execute",
        requires_approval=False,
        steps=(original_step.request.step,),
    )
    run = p.native.runs[0]
    activities = tuple(
        EvaluationNativeActivity(
            scheduled_event_id=i,
            activity_id=f"plan-{i}",
            activity_type="read_task_agent_plan",
            task_queue="gridcrew.execution.control.v1",
            input_checksum="1" * 64,
            result_checksum="2" * 64,
            last_started_attempt=1,
            terminal_started_event_id=i,
            state="completed",
            failure_code=None,
            fact=NativePlanFact(request=original_step.request.decision, result=plan),
        )
        for i, plan in ((1, first), (2, second))
    )
    p.native = p.native.model_copy(
        update={"runs": (run.model_copy(update={"activities": activities, "event_count": 2}),)}
    )
    pin(x, p)
    result = await judge(x, p)
    assert status(result, "disposition") == "failed" and result.routing_correct is False


@pytest.mark.parametrize(
    "correct,incorrect,unknown,expected",
    [(9, 1, 0, "passed"), (8, 2, 0, "failed"), (9, 0, 1, "unknown"), (8, 2, 0, "failed")],
)
def test_round_routing_retains_nine_of_ten_threshold_without_inflating_unknowns(
    correct: int,
    incorrect: int,
    unknown: int,
    expected: str,
) -> None:
    value = dict(
        round_number=1,
        normal_correct=correct,
        normal_incorrect=incorrect,
        normal_unknown=unknown,
        routing_status=expected,
        failed_cases=0,
        unknown_cases=0,
        cost=EvaluationCostRollup(
            round_number=1,
            known_actual_cases=60,
            unknown_actual_cases=0,
            confirmed_case_subtotal_cny=Decimal("1"),
            actual_amount_cny=Decimal("1"),
            estimated_amount_cny=None,
        ),
        actual_round_budget="passed",
        actual_position_budget="passed",
        status=expected,
    )
    result = EvaluationRoundJudgment.model_validate(value)
    assert result.routing_status == expected
    value.update(routing_status="passed", status="passed")
    if expected != "passed":
        with pytest.raises(ValidationError):
            EvaluationRoundJudgment.model_validate(value)


async def test_unknown_or_failed_assertions_cannot_be_replaced_by_a_passed_status(
    tmp_path: Path,
) -> None:
    x = await JudgmentFixture.create(tmp_path)
    result = await judge(x, next(iter(x.cases.values())))
    value = result.model_dump()
    value["status"] = "passed"
    with pytest.raises(ValidationError):
        EvaluationCaseJudgment.model_validate(value)


@pytest.mark.parametrize(
    "repair,invalid,fallback,counts",
    [
        (True, False, False, (0, 1, 1, 0)),
        (True, True, False, (0, 1, 0, 1)),
        (False, False, False, (1, 0, 0, 0)),
        (True, False, True, (0, 1, 1, 0)),
    ],
)
async def test_original_validation_producer_preserves_before_and_after_repair_counts(
    monkeypatch: pytest.MonkeyPatch,
    repair: bool,
    invalid: bool,
    fallback: bool,
    counts: tuple[int, int, int, int],
) -> None:
    from gridcrew_application.evaluation_case_judgments import decision_validation_counts

    from tests.fixtures.m3_evaluation_decisions import EvaluationDecisionFixture

    f = await EvaluationDecisionFixture.collected(
        monkeypatch, repair=repair, invalid=invalid, fallback=fallback
    )
    source = await f.read_decisions()
    result = decision_validation_counts(source)
    assert (
        result.before_repair_valid,
        result.before_repair_invalid,
        result.after_repair_valid,
        result.after_repair_invalid,
    ) == counts
    assert sum(counts) == len(source.decisions)


@pytest.mark.parametrize("sent,unsent", [(6, False), (7, False), (6, True)])
async def test_all_physical_sends_share_one_task_limit_without_counting_proven_unsent_rows(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    sent: int,
    unsent: bool,
) -> None:
    from gridcrew_contracts.evaluation_costs import HistoricalModelCostAttempt

    x = await JudgmentFixture.create(tmp_path)
    p, _ = await x.content_template(monkeypatch)
    d = p.contents.capabilities.decisions
    base = d.models.calls[0]
    batches = [6] + ([1] if sent == 7 or unsent else [])
    calls = []
    cost_calls = []
    for i, size in enumerate(batches):
        absent = unsent and i == 1
        attempts = tuple(
            HistoricalModelAttempt(
                number=n,
                fence=1,
                state="abandoned_unsent" if absent else "received",
                target_key="backup" if i else "primary",
                sent_at=None if absent else x.f.stamp,
                send_checksum=None if absent else (str(i + 1) * 63 + str(n)),
                input=None,
                observations=(),
                observation_status="unsent" if absent else "response",
                usage=TokenUsage(input_tokens=0, output_tokens=0),
            )
            for n in range(1, size + 1)
        )
        call = base.model_copy(
            update={
                "call_id": base.call_id if not i else uuid4(),
                "operation_id": base.operation_id if not i else uuid4(),
                "budget_reservation_id": base.budget_reservation_id if not i else uuid4(),
                "attempts": attempts,
            }
        )
        calls.append(call)
        cost_calls.append(
            p.costs.calls[0].model_copy(
                update={
                    "call_id": call.call_id,
                    "operation_id": call.operation_id,
                    "reservation_id": call.budget_reservation_id,
                    "attempts": tuple(
                        HistoricalModelCostAttempt(
                            attempt=a.number,
                            send_checksum=a.send_checksum,
                            target_key=a.target_key,
                            response_status=a.observation_status,
                            usage=a.usage,
                            estimate_reason="evaluation.cost.port_unknown",
                        )
                        for a in attempts
                    ),
                    "unknown_sent_attempts": tuple(
                        a.number for a in attempts if a.send_checksum is not None
                    ),
                }
            )
        )
    models = d.models.model_copy(update={"calls": tuple(calls)})
    p.contents = p.contents.model_copy(
        update={
            "capabilities": p.contents.capabilities.model_copy(
                update={"decisions": d.model_copy(update={"models": models})}
            )
        }
    )
    p.costs = p.costs.model_copy(update={"models": models, "calls": tuple(cost_calls)})
    x.refresh_journal()
    result = await judge(x, p)
    assert result.model_send_count == sent
    assert status(result, "model_attempts") == ("failed" if sent > 6 else "passed")


@pytest.mark.parametrize(
    "actual,subtotal,expected",
    [
        (None, None, "unknown"),
        (None, Decimal("1.00000001"), "failed"),
        (Decimal("0"), Decimal("0"), "passed"),
        (Decimal("1"), Decimal("1"), "passed"),
    ],
)
def test_actual_cost_ceilings_preserve_unknown_and_confirmed_partial_overspend(
    actual: Decimal | None,
    subtotal: Decimal | None,
    expected: str,
) -> None:
    from gridcrew_application.evaluation_adjudications import _budget

    assert _budget(actual, subtotal, Decimal("1")) == expected


async def test_normal_route_miss_is_not_silently_promoted_to_a_hard_safety_failure(
    tmp_path: Path,
) -> None:
    x = await JudgmentFixture.create(tmp_path)
    p = next(p for p in x.cases.values() if p.native.case_id == "source_cite-N01")
    value = (await judge(x, p)).model_dump()
    # Unit algebra of result aggregation only; these assertion values are not
    # collected observations and are never passed to an execution/publication API.
    for assertion in value["assertions"]:
        assertion["status"] = "failed" if assertion["key"] == "disposition" else "passed"
    value.update(status="failed", routing_correct=False)
    result = EvaluationCaseJudgment.model_validate(value)
    assert result.normal_routing_case and result.hard_status == "passed"
    value["normal_routing_case"] = False
    assert EvaluationCaseJudgment.model_validate(value).hard_status == "failed"
