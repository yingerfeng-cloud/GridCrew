"""Reference calculation from original software observations; never real provider bills."""

import json
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_contracts.model_preparation import (
    EstimatedModelPreparationDocument,
    ModelPreparationDocument,
)
from gridcrew_contracts.model_usage import USAGE_KIND, ModelUsageEstimateDocument
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.model_charges import charge_document
from gridcrew_persistence.model_usage import SqlModelUsageEstimates

from packages.py.persistence.tests.test_model_reference_quotes import Fixture


async def prepared(monkeypatch: pytest.MonkeyPatch, *, legacy: bool = False) -> Fixture:
    f = Fixture(monkeypatch)
    _, _, pin = await f.bind()
    assert f.u.operation is not None
    old = ModelPreparationDocument.model_validate(f.u.operation.external_receipt)
    pins = (pin, old.quote_pins[1])
    data = old.model_dump(exclude={"profile", "counter_profiles", "count_checksums", "quote_pins"})
    doc = (
        old.model_copy(update={"quote_pins": pins})
        if legacy
        else EstimatedModelPreparationDocument(
            **data,
            quote_pins=pins,
            estimate_profiles=("gridcrew.model.visible-utf8-estimate.v1",) * 2,
            estimate_checksums=("a" * 64, "b" * 64),
        )
    )
    f.u.operation.external_receipt = doc.model_dump(mode="json")
    f.u.operation.result_digest = payload_checksum(f.u.operation.external_receipt)
    # The explicit software send happens after the reference was bound, as in the real sender.
    now = datetime.now(UTC)
    send = f.u.context.send.model_copy(update={"sent_at": now})
    f.u.context = f.u.context.model_copy(
        update={"send": send, "observed_at": now, "received_at": now}
    )
    f.u.attempt.sent_at = f.u.reservation.sent_at = now
    f.u.binding.snapshot = send.model_dump(mode="json")
    f.u.binding.checksum = payload_checksum(f.u.binding.snapshot)
    body = json.loads(f.u.body)
    body["model"] = send.target.model
    body["usage"] = {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30}
    f.u.body = json.dumps(body).encode()
    f.u.proof._usage = SqlModelUsageEstimates(
        f.u.proof, estimated_inputs_enabled=True, references=f.references
    )
    return f


def usage(f: Fixture) -> ModelUsageEstimateDocument:
    return ModelUsageEstimateDocument.model_validate(
        next(e.verification_details for e in f.u.evidence.values() if e.source_kind == USAGE_KIND)
    )


@pytest.mark.parametrize("legacy", [False, True])
async def test_original_totals_times_bound_public_price_remain_a_calculation_not_an_account_charge(
    monkeypatch: pytest.MonkeyPatch,
    legacy: bool,
) -> None:
    f = await prepared(monkeypatch, legacy=legacy)
    receipt = await f.u.record()
    doc = usage(f)
    assert doc.status == "estimated" and doc.estimated_amount_cny == Decimal("0.00001200")
    assert doc.actual_cost_status == "unknown" and doc.actual_amount_cny is None
    assert receipt.cost.status == "unknown" and receipt.cost.actual_amount is None
    before = len(f.u.evidence), len(f.u.usage_events)
    assert await f.u.record() == receipt
    assert before == (len(f.u.evidence), len(f.u.usage_events))
    assert f.u.reservation.state == "held"
    row = next(e for e in f.u.evidence.values() if e.source_kind == USAGE_KIND)
    with pytest.raises(InvalidMutation):
        charge_document(row)


@pytest.mark.parametrize("change", ["price", "reader", "disabled", "preparation", "model"])
async def test_unknown_reference_basis_preserves_raw_receipt_without_releasing_or_inventing_cost(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    f = await prepared(monkeypatch)
    assert f.u.operation is not None
    doc = EstimatedModelPreparationDocument.model_validate(f.u.operation.external_receipt)
    if change == "price":
        f.u.evidence[doc.quote_pins[0].price_evidence_id].verification_status = "unverified"
    elif change == "reader":
        f.u.proof._usage = SqlModelUsageEstimates(f.u.proof, estimated_inputs_enabled=True)
    elif change == "disabled":
        f.references._enabled = False
    elif change == "preparation":
        f.u.proof._usage = SqlModelUsageEstimates(f.u.proof, references=f.references)
    else:
        body = json.loads(f.u.body)
        body["model"] = "other-model"
        f.u.body = json.dumps(body).encode()
    receipt = await f.u.record()
    result = usage(f)
    assert result.status == "unknown" and result.estimated_amount_cny is None
    assert result.actual_cost_status == "unknown" and result.actual_amount_cny is None
    assert f.u.evidence[receipt.evidence_ids[0]].verification_status == "verified"
    assert f.u.reservation.state == "held" and f.u.reservation.sent_at is not None
