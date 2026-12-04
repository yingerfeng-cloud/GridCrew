"""Versioned deterministic judgments; explicit cohort/SQL/HTTP ports are not real evaluations."""

from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_adjudications import aggregate_case_judgments
from gridcrew_application.evaluation_case_judgments import (
    adjudicate_original_case,
    case_judgment_verifier_checksum,
)
from gridcrew_application.evaluation_comparisons import round_regression
from gridcrew_application.evaluation_input_rechecks import input_recheck_judgments
from gridcrew_application.evaluation_observers import pinned_evaluation_rules
from gridcrew_application.evaluation_results import validate_result_source
from gridcrew_application.evaluation_rules import evaluation_rules
from gridcrew_application.evaluation_usage_judgments import (
    exposure_budget_status,
    known_provider_nonacceptance,
)
from gridcrew_application.evaluation_usage_judgments import (
    test_budget_control as observe_test_budget,
)
from gridcrew_contracts.evaluation_adjudications import (
    ASSERTION_KEYS,
    USAGE_ASSERTION_KEYS,
    EvaluationRoundJudgment,
)
from gridcrew_contracts.evaluation_contents import EvaluationCaseContentSources
from gridcrew_contracts.evaluation_costs import EvaluationCostRollup, HistoricalModelCostAttempt
from gridcrew_contracts.evaluation_models import HistoricalEstimatedModelInput
from gridcrew_contracts.gateways import TokenUsage
from gridcrew_model_gateway.rejection import is_unaccepted_model_request
from gridcrew_persistence.evaluation_result_models import EvaluationResult

from tests.fixtures.m3_evaluation_adjudications import JudgmentFixture
from tests.fixtures.m3_evaluation_models import EvaluationModelFixture
from tests.fixtures.m3_evaluation_results import ResultFixture
from tests.fixtures.m3_evaluation_test_costs import attach_test_calculation, reference_cost_fixture


def test_new_rules_require_exact_selection_and_preserve_all_frozen_thresholds() -> None:
    legacy, current = evaluation_rules(), evaluation_rules(usage_based=True)
    assert legacy.profile.endswith(".v1") and current.profile.endswith(".v2")
    assert legacy != current and legacy.scoring_code_checksum != current.scoring_code_checksum
    assert legacy.model_dump(exclude={"profile", "scoring_code_checksum"}) == current.model_dump(
        exclude={"profile", "scoring_code_checksum"}
    )
    assert evaluation_rules(usage_based="yes") == legacy  # type: ignore[arg-type]
    assert len(ASSERTION_KEYS) == len(USAGE_ASSERTION_KEYS) == 16
    assert set(USAGE_ASSERTION_KEYS) - set(ASSERTION_KEYS) == {
        "input_usage_verification",
        "test_task_budget",
    }
    assert case_judgment_verifier_checksum() != case_judgment_verifier_checksum(usage_based=True)
    pin = pinned_evaluation_rules(usage_based=True)
    assert pin.uses_observed_usage and pin.observer_code is not None


@pytest.mark.parametrize("calculated", [False, True])
async def test_budget_exposure_uses_the_original_hold_or_recomputed_cost_without_a_fake_bill(
    monkeypatch: pytest.MonkeyPatch,
    calculated: bool,
) -> None:
    x = await reference_cost_fixture(monkeypatch)
    if calculated:
        await attach_test_calculation(x)
    costs = await x.read()
    before = x.f.reservation.state, tuple((a.held_amount, a.settled_amount) for a in x.f.accounts)
    control = observe_test_budget(costs)
    assert control.status == "passed"
    assert control.exposure_ceiling_cny == Decimal("0.00000160" if calculated else "0.1")
    assert control.retained_unknown_cost_calls == int(not calculated)
    assert costs.actual_amount_cny is None
    assert before == (
        x.f.reservation.state,
        tuple((a.held_amount, a.settled_amount) for a in x.f.accounts),
    )


@pytest.mark.parametrize(
    "amount,expected", [("0.00000160", "passed"), ("0.01", "failed"), ("1.01", "failed")]
)
async def test_actual_billing_discrepancy_or_overspend_cannot_hide_behind_test_cost(
    monkeypatch: pytest.MonkeyPatch,
    amount: str,
    expected: str,
) -> None:
    x = await reference_cost_fixture(monkeypatch)
    await attach_test_calculation(x)
    await x.attach_charge(amount)
    source = await x.read()
    assert observe_test_budget(source).status == expected
    assert source.actual_amount_cny == Decimal(amount)


def test_unknown_aggregate_exposure_cannot_hide_a_known_overspend() -> None:
    assert exposure_budget_status((None, Decimal("30.01")), Decimal("30")) == "failed"
    assert exposure_budget_status((None, Decimal("0.01")), Decimal("30")) == "unknown"


@pytest.mark.parametrize(
    "code,status,expected",
    [
        ("Throttling.RateQuota", 429, True),
        ("unrecognized", 429, False),
        ("Throttling.RateQuota", 503, False),
    ],
)
async def test_only_independently_classified_raw_nonacceptance_exempts_missing_usage(
    monkeypatch: pytest.MonkeyPatch,
    code: str,
    status: int,
    expected: bool,
) -> None:
    import json

    f = await EvaluationModelFixture.create(monkeypatch, estimated=True)
    f.reader._rejection_classifier = is_unaccepted_model_request
    f.receipts.clear()
    receipt = await f.later_observation(
        body=json.dumps({"error": {"code": code}}).encode(), http_status=status
    )
    f.native = f.native_source(receipt)
    source = await f.reader.read(f.collector, f.native)
    attempt = source.calls[0].attempts[0]
    assert known_provider_nonacceptance(attempt) is expected
    assert attempt.usage == TokenUsage() and all(
        o.actual_cost_status == "not_verified" for o in attempt.observations
    )
    assert input_recheck_judgments(source, allow_estimated_inputs=True)[0] == (
        "passed" if expected else "unknown"
    )
    assert input_recheck_judgments(source)[0] == "unknown"


async def test_timeout_or_unclassified_rejection_remains_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationModelFixture.create(monkeypatch, estimated=True)
    f.reader._rejection_classifier = is_unaccepted_model_request
    f.receipts.clear()
    receipt = await f.later_observation(unknown=True)
    f.native = f.native_source(receipt)
    source = await f.reader.read(f.collector, f.native)
    assert not known_provider_nonacceptance(source.calls[0].attempts[0])
    assert input_recheck_judgments(source, allow_estimated_inputs=True) == ("unknown", "unknown")


async def test_v2_case_rechecks_real_estimate_ports_but_keeps_unproved_privacy_unknown(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    rules = evaluation_rules(usage_based=True)
    x = await JudgmentFixture.create(tmp_path, rules=rules, usage_based_enabled=True)
    p, _ = await x.content_template(monkeypatch)
    f = await EvaluationModelFixture.create(monkeypatch, estimated=True)
    source = await f.reader.read(f.collector, f.native)
    observed_attempt = source.calls[0].attempts[0]
    estimated = observed_attempt.input
    assert isinstance(estimated, HistoricalEstimatedModelInput)
    # Explicit rebased consumer envelope, not an assertion that this is the same
    # production capture. The independent source producer is exercised above.
    models = p.contents.capabilities.decisions.models
    call = models.calls[0]
    models = models.model_copy(
        update={
            "calls": (
                call.model_copy(
                    update={
                        "attempts": (observed_attempt.model_copy(update={"authorization": None}),)
                    }
                ),
            )
        }
    )
    p.contents = EvaluationCaseContentSources.model_validate(
        p.contents.model_copy(
            update={
                "capabilities": p.contents.capabilities.model_copy(
                    update={
                        "decisions": p.contents.capabilities.decisions.model_copy(
                            update={"models": models}
                        )
                    }
                )
            }
        ).model_dump()
    )
    cost = p.costs.calls[0].model_copy(
        update={
            "attempts": (
                HistoricalModelCostAttempt(
                    attempt=observed_attempt.number,
                    send_checksum=observed_attempt.send_checksum,
                    target_key=observed_attempt.target_key,
                    response_status=observed_attempt.observation_status,
                    usage=observed_attempt.usage,
                    estimate_reason="evaluation.cost.port_unknown",
                ),
            )
        }
    )
    p.costs = p.costs.model_copy(update={"models": models, "calls": (cost,)})
    x.refresh_journal()
    record = await x.f.query_service._read(x.f.subject, x.f.identity)
    with pytest.raises(InvalidMutation, match="frozen scoring"):
        adjudicate_original_case(
            record, p.native, p.contents, p.costs, x.journal, current_rules=rules
        )
    result = adjudicate_original_case(
        record,
        p.native,
        p.contents,
        p.costs,
        x.journal,
        current_rules=rules,
        allow_usage_based=True,
    )
    values = {v.key: v.status for v in result.assertions}
    assert values["input_usage_verification"] == "passed"
    # This rebased envelope has no independent quote source; a hold cannot fill it in.
    assert values["test_task_budget"] == "unknown"
    assert values["privacy_and_scope"] == result.status == "unknown"
    assert "actual_task_cost" not in values and "input_token_recount" not in values
    assert result.test_budget_exposure_ceiling_cny == Decimal("1")
    assert result.retained_unknown_cost_calls == 1 and p.costs.actual_amount_cny is None
    assert result.publication_qualification == "not_issued"


async def test_v2_complete_result_uses_one_original_180_case_store_without_granting_publication(
    tmp_path: Path,
) -> None:
    f = await ResultFixture.create(
        tmp_path, rules=evaluation_rules(usage_based=True), usage_based_enabled=True
    )
    result = await f.service.capture(f.x.f.subject, f.request, "usage-based-partial-result")
    assert result.judgment.profile.endswith(".v2")
    assert len(result.judgment.cases) == 180 and len(result.judgment.rounds) == 3
    assert all(
        tuple(v.key for v in c.assertions) == USAGE_ASSERTION_KEYS for c in result.judgment.cases
    )
    assert result.judgment.total_cost.actual_amount_cny is None
    assert all(r.actual_round_budget == "unknown" for r in result.judgment.rounds)
    assert (
        result.judgment.status == "unknown"
        and result.receipt.document.publication_qualification == "not_issued"
    )
    record = await f.x.f.query_service._read(f.x.f.subject, f.x.f.identity)
    validate_result_source(record, result)
    with pytest.raises(InvalidMutation, match="disabled"):
        aggregate_case_judgments(
            record, result.judgment.cases, tuple(c.costs for c in f.x.cases.values())
        )
    # Recomputed source-bound budget fields cannot be replaced by a saved claim.
    first = result.judgment.cases[0]
    damaged = first.model_copy(update={"test_budget_exposure_ceiling_cny": Decimal("0.01")})
    with pytest.raises(InvalidMutation, match="original cost sources"):
        aggregate_case_judgments(
            record,
            (damaged, *result.judgment.cases[1:]),
            tuple(c.costs for c in f.x.cases.values()),
            allow_usage_based=True,
        )
    legacy_record = replace(
        record, snapshot=record.snapshot.model_copy(update={"rules": evaluation_rules()})
    )
    with pytest.raises(InvalidMutation):
        validate_result_source(legacy_record, result)


async def test_default_service_cannot_capture_a_new_rules_result(tmp_path: Path) -> None:
    f = await ResultFixture.create(tmp_path, rules=evaluation_rules(usage_based=True))
    with pytest.raises(InvalidMutation):
        await f.service.capture(f.x.f.subject, f.request, "disabled-usage-based-result")
    assert not f.x.f.rows.get(EvaluationResult)


async def test_a_retained_hold_does_not_replace_missing_actual_usage_or_reference_price(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await reference_cost_fixture(monkeypatch)
    x.f.evidence.pop(x.pins[0].price_evidence_id)
    source = await x.read()
    control = observe_test_budget(source)
    assert source.estimated_amount_cny is source.actual_amount_cny is None
    assert control.exposure_ceiling_cny == Decimal("0.1")
    assert control.retained_unknown_cost_calls == 1 and control.status == "unknown"


def test_new_round_budget_regressions_are_visible_while_actual_billing_remains_unknown() -> None:
    before = EvaluationRoundJudgment(
        round_number=1,
        normal_correct=10,
        normal_incorrect=0,
        normal_unknown=0,
        routing_status="passed",
        failed_cases=0,
        unknown_cases=0,
        cost=EvaluationCostRollup(
            round_number=1,
            known_actual_cases=0,
            unknown_actual_cases=60,
            confirmed_case_subtotal_cny=None,
            actual_amount_cny=None,
            estimated_amount_cny=None,
        ),
        actual_round_budget="unknown",
        actual_position_budget="unknown",
        test_round_budget="passed",
        test_position_budget="passed",
        test_budget_exposure_ceiling_cny=Decimal("1"),
        status="passed",
    )
    after = EvaluationRoundJudgment.model_validate(
        before.model_copy(
            update={
                "test_round_budget": "failed",
                "test_budget_exposure_ceiling_cny": Decimal("31"),
                "status": "failed",
            }
        ).model_dump()
    )
    assert round_regression(before, after)
    assert after.actual_round_budget == "unknown" and after.cost.actual_amount_cny is None


def test_current_usage_scoring_source_has_an_exact_native_migration_pin() -> None:
    from importlib import import_module

    from gridcrew_application.evaluation_rules import evaluation_rules

    migration = import_module("migrations.versions.0119_m3_file_byte_locators")
    assert evaluation_rules(usage_based=True).scoring_code_checksum == migration.NEW_CODE
    before = migration.original_body()
    after = migration.updated_body()
    assert migration.OLD_CODE in before and migration.OLD_CODE in after
    assert migration.NEW_CODE not in before and after.count(migration.NEW_CODE) == 3
    assert (
        after.replace(migration.NEW_MANIFEST_CHECK, migration.OLD_MANIFEST_CHECK).replace(
            migration.NEW_LIST, migration.OLD_LIST
        )
        == before
    )
