"""Independent read-only verification of prior test calculations; no billing or money writes."""

import json
from datetime import UTC, datetime
from decimal import Decimal, localcontext

from gridcrew_application import InvalidMutation
from gridcrew_contracts.evaluation_costs import (
    HistoricalModelCostAttempt,
    HistoricalModelTestCalculation,
)
from gridcrew_contracts.evaluation_models import HistoricalModelCall
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources
from gridcrew_contracts.gateways import ModelCallReceipt, ModelCallRequest
from gridcrew_contracts.model_observations import ModelSendSnapshot
from gridcrew_contracts.model_preparation import EstimatedModelPreparationDocument
from gridcrew_contracts.model_usage import USAGE_KIND, USAGE_SOURCE, ModelUsageEstimateDocument
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.evaluation_cost_reads import CostReads
from gridcrew_persistence.evaluation_model_sources import _Rows
from gridcrew_persistence.model_budget_models import ModelBudgetReservation, ModelBudgetSettlement
from gridcrew_persistence.model_observations import receipt_checksum
from gridcrew_persistence.model_test_costs import test_cost_document
from gridcrew_persistence.models import ActivityOperation


async def historical_test_calculation(
    state: CostReads,
    session: AsyncSession,
    native: EvaluationCaseNativeSources,
    rows: _Rows,
    call: HistoricalModelCall,
    request: ModelCallRequest,
    operation: ActivityOperation,
    reservation: ModelBudgetReservation,
    settlement: ModelBudgetSettlement,
    estimates: tuple[HistoricalModelCostAttempt, ...],
) -> HistoricalModelTestCalculation:
    if settlement.evidence_id is None or settlement.kind != "test_calculation":
        raise InvalidMutation("Test calculation needs its distinct protected source")
    evidence = await state.evidence(session, settlement.evidence_id)
    assert evidence is not None
    doc = test_cost_document(evidence)
    final = native.runs[-1]
    c = request.context
    if (
        (
            doc.scope,
            doc.task_id,
            doc.call_id,
            doc.operation_id,
            doc.reservation_id,
            doc.request_hash,
            doc.calculated_amount_cny,
            evidence.checksum,
        )
        != (
            c.scope,
            c.owner_id,
            call.call_id,
            call.operation_id,
            reservation.id,
            request.request_hash,
            settlement.amount,
            settlement.proof_hash,
        )
        or settlement.tenant_id != c.scope.tenant_id
        or settlement.reservation_id != reservation.id
        or reservation.state != "settled"
        or reservation.sent_at is None
        or any(r.closed_at is None for r in native.runs)
        or final.status in {"running", "continued_as_new"}
        or (doc.closed_run_id, doc.closed_run_generation, doc.closed_at)
        != (final.target.run_id, final.target.run_generation, final.closed_at)
        or settlement.created_at is None
        or not doc.closed_at <= settlement.created_at <= datetime.now(UTC)
        or doc.collector_principal_id == c.actor_principal_id
    ):
        raise InvalidMutation(
            "Test calculation differs from its original closed Task and settlement"
        )
    try:
        prepared = EstimatedModelPreparationDocument.model_validate_json(
            json.dumps(operation.external_receipt), strict=True
        )
    except ValueError:
        raise InvalidMutation("Test calculation requires original v2 preparation") from None
    if operation.result_digest != payload_checksum(prepared.model_dump(mode="json")):
        raise InvalidMutation("Test calculation preparation checksum differs")
    sent = {a.number: a for a in call.attempts if a.sent_at is not None}
    if not sent or set(sent) != {s.attempt for s in doc.usage_sources}:
        raise InvalidMutation("Test calculation must cover every original sent attempt")
    total = Decimal("0")
    for source in doc.usage_sources:
        attempt = sent[source.attempt]
        estimate = next((v for v in estimates if v.attempt == source.attempt), None)
        if (
            estimate is None
            or estimate.estimated_amount_cny is None
            or estimate.estimate_basis != "pinned_public_reference"
            or attempt.observation_status != "response"
        ):
            raise InvalidMutation("Test calculation has missing actual usage or reference price")
        original = await state.evidence(session, source.evidence_id)
        assert original is not None
        try:
            usage = ModelUsageEstimateDocument.model_validate_json(
                json.dumps(original.verification_details), strict=True
            )
        except ValueError:
            raise InvalidMutation("Test calculation usage source is invalid") from None
        binding = next(
            (
                b
                for b in rows.bindings
                if (b.call_id, b.attempt_number) == (call.call_id, source.attempt)
            ),
            None,
        )
        if binding is None:
            raise InvalidMutation("Test calculation has no original send binding")
        send = ModelSendSnapshot.model_validate(binding.snapshot)
        pin = next((p for p in prepared.quote_pins if p.target == send.target), None)
        observed = next(
            (
                o
                for o in attempt.observations
                if (
                    o.evidence_id,
                    o.evidence_checksum,
                    o.transport_receipt_checksum,
                    o.observed_at,
                    o.actual_model,
                    o.usage,
                )
                == (
                    usage.observation_evidence_id,
                    usage.observation_checksum,
                    usage.receipt_checksum,
                    usage.observed_at,
                    usage.actual_model,
                    usage.usage,
                )
            ),
            None,
        )
        receipt = next(
            (r for r in rows.receipts if observed is not None and r.id == observed.receipt_id), None
        )
        if (
            original.source_kind != USAGE_KIND
            or original.source != USAGE_SOURCE
            or original.schema_version != 1
            or original.verification_status != "verified"
            or original.id != usage.evidence_id()
            or original.request_id != str(original.id)
            or original.checksum != source.checksum
            or original.checksum != payload_checksum(usage.model_dump(mode="json"))
            or (
                original.tenant_id,
                original.organization_id,
                original.workspace_id,
                original.actor_id,
                original.created_at,
                original.data_time,
                original.service_or_model_version,
            )
            != (
                c.scope.tenant_id,
                c.scope.organization_id,
                c.scope.workspace_id,
                doc.collector_principal_id,
                usage.observed_at,
                usage.observed_at,
                send.target.model,
            )
            or (
                usage.scope,
                usage.task_id,
                usage.call_id,
                usage.operation_id,
                usage.reservation_id,
                usage.request_hash,
                usage.attempt,
            )
            != (
                c.scope,
                c.owner_id,
                call.call_id,
                call.operation_id,
                reservation.id,
                request.request_hash,
                source.attempt,
            )
            or usage.status != "estimated"
            or usage.collector_principal_id != doc.collector_principal_id
            or usage.estimated_amount_cny != estimate.estimated_amount_cny
            or usage.preparation_checksum != operation.result_digest
            or usage.quote_pin is None
            or usage.quote_pin != pin
            or usage.target != send.target
            or usage.actual_model != send.target.model
            or usage.send_checksum != attempt.send_checksum
            or usage.send_checksum != payload_checksum(send.model_dump(mode="json"))
            or usage.usage != attempt.usage
            or observed is None
            or receipt is None
            or receipt_checksum(
                ModelCallReceipt.model_validate_json(json.dumps(receipt.body), strict=True)
            )
            != usage.receipt_checksum
        ):
            raise InvalidMutation(
                "Test calculation differs from its original usage, price or raw response"
            )
        with localcontext() as precision:
            precision.prec = 60
            total += estimate.estimated_amount_cny
    if total != doc.calculated_amount_cny:
        raise InvalidMutation(
            "Test calculation amount differs from original usage and fixed prices"
        )
    return HistoricalModelTestCalculation(
        settlement_id=settlement.id,
        evidence_id=evidence.id,
        evidence_checksum=evidence.checksum,
        closed_run_id=doc.closed_run_id,
        closed_at=doc.closed_at,
        amount_cny=doc.calculated_amount_cny,
    )
