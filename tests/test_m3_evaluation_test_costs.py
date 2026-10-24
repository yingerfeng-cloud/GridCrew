"""Read-only test-cost evidence with real price math and explicit prior producer ports."""

from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application.evaluation_cost_sources import rollup_cost_cases
from gridcrew_contracts.model_preparation import EstimatedModelPreparationDocument
from gridcrew_contracts.model_test_costs import ModelTestCostDocument
from gridcrew_contracts.model_usage import ModelUsageEstimateDocument
from gridcrew_domain.assembly import payload_checksum
from gridcrew_model_gateway.reference_prices import FrozenPublicModelPrices
from gridcrew_persistence.evaluation_cost_sources import SqlEvaluationCostSources
from gridcrew_persistence.model_budget_models import ModelBudgetSettlement
from gridcrew_persistence.models import ActivityOperation, Evidence

from tests.fixtures.m3_evaluation_cost_cohort import CostEnvelopePort
from tests.fixtures.m3_evaluation_costs import EvaluationCostFixture
from tests.fixtures.m3_evaluation_journal_closings import ClosingFixture
from tests.fixtures.m3_evaluation_test_costs import attach_test_calculation, reference_cost_fixture


async def test_reference_amount_is_independently_recomputed_and_never_claims_a_bill(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await reference_cost_fixture(monkeypatch)
    source = await x.read()
    attempt = source.calls[0].attempts[0]
    assert attempt.estimate_basis == "pinned_public_reference"
    assert attempt.estimated_amount_cny == Decimal("0.00000160")
    assert source.actual_amount_cny is source.test_calculated_amount_cny is None
    assert source.calls[0].unknown_sent_attempts == (1,)
    assert source.assessment == "not_scored"


async def test_default_reader_never_selects_public_prices_or_test_settlements(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await reference_cost_fixture(monkeypatch)
    x.reader = SqlEvaluationCostSources(x.f.reader, reference_prices=FrozenPublicModelPrices())
    source = await x.read()
    assert source.estimated_amount_cny is None
    assert "test_calculated_amount_cny" not in source.model_dump(mode="json")
    await attach_test_calculation(x)
    with pytest.raises(InvalidMutation, match="disabled"):
        await x.read()
    with pytest.raises(ValueError, match="catalog"):
        SqlEvaluationCostSources(x.f.reader, test_costs_enabled=True)


def rewrite_price(x: EvaluationCostFixture, **fields: Any) -> None:
    row = x.f.evidence[x.pins[0].price_evidence_id]
    row.verification_details = {**row.verification_details, **fields}
    row.checksum = payload_checksum(row.verification_details)
    x.pins = (x.pins[0].model_copy(update={"price_evidence_checksum": row.checksum}), x.pins[1])
    op = x.rows[ActivityOperation][0]
    prepared = EstimatedModelPreparationDocument.model_validate(op.external_receipt)
    op.external_receipt = prepared.model_copy(update={"quote_pins": x.pins}).model_dump(mode="json")
    op.result_digest = payload_checksum(op.external_receipt)


@pytest.mark.parametrize("damage", ["rate", "expired", "source", "actor", "scope", "schema"])
async def test_rehashed_quote_cannot_change_the_frozen_price_or_its_source(
    monkeypatch: pytest.MonkeyPatch,
    damage: str,
) -> None:
    x = await reference_cost_fixture(monkeypatch)
    row = x.f.evidence[x.pins[0].price_evidence_id]
    if damage == "rate":
        rewrite_price(x, input_cny_per_million="0.01")
    elif damage == "expired":
        rewrite_price(x, expires_at=(x.f.context.send.sent_at - timedelta(seconds=1)).isoformat())
    elif damage == "source":
        row.source = "self-declared"
    elif damage == "actor":
        row.actor_id = x.f.context.request.context.actor_principal_id
    elif damage == "scope":
        row.organization_id = uuid4()
    else:
        row.schema_version = 2
    source = await x.read()
    assert source.estimated_amount_cny is source.test_calculated_amount_cny is None
    assert source.calls[0].attempts[0].estimate_reason == "usage.quote_invalid"


async def test_closed_calculation_is_separate_read_only_and_exactly_reproducible(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await reference_cost_fixture(monkeypatch)
    calculated, _ = await attach_test_calculation(x)
    before = (
        x.f.reservation.state,
        tuple((a.held_amount, a.settled_amount) for a in x.f.accounts),
        len(x.f.evidence),
    )
    result = await x.read()
    call = result.calls[0]
    assert result.test_calculated_amount_cny == result.estimated_amount_cny == Decimal("0.00000160")
    assert call.test_calculation is not None and call.test_calculation.evidence_id == calculated.id
    assert call.test_calculation.actual_cost_status == call.actual_cost_status == "unknown"
    assert result.actual_amount_cny is call.actual_amount_cny is None
    assert call.unknown_sent_attempts == (1,) and not call.charges
    assert await x.read() == result
    assert before == (
        x.f.reservation.state,
        tuple((a.held_amount, a.settled_amount) for a in x.f.accounts),
        len(x.f.evidence),
    )


def rehash_calculation(x: EvaluationCostFixture, row: Evidence) -> None:
    row.checksum = payload_checksum(row.verification_details)
    x.rows[ModelBudgetSettlement][0].proof_hash = row.checksum


@pytest.mark.parametrize(
    "damage",
    [
        "amount",
        "run",
        "generation",
        "closed_at",
        "usage",
        "send",
        "pin",
        "collector",
        "observation",
        "missing_usage",
        "missing_quote",
        "duplicate",
    ],
)
async def test_coherent_calculation_hashes_cannot_replace_original_native_and_model_sources(
    monkeypatch: pytest.MonkeyPatch,
    damage: str,
) -> None:
    x = await reference_cost_fixture(monkeypatch)
    calculated, usage_row = await attach_test_calculation(x)
    options: dict[str, dict[str, Any]]
    if damage in {"amount", "run", "generation", "closed_at"}:
        doc = ModelTestCostDocument.model_validate(calculated.verification_details)
        options = {
            "amount": {"calculated_amount_cny": Decimal("0.00000320")},
            "run": {"closed_run_id": "different-closed-run"},
            "generation": {"closed_run_generation": doc.closed_run_generation + 1},
            "closed_at": {"closed_at": doc.closed_at - timedelta(seconds=1)},
        }
        updates = options[damage]
        calculated.verification_details = doc.model_copy(update=updates).model_dump(mode="json")
        if damage == "amount":
            x.rows[ModelBudgetSettlement][0].amount = Decimal("0.00000320")
        if damage == "closed_at":
            calculated.created_at = calculated.data_time = doc.closed_at - timedelta(seconds=1)
        rehash_calculation(x, calculated)
    elif damage in {"usage", "send", "pin", "collector", "observation"}:
        usage = ModelUsageEstimateDocument.model_validate(usage_row.verification_details)
        assert usage.quote_pin is not None
        options = {
            "usage": {"usage": usage.usage.model_copy(update={"output_tokens": 3})},
            "send": {"send_checksum": "0" * 64},
            "pin": {
                "quote_pin": usage.quote_pin.model_copy(
                    update={"price_evidence_checksum": "0" * 64}
                )
            },
            "collector": {"collector_principal_id": uuid4()},
            "observation": {"observation_checksum": "0" * 64},
        }
        updates = options[damage]
        usage_row.verification_details = usage.model_copy(update=updates).model_dump(mode="json")
        usage_row.checksum = payload_checksum(usage_row.verification_details)
        doc = ModelTestCostDocument.model_validate(calculated.verification_details)
        calculated.verification_details = doc.model_copy(
            update={
                "usage_sources": (
                    doc.usage_sources[0].model_copy(update={"checksum": usage_row.checksum}),
                )
            }
        ).model_dump(mode="json")
        rehash_calculation(x, calculated)
    elif damage == "missing_usage":
        x.f.evidence.pop(usage_row.id)
    elif damage == "missing_quote":
        x.f.evidence.pop(x.pins[0].price_evidence_id)
    else:
        first = x.rows[ModelBudgetSettlement][0]
        x.rows[ModelBudgetSettlement].append(
            ModelBudgetSettlement(
                id=uuid4(),
                tenant_id=first.tenant_id,
                reservation_id=first.reservation_id,
                kind=first.kind,
                evidence_id=first.evidence_id,
                amount=first.amount,
                proof_hash=first.proof_hash,
                created_at=first.created_at,
            )
        )
    with pytest.raises(InvalidMutation):
        await x.read()


async def test_actual_bill_and_reference_calculation_remain_distinct_when_both_exist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await reference_cost_fixture(monkeypatch)
    await attach_test_calculation(x)
    await x.attach_charge("0.01")
    source = await x.read()
    assert source.actual_amount_cny == Decimal("0.01")
    assert source.test_calculated_amount_cny == Decimal("0.00000160")
    assert source.calls[0].actual_cost_status == "recorded_complete"
    assert len(source.calls[0].charges) == 1


async def test_calculation_current_read_permission_is_required(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await reference_cost_fixture(monkeypatch)
    await attach_test_calculation(x)
    x.f.denied.add("evidence:read")
    with pytest.raises(AuthorizationDenied):
        await x.read()


async def test_conflicting_usage_after_calculation_cannot_remain_a_known_total(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    x = await reference_cost_fixture(monkeypatch)
    await attach_test_calculation(x)
    body = json.loads(x.f.body)
    body["usage"]["prompt_tokens"] += 1
    await x.f.later_observation(body=json.dumps(body).encode())
    with pytest.raises(InvalidMutation, match="missing actual usage"):
        await x.read()


@pytest.mark.parametrize("unknown", [False, True])
async def test_three_round_test_totals_keep_actual_bills_unknown_and_preserve_missing_cases(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    unknown: bool,
) -> None:
    x = await reference_cost_fixture(monkeypatch)
    await attach_test_calculation(x)
    f = await ClosingFixture.create(tmp_path)
    record = await f.query_service._read(f.subject, f.identity)
    port = CostEnvelopePort(await x.read(), record)
    if unknown:
        port.unknown.add(record.receipt.tasks[0].task_id)
    result = rollup_cost_cases(record, port.all(x.f.native))
    assert result.total.actual_amount_cny is None
    assert result.total.unknown_actual_cases == 180
    assert result.total.test_calculated_amount_cny == (None if unknown else Decimal("0.00028800"))
    assert result.assessment == "not_scored"
    assert len(result.cases) == 180


@pytest.mark.parametrize("field", ["settlement_id", "evidence_id"])
async def test_test_calculation_identity_cannot_be_counted_for_two_cases(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    field: str,
) -> None:
    x = await reference_cost_fixture(monkeypatch)
    await attach_test_calculation(x)
    f = await ClosingFixture.create(tmp_path)
    record = await f.query_service._read(f.subject, f.identity)
    port = CostEnvelopePort(await x.read(), record)
    cases = list(port.all(x.f.native))
    original, duplicate = cases[0].calls[0].test_calculation, cases[1].calls[0].test_calculation
    assert original is not None and duplicate is not None
    call = (
        cases[1]
        .calls[0]
        .model_copy(
            update={
                "test_calculation": duplicate.model_copy(update={field: getattr(original, field)})
            }
        )
    )
    cases[1] = cases[1].model_copy(update={"calls": (call,)})
    with pytest.raises(InvalidMutation, match="reused"):
        rollup_cost_cases(record, tuple(cases))
