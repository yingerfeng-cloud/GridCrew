"""Cost source algorithms over explicit SQL, account-statement, SDK and object-store ports."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application.artifacts import ArtifactStorageUnavailable
from gridcrew_persistence.model_budget_models import (
    ModelBudgetAccount,
    ModelBudgetReservationAccount,
    ModelBudgetSettlement,
    ModelBudgetTaskBinding,
)
from gridcrew_persistence.models import ArtifactEvidenceLink

from tests.fixtures.m3_evaluation_costs import EvaluationCostFixture


async def test_estimate_is_recomputed_once_from_actual_usage_but_actual_fee_stays_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await EvaluationCostFixture.create(monkeypatch)
    value = await x.read()
    call = value.calls[0]
    usage = call.attempts[0].usage
    assert usage.input_tokens is not None and usage.output_tokens is not None
    estimate = (Decimal(usage.input_tokens) + Decimal(usage.output_tokens) * 2) / Decimal(1000000)
    assert value.estimated_amount_cny == estimate
    assert value.actual_amount_cny is None and call.actual_amount_cny is None
    assert call.confirmed_subtotal_cny is None and call.reserved_amount_cny == Decimal("0.1")
    assert call.unknown_sent_attempts == (1,) and value.assessment == "not_scored"
    for forbidden in (
        "credential_ref",
        "base_url",
        'provider_request_id"',
        "object_key",
        "content_base64",
    ):
        assert forbidden not in value.model_dump_json()


@pytest.mark.parametrize("amount", ["0.01", "0", "1.00000001"])
async def test_actual_confirmed_statement_is_distinct_from_estimate_and_preserves_overspend(
    monkeypatch: pytest.MonkeyPatch, amount: str
) -> None:
    x = await EvaluationCostFixture.create(monkeypatch)
    await x.attach_charge(amount)
    before = x.f.reservation.state, tuple((a.held_amount, a.settled_amount) for a in x.f.accounts)
    value = await x.read()
    assert value.actual_amount_cny == Decimal(amount)
    assert value.calls[0].actual_cost_status == "recorded_complete"
    assert value.estimated_amount_cny != value.actual_amount_cny
    assert len(value.calls[0].charges) == 1 and not value.calls[0].unknown_sent_attempts
    assert before == (
        x.f.reservation.state,
        tuple((a.held_amount, a.settled_amount) for a in x.f.accounts),
    )
    assert value.assessment == "not_scored"


async def test_additional_real_statement_entries_are_added_exactly_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await EvaluationCostFixture.create(monkeypatch)
    await x.attach_charge("0.01000001")
    await x.attach_charge("0.00000001", kind="additional", key="synthetic-additional")
    value = await x.read()
    assert value.actual_amount_cny == Decimal("0.01000002") and len(value.calls[0].charges) == 2
    assert await x.read() == value


async def test_duplicate_billing_entry_cannot_be_recharged_with_new_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await EvaluationCostFixture.create(monkeypatch)
    await x.attach_charge()
    await x.attach_charge("0.02", kind="additional")
    with pytest.raises(InvalidMutation, match="duplicated"):
        await x.read()


@pytest.mark.parametrize(
    "field", ["provider_request_id_checksum", "receipt_checksum", "send_checksum", "target"]
)
async def test_coherently_rehashed_bill_still_needs_its_original_send_and_response(
    monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    x = await EvaluationCostFixture.create(monkeypatch)

    def corrupt(entry):  # type: ignore[no-untyped-def]
        value = (
            entry.target.model_copy(update={"price_version": "another.price"})
            if field == "target"
            else "0" * 64
        )
        return entry.model_copy(update={field: value})

    await x.attach_charge(mutate=corrupt)
    with pytest.raises(InvalidMutation, match="billing entry"):
        await x.read()


@pytest.mark.parametrize("damage", ["link", "bytes", "amount", "missing_evidence"])
async def test_billing_graph_integrity_and_original_amount_are_required(
    monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    x = await EvaluationCostFixture.create(monkeypatch)
    doc, _ = await x.attach_charge()
    if damage == "link":
        x.rows[ArtifactEvidenceLink][0].status = "removed"
    elif damage == "bytes":
        version = x.m1.versions[doc.statement.artifact_id, doc.statement.artifact_version]
        x.blobs.data[version.object_key] = b"{}", "application/json"
    elif damage == "amount":
        x.rows[ModelBudgetSettlement][0].amount = Decimal("0")
    else:
        x.f.evidence.pop(doc.evidence_id())
    with pytest.raises((InvalidMutation, ArtifactStorageUnavailable)):
        await x.read()


@pytest.mark.parametrize(
    "action", ["task:read", "execution:read", "evidence:read", "artifact:read", "artifact:download"]
)
async def test_current_reader_permissions_cannot_be_borrowed_from_the_collector(
    monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    x = await EvaluationCostFixture.create(monkeypatch)
    await x.attach_charge()
    x.f.denied.add(action)
    with pytest.raises(AuthorizationDenied):
        await x.read()


async def test_independent_reader_needs_no_execution_or_evidence_create_permission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await EvaluationCostFixture.create(monkeypatch)
    doc, _ = await x.attach_charge()
    reviewer = replace(x.f.collector, principal_id=uuid4())
    x.allowed_principals = {reviewer.principal_id}
    from gridcrew_application.policy import Action

    allowed = {"task:read", "execution:read", "evidence:read", "artifact:read", "artifact:download"}
    x.f.denied = {a.value for a in Action if a.value not in allowed}
    value = await x.reader.read(reviewer, x.f.native)
    assert (
        value.actual_amount_cny == Decimal("0.01")
        and value.calls[0].charges[0].evidence_id == doc.evidence_id()
    )


@pytest.mark.parametrize("what", ["quote_missing", "preparation_missing", "quote_hash"])
async def test_unavailable_quote_cannot_turn_a_reservation_into_actual_or_estimated_cost(
    monkeypatch: pytest.MonkeyPatch, what: str
) -> None:
    from gridcrew_persistence.models import ActivityOperation

    x = await EvaluationCostFixture.create(monkeypatch)
    if what == "quote_missing":
        x.f.evidence.pop(x.pins[0].price_evidence_id)
    elif what == "quote_hash":
        x.f.evidence[x.pins[0].price_evidence_id].checksum = "0" * 64
    else:
        x.rows[ActivityOperation][0].external_receipt = None
    value = await x.read()
    assert value.actual_amount_cny is value.estimated_amount_cny is None
    assert value.calls[0].attempts[0].estimate_reason != "usage.estimated_from_pinned_quote"


@pytest.mark.parametrize("what", ["round", "account", "sent_release", "sending_day"])
async def test_original_account_graph_and_send_state_are_not_current_guesswork(
    monkeypatch: pytest.MonkeyPatch, what: str
) -> None:
    x = await EvaluationCostFixture.create(monkeypatch)
    if what == "round":
        x.rows[ModelBudgetTaskBinding][0].round_account_id = uuid4()
    elif what == "account":
        x.rows[ModelBudgetReservationAccount].pop()
    elif what == "sent_release":
        x.f.reservation.state = "released"
    else:
        next(a for a in x.f.accounts if a.kind == "daily").bucket_key = "daily:2000-01-01"
    with pytest.raises(InvalidMutation):
        await x.read()


async def test_unrelated_global_balances_do_not_leak_or_invalidate_case_sources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await EvaluationCostFixture.create(monkeypatch)
    first = await x.read()
    for account in x.rows[ModelBudgetAccount]:
        account.held_amount, account.settled_amount = Decimal("0.5"), Decimal("0.5")
    assert await x.read() == first
    assert (
        "held_amount" not in first.model_dump_json()
        and "settled_amount" not in first.model_dump_json()
    )


@pytest.mark.parametrize("change", ["permission", "reservation", "settlement"])
async def test_late_changes_discard_historical_cost_export(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    x = await EvaluationCostFixture.create(monkeypatch)
    await x.attach_charge()
    original = x.blobs.get_bytes_bounded

    def changed(key: str, bound: int) -> bytes:
        result = original(key, bound)
        if change == "permission":
            x.f.denied.add("execution:read")
        elif change == "reservation":
            x.f.reservation.revision += 1
        else:
            x.rows[ModelBudgetSettlement][0].amount = Decimal("0.02")
        return result

    monkeypatch.setattr(x.blobs, "get_bytes_bounded", changed)
    with pytest.raises((InvalidMutation, AuthorizationDenied)):
        await x.read()


async def test_cancellation_is_not_an_unknown_zero_fee(monkeypatch: pytest.MonkeyPatch) -> None:
    x = await EvaluationCostFixture.create(monkeypatch)

    def cancel(_: int, model: object) -> None:
        if model is ModelBudgetSettlement:
            raise asyncio.CancelledError

    x.after_query = cancel
    with pytest.raises(asyncio.CancelledError):
        await x.read()


@pytest.mark.parametrize("value", [0.1, -1, "NaN", "0.000000001"])
def test_cost_contracts_refuse_imprecise_or_invalid_money(value: object) -> None:
    from gridcrew_contracts.evaluation_costs import CostAmount
    from pydantic import TypeAdapter

    with pytest.raises(ValueError):
        TypeAdapter(CostAmount).validate_python(value)


async def test_multiple_response_observations_do_not_multiply_one_send_estimate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await EvaluationCostFixture.create(monkeypatch)
    initial = await x.read()
    await x.f.later_observation()
    await x.f.later_observation(unknown=True)
    value = await x.read()
    assert len(value.models.calls[0].attempts[0].observations) == 3
    assert value.estimated_amount_cny == initial.estimated_amount_cny
    assert value.actual_amount_cny is None


async def test_conflicting_original_responses_keep_usage_and_estimate_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    x = await EvaluationCostFixture.create(monkeypatch)
    body = json.loads(x.f.body)
    body["usage"]["prompt_tokens"] += 1
    await x.f.later_observation(body=json.dumps(body).encode())
    value = await x.read()
    assert value.calls[0].attempts[0].response_status == "conflicting"
    assert value.actual_amount_cny is value.estimated_amount_cny is None


async def test_primary_and_backup_attempts_are_both_retained_for_costs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await EvaluationCostFixture.create(monkeypatch)
    await x.f.add_fallback_source()
    value = await x.read()
    assert [a.attempt for a in value.calls[0].attempts] == [1, 2]
    assert {a.target_key for a in value.calls[0].attempts} == {
        "bailian.cn.flash.20260715",
        "ark.cn.lite.260915",
    }
    assert value.calls[0].unknown_sent_attempts == (1, 2)
    assert value.actual_amount_cny is None


@pytest.mark.parametrize("status", ["canceled", "terminated", "timed_out"])
async def test_task_cancellation_or_timeout_never_erases_an_actual_recorded_charge(
    monkeypatch: pytest.MonkeyPatch,
    status: str,
) -> None:
    x = await EvaluationCostFixture.create(monkeypatch)
    await x.attach_charge()
    x.f.native = x.f.native.model_copy(
        update={"runs": (x.f.native.runs[0].model_copy(update={"status": status}),)}
    )
    value = await x.read()
    assert value.actual_amount_cny == Decimal("0.01")
    assert x.f.receipt.cost.status == "unknown"


async def test_proven_unsent_release_is_separate_from_a_zero_amount_bill(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await EvaluationCostFixture.create(monkeypatch)
    f = x.f
    f.receipts.clear()
    f.bindings.clear()
    f.attempt.sent_at, f.attempt.state = None, "abandoned_unsent"
    f.call.state = "claimed"
    f.reservation.sent_at, f.reservation.state = None, "released"
    run = f.native.runs[0]
    fact = run.activities[0].fact
    from gridcrew_contracts.evaluation_native import NativeCognitionFact

    assert isinstance(fact, NativeCognitionFact) and fact.result is not None
    result = fact.result.model_copy(
        update={
            "invocation": fact.result.invocation.model_copy(
                update={"receipt_id": None, "state": "busy", "reason_code": "model.unsent"}
            )
        }
    )
    activity = run.activities[0].model_copy(
        update={"fact": fact.model_copy(update={"result": result})}
    )
    f.native = f.native.model_copy(
        update={"runs": (run.model_copy(update={"activities": (activity,)}),)}
    )
    x.rows[ModelBudgetSettlement] = [
        ModelBudgetSettlement(
            id=uuid4(),
            tenant_id=f.task.tenant_id,
            reservation_id=f.reservation.id,
            kind="unsent_release",
            amount=Decimal("0"),
            evidence_id=None,
            proof_hash=f.call.request_hash,
            created_at=datetime.now(UTC),
        )
    ]
    value = await x.read()
    assert value.actual_amount_cny == value.estimated_amount_cny == Decimal("0")
    assert value.calls[0].actual_cost_status == "verified_unsent"
    assert not value.calls[0].charges and value.calls[0].confirmed_subtotal_cny is None
