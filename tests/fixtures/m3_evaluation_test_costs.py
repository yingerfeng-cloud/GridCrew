"""Prior calculation facts are explicit ports; independent read/price math remains real."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from gridcrew_contracts.model_preparation import (
    EstimatedModelPreparationDocument,
    ModelTargetQuotePin,
)
from gridcrew_contracts.model_test_costs import (
    TEST_COST_KIND,
    TEST_COST_SOURCE,
    TEST_COST_VERSION,
    ModelTestCostDocument,
    TestCostUsageReference,
)
from gridcrew_contracts.model_usage import USAGE_KIND, USAGE_SOURCE, ModelUsageEstimateDocument
from gridcrew_domain.assembly import payload_checksum
from gridcrew_domain.model_prices import estimate_observed_usage
from gridcrew_model_gateway.reference_prices import FrozenPublicModelPrices
from gridcrew_persistence.evaluation_cost_sources import SqlEvaluationCostSources
from gridcrew_persistence.model_budget_models import ModelBudgetSettlement
from gridcrew_persistence.model_reference_quotes import KIND, SOURCE, reference_quote_identity
from gridcrew_persistence.models import ActivityOperation, Evidence

from tests.fixtures.m3_evaluation_costs import EvaluationCostFixture


def stable_evidence(x: EvaluationCostFixture, row: Evidence, identity: UUID) -> Evidence:
    x.f.evidence.pop(row.id)
    row.id, row.request_id = identity, str(identity)
    x.f.evidence[row.id] = row
    return row


async def reference_cost_fixture(monkeypatch: pytest.MonkeyPatch) -> EvaluationCostFixture:
    x = await EvaluationCostFixture.create(monkeypatch, estimated=True)
    f = x.f
    pins = []
    catalog = FrozenPublicModelPrices()
    for pin in x.pins:
        access = f.evidence[pin.access_evidence_id]
        previous = f.evidence[pin.price_evidence_id]
        assert access.data_time is not None
        quote = catalog.quote(
            pin.target,
            access.checksum,
            access.data_time,
            f.context.request.deadline,
        )
        f.evidence.pop(previous.id)
        price = x.document(
            KIND, pin.target.model, quote.model_dump(mode="json"), SOURCE, "prior", quote.bound_at
        )
        stable_evidence(
            x,
            price,
            reference_quote_identity(f.context.request.context.scope, pin.target, access.checksum),
        )
        pins.append(
            ModelTargetQuotePin(
                target=pin.target,
                access_evidence_id=access.id,
                access_evidence_checksum=access.checksum,
                price_evidence_id=price.id,
                price_evidence_checksum=price.checksum,
            )
        )
    x.pins = tuple(pins)
    request = f.context.request
    assert f.prepared.input_binding is not None
    prepared = EstimatedModelPreparationDocument(
        tenant_id=request.context.scope.tenant_id,
        task_id=f.task.id,
        operation_id=f.call.operation_id,
        request_hash=request.request_hash,
        reservation_id=f.reservation.id,
        amount_cny=f.reservation.amount,
        quote_pins=x.pins,
        messages_checksum=f.prepared.input_binding.messages_checksum,
        estimate_profiles=("gridcrew.model.visible-utf8-estimate.v1",) * 2,
        # Explicit prior funding port, not a claim of two production preparations.
        estimate_checksums=("b" * 64, "c" * 64),
    )
    op = x.rows[ActivityOperation][0]
    op.external_receipt = prepared.model_dump(mode="json")
    op.result_digest = payload_checksum(op.external_receipt)
    x.reader = SqlEvaluationCostSources(f.reader, test_costs_enabled=True, reference_prices=catalog)
    return x


async def attach_test_calculation(x: EvaluationCostFixture) -> tuple[Evidence, Evidence]:
    """Materialize a prior producer boundary; this does not call or replace its verifier."""
    f = x.f
    models = await f.reader.read(f.collector, f.native)
    attempt = models.calls[0].attempts[0]
    observation = attempt.observations[0]
    pin = x.pins[0]
    bound_at = f.evidence[pin.price_evidence_id].data_time
    assert bound_at is not None
    quote = FrozenPublicModelPrices().quote(
        pin.target,
        pin.access_evidence_checksum,
        bound_at,
        f.context.request.deadline,
    )
    assert attempt.usage.input_tokens is not None and attempt.usage.output_tokens is not None
    amount = estimate_observed_usage(
        input_tokens=attempt.usage.input_tokens,
        output_tokens=attempt.usage.output_tokens,
        input_rate=quote.input_cny_per_million,
        output_rate=quote.output_cny_per_million,
    )
    usage = ModelUsageEstimateDocument(
        scope=f.context.request.context.scope,
        task_id=f.task.id,
        call_id=f.call.id,
        operation_id=f.call.operation_id,
        reservation_id=f.reservation.id,
        request_hash=f.call.request_hash,
        attempt=attempt.number,
        target=f.context.send.target,
        actual_model=observation.actual_model,
        send_checksum=payload_checksum(f.context.send.model_dump(mode="json")),
        observation_evidence_id=observation.evidence_id,
        observation_checksum=observation.evidence_checksum,
        receipt_checksum=observation.transport_receipt_checksum,
        preparation_checksum=x.rows[ActivityOperation][0].result_digest,
        quote_pin=pin,
        usage=attempt.usage,
        status="estimated",
        estimated_amount_cny=amount,
        reason_code="usage.estimated_from_pinned_quote",
        collector_principal_id=f.collector.principal_id,
        observed_at=observation.observed_at,
    )
    source = x.document(
        USAGE_KIND,
        pin.target.model,
        usage.model_dump(mode="json"),
        USAGE_SOURCE,
        "prior",
        usage.observed_at,
    )
    stable_evidence(x, source, usage.evidence_id())
    final = f.native.runs[-1]
    assert final.closed_at is not None
    doc = ModelTestCostDocument(
        scope=usage.scope,
        task_id=usage.task_id,
        call_id=usage.call_id,
        operation_id=usage.operation_id,
        reservation_id=usage.reservation_id,
        request_hash=usage.request_hash,
        closed_run_id=final.target.run_id,
        closed_run_generation=final.target.run_generation,
        closed_at=final.closed_at,
        usage_sources=(
            TestCostUsageReference(
                attempt=attempt.number, evidence_id=source.id, checksum=source.checksum
            ),
        ),
        calculated_amount_cny=amount,
        collector_principal_id=usage.collector_principal_id,
    )
    calculated = x.document(
        TEST_COST_KIND,
        TEST_COST_VERSION,
        doc.model_dump(mode="json"),
        TEST_COST_SOURCE,
        "prior",
        doc.closed_at,
    )
    stable_evidence(x, calculated, doc.evidence_id())
    x.rows[ModelBudgetSettlement].append(
        ModelBudgetSettlement(
            id=uuid4(),
            tenant_id=doc.scope.tenant_id,
            reservation_id=doc.reservation_id,
            kind="test_calculation",
            amount=amount,
            evidence_id=calculated.id,
            proof_hash=calculated.checksum,
            created_at=datetime.now(UTC),
        )
    )
    f.reservation.state = "settled"
    return calculated, source
