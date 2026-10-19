"""Recompute estimates from original responses and original account quote pins only."""

import json

from gridcrew_application.registry_resolution import scope_allows
from gridcrew_contracts.evaluation_costs import HistoricalModelCostAttempt
from gridcrew_contracts.evaluation_models import HistoricalModelAttempt
from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.model_observations import ModelSendSnapshot
from gridcrew_contracts.model_preparation import ModelPreparationDocument
from gridcrew_contracts.model_targets import ModelAccountAccessDocument, ModelAccountPriceDocument
from gridcrew_domain.assembly import AssetScope, payload_checksum
from gridcrew_domain.model_prices import estimate_observed_usage
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.evaluation_cost_reads import CostReads
from gridcrew_persistence.models import ActivityOperation


async def historical_cost_estimate(
    state: CostReads,
    session: AsyncSession,
    request: ModelCallRequest,
    operation: ActivityOperation,
    attempt: HistoricalModelAttempt,
    send: ModelSendSnapshot | None,
) -> HistoricalModelCostAttempt:
    value: dict[str, object] = dict(
        attempt=attempt.number,
        send_checksum=attempt.send_checksum,
        target_key=attempt.target_key,
        response_status=attempt.observation_status,
        usage=attempt.usage,
        estimated_amount_cny=None,
        estimate_reason="usage.unsent",
    )
    if send is None:
        return HistoricalModelCostAttempt.model_validate(value)
    if attempt.observation_status != "response":
        value["estimate_reason"] = "usage." + attempt.observation_status
        return HistoricalModelCostAttempt.model_validate(value)
    usage = attempt.usage
    if usage.input_tokens is None or usage.output_tokens is None:
        value["estimate_reason"] = "usage.totals_unavailable"
        return HistoricalModelCostAttempt.model_validate(value)
    if (
        usage.input_tokens > request.max_input_tokens
        or usage.output_tokens > request.max_output_tokens
    ):
        value["estimate_reason"] = "usage.limit_exceeded"
        return HistoricalModelCostAttempt.model_validate(value)
    if operation.external_receipt is None:
        value["estimate_reason"] = "usage.preparation_unavailable"
        return HistoricalModelCostAttempt.model_validate(value)
    try:
        prepared = ModelPreparationDocument.model_validate_json(
            json.dumps(operation.external_receipt), strict=True
        )
    except ValueError:
        value["estimate_reason"] = "usage.preparation_invalid"
        return HistoricalModelCostAttempt.model_validate(value)
    c = request.context
    digest = payload_checksum(prepared.model_dump(mode="json"))
    if digest != operation.result_digest or (
        prepared.tenant_id,
        prepared.task_id,
        prepared.operation_id,
        prepared.request_hash,
        prepared.reservation_id,
    ) != (
        c.scope.tenant_id,
        c.owner_id,
        operation.operation_id,
        request.request_hash,
        request.budget_reservation_id,
    ):
        value["estimate_reason"] = "usage.preparation_invalid"
        return HistoricalModelCostAttempt.model_validate(value)
    value["preparation_checksum"] = digest
    pins = [p for p in prepared.quote_pins if p.target == send.target]
    if len(pins) != 1:
        value["estimate_reason"] = "usage.quote_invalid"
        return HistoricalModelCostAttempt.model_validate(value)
    pin = pins[0]
    access = await state.evidence(session, pin.access_evidence_id, required=False)
    price = await state.evidence(session, pin.price_evidence_id, required=False)
    if access is None or price is None:
        value["estimate_reason"] = "usage.quote_unavailable"
        return HistoricalModelCostAttempt.model_validate(value)
    value.update(price_evidence_id=price.id, price_evidence_checksum=price.checksum)
    try:
        access_doc = ModelAccountAccessDocument.model_validate_json(
            json.dumps(access.verification_details), strict=True
        )
        quote = ModelAccountPriceDocument.model_validate_json(
            json.dumps(price.verification_details), strict=True
        )
        for row, kind, doc, sha, source, key in (
            (
                access,
                "model_account_access_v1",
                access_doc,
                pin.access_evidence_checksum,
                send.target.base_url,
                access_doc.provider_request_id,
            ),
            (
                price,
                "model_account_price_v1",
                quote,
                pin.price_evidence_checksum,
                "gridcrew.server.model-account-price-mapping.v1",
                quote.quote_id,
            ),
        ):
            if (
                row.source_kind != kind
                or row.source != source
                or row.request_id != key
                or row.schema_version != 1
                or row.verification_status != "verified"
                or row.service_or_model_version != send.target.model
                or doc.target != send.target
                or row.checksum != sha
                or sha != payload_checksum(doc.model_dump(mode="json"))
                or row.data_time != doc.observed_at
                or not doc.observed_at <= send.sent_at < doc.expires_at
                or doc.expires_at < request.deadline
                or not scope_allows(
                    AssetScope(c.scope.tenant_id, c.scope.organization_id, c.scope.workspace_id),
                    AssetScope(row.tenant_id, row.organization_id, row.workspace_id),
                )
            ):
                raise ValueError("Original account quote source differs")
        if (
            quote.access_evidence_checksum != access.checksum
            or quote.input_tokens_upper_inclusive < request.max_input_tokens
        ):
            raise ValueError("Original quote covers another access or token tier")
        amount = estimate_observed_usage(
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            input_rate=quote.input_cny_per_million,
            output_rate=quote.output_cny_per_million,
        )
    except ValueError:
        value["estimate_reason"] = "usage.quote_invalid"
        return HistoricalModelCostAttempt.model_validate(value)
    value.update(estimated_amount_cny=amount, estimate_reason="usage.estimated_from_pinned_quote")
    return HistoricalModelCostAttempt.model_validate(value)
