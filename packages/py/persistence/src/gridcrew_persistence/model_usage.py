"""Append actual usage and pinned-quote estimates without claiming an account charge."""

import json
from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from gridcrew_application import (
    IdempotencyConflict,
    InvalidMutation,
    MutationMetadata,
    ResourceNotFound,
)
from gridcrew_application.model_call_identity import model_operation_id
from gridcrew_application.model_cost_collection import ModelTestCostUnavailable
from gridcrew_application.registry_resolution import scope_allows
from gridcrew_contracts.gateways import ModelCallReceipt, ModelCallRequest
from gridcrew_contracts.model_first_business import KIND as FIRST_BUSINESS_KIND
from gridcrew_contracts.model_first_business import FirstBusinessBasis
from gridcrew_contracts.model_preparation import (
    EstimatedModelPreparationDocument,
    ModelPreparationDocument,
    ModelPreparationFacts,
    ModelTargetQuotePin,
)
from gridcrew_contracts.model_reference_prices import ModelReferencePriceDocument
from gridcrew_contracts.model_targets import ModelAccountAccessDocument, ModelAccountPriceDocument
from gridcrew_contracts.model_usage import (
    USAGE_KIND,
    USAGE_SOURCE,
    ModelUsageEstimateDocument,
    UsageReason,
)
from gridcrew_domain.assembly import AssetScope, payload_checksum
from gridcrew_domain.model_prices import estimate_observed_usage
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.change_log import append_change
from gridcrew_persistence.model_first_business import read_used_basis
from gridcrew_persistence.model_observations import (
    SqlModelTransportObservations,
    VerifiedModelObservation,
    bound_send,
    receipt_checksum,
)
from gridcrew_persistence.model_reference_quotes import KIND as REFERENCE_KIND
from gridcrew_persistence.model_reference_quotes import SqlModelReferenceQuotes
from gridcrew_persistence.models import ActivityOperation, Evidence


@dataclass(frozen=True, slots=True)
class _Quote:
    preparation_checksum: str | None
    pin: ModelTargetQuotePin | None
    price: ModelAccountPriceDocument | ModelReferencePriceDocument | None
    reason: UsageReason


class SqlModelUsageEstimates:
    def __init__(
        self,
        observations: SqlModelTransportObservations,
        *,
        estimated_inputs_enabled: bool = False,
        references: SqlModelReferenceQuotes | None = None,
    ) -> None:
        self._observations = observations
        self._estimated_inputs_enabled, self._references = estimated_inputs_enabled, references

    async def _quote(
        self,
        session: AsyncSession,
        request: ModelCallRequest,
        observed: VerifiedModelObservation,
    ) -> _Quote:
        c, send = request.context, observed.context.send
        operation = await session.get(
            ActivityOperation, (c.scope.tenant_id, model_operation_id(request))
        )
        if operation is None or operation.external_receipt is None:
            return _Quote(None, None, None, "usage.preparation_unavailable")
        try:
            prepared: ModelPreparationFacts
            if operation.external_receipt.get("profile") == "gridcrew.model.preparation.v2":
                if self._estimated_inputs_enabled is not True:
                    raise ValueError("Estimated model preparation is disabled")
                prepared = EstimatedModelPreparationDocument.model_validate_json(
                    json.dumps(operation.external_receipt), strict=True
                )
            else:
                prepared = ModelPreparationDocument.model_validate_json(
                    json.dumps(operation.external_receipt), strict=True
                )
        except ValueError:
            return _Quote(None, None, None, "usage.preparation_invalid")
        sha = payload_checksum(prepared.model_dump(mode="json"))
        if (
            operation.result_digest != sha
            or (
                operation.tenant_id,
                operation.operation_id,
                operation.task_id,
                operation.request_hash,
                operation.operation_type,
                operation.target_type,
                operation.target_id,
            )
            != (
                c.scope.tenant_id,
                prepared.operation_id,
                c.owner_id,
                request.request_hash,
                "model_call",
                "employee_release",
                c.release.object_id,
            )
            or (
                prepared.tenant_id,
                prepared.task_id,
                prepared.operation_id,
                prepared.reservation_id,
                prepared.request_hash,
            )
            != (
                c.scope.tenant_id,
                c.owner_id,
                model_operation_id(request),
                request.budget_reservation_id,
                request.request_hash,
            )
        ):
            return _Quote(None, None, None, "usage.preparation_invalid")
        pins = [p for p in prepared.quote_pins if p.target == send.target]
        if len(pins) != 1:
            return _Quote(sha, None, None, "usage.quote_invalid")
        pin = pins[0]
        access = await session.get(Evidence, pin.access_evidence_id)
        price = await session.get(Evidence, pin.price_evidence_id)
        if access is None or price is None:
            return _Quote(sha, pin, None, "usage.quote_unavailable")
        try:
            access_doc: ModelAccountAccessDocument | FirstBusinessBasis
            if access.source_kind == FIRST_BUSINESS_KIND:
                if price.source_kind != REFERENCE_KIND or self._references is None:
                    return _Quote(sha, pin, None, "usage.quote_invalid")
                access_doc = await read_used_basis(session, access, request, send, pin)
            else:
                access_doc = ModelAccountAccessDocument.model_validate_json(
                    json.dumps(access.verification_details), strict=True
                )
            if price.source_kind == REFERENCE_KIND:
                if self._references is None:
                    return _Quote(sha, pin, None, "usage.quote_invalid")
                try:
                    _, reference = await self._references.read(
                        session, request, send.target, access, access_doc, pin, at=send.sent_at
                    )
                except (InvalidMutation, ResourceNotFound):
                    return _Quote(sha, pin, None, "usage.quote_invalid")
                if reference.input_tokens_upper_inclusive < request.max_input_tokens:
                    return _Quote(sha, pin, None, "usage.quote_invalid")
                return _Quote(sha, pin, reference, "usage.estimated_from_pinned_quote")
            if not isinstance(access_doc, ModelAccountAccessDocument):
                return _Quote(sha, pin, None, "usage.quote_invalid")
            quote = ModelAccountPriceDocument.model_validate_json(
                json.dumps(price.verification_details), strict=True
            )
            requested_scope = AssetScope(
                c.scope.tenant_id, c.scope.organization_id, c.scope.workspace_id
            )
            for row, kind, doc, digest, source, identifier in (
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
                    row.tenant_id != c.scope.tenant_id
                    or row.source_kind != kind
                    or row.source != source
                    or row.request_id != identifier
                    or row.schema_version != 1
                    or row.verification_status != "verified"
                    or row.service_or_model_version != send.target.model
                    or doc.target != send.target
                    or row.checksum != digest
                    or row.checksum != payload_checksum(doc.model_dump(mode="json"))
                    or row.data_time != doc.observed_at
                    or not doc.observed_at <= send.sent_at < doc.expires_at
                    or doc.expires_at < request.deadline
                    or not scope_allows(
                        requested_scope,
                        AssetScope(row.tenant_id, row.organization_id, row.workspace_id),
                    )
                ):
                    return _Quote(sha, pin, None, "usage.quote_invalid")
            if (
                quote.access_evidence_checksum != access.checksum
                or quote.input_tokens_upper_inclusive < request.max_input_tokens
            ):
                return _Quote(sha, pin, None, "usage.quote_invalid")
        except ValueError:
            return _Quote(sha, pin, None, "usage.quote_invalid")
        return _Quote(sha, pin, quote, "usage.estimated_from_pinned_quote")

    async def _document(
        self,
        session: AsyncSession,
        request: ModelCallRequest,
        receipt: ModelCallReceipt,
    ) -> tuple[ModelUsageEstimateDocument, VerifiedModelObservation]:
        # The source reader rechecks actual send, scope, collector, original accounts,
        # immutable observation and the bounded stored response bytes. No model call.
        observed = await self._observations.read_observation(session, request, receipt)
        context, c = observed.context, request.context
        observation = await session.get(Evidence, receipt.evidence_ids[0])
        if observation is None:
            raise InvalidMutation("Usage requires its actual persisted response observation")
        quote = await self._quote(session, request, observed)
        reason = quote.reason
        amount: Decimal | None = None
        usage = receipt.usage
        if context.http_status is None:
            reason = "usage.response_unavailable"
        elif usage.input_tokens is None or usage.output_tokens is None:
            reason = "usage.totals_unavailable"
        elif (
            usage.input_tokens > request.max_input_tokens
            or usage.output_tokens > request.max_output_tokens
        ):
            reason = "usage.limit_exceeded"
        elif isinstance(quote.price, ModelReferencePriceDocument) and (
            receipt.actual_model != context.send.target.model
        ):
            reason = "usage.quote_invalid"
        elif quote.price is not None:
            amount = estimate_observed_usage(
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                input_rate=quote.price.input_cny_per_million,
                output_rate=quote.price.output_cny_per_million,
            )
        document = ModelUsageEstimateDocument(
            scope=c.scope,
            task_id=c.owner_id,
            call_id=context.send.call_id,
            operation_id=model_operation_id(request),
            reservation_id=request.budget_reservation_id,
            request_hash=request.request_hash,
            attempt=receipt.attempt,
            target=context.send.target,
            actual_model=receipt.actual_model,
            send_checksum=payload_checksum(context.send.model_dump(mode="json")),
            observation_evidence_id=observation.id,
            observation_checksum=observation.checksum,
            receipt_checksum=receipt_checksum(receipt),
            preparation_checksum=quote.preparation_checksum,
            quote_pin=quote.pin,
            usage=usage,
            status="estimated" if amount is not None else "unknown",
            estimated_amount_cny=amount,
            reason_code=reason,
            collector_principal_id=observed.grant.context.principal_id,
            observed_at=context.observed_at,
        )
        return document, observed

    async def _existing(
        self, session: AsyncSession, document: ModelUsageEstimateDocument
    ) -> Evidence | None:
        c = document.scope
        details = document.model_dump(mode="json")
        digest, identity = payload_checksum(details), document.evidence_id()
        previous = await session.get(Evidence, identity)
        expected = (
            c.tenant_id,
            c.organization_id,
            c.workspace_id,
            USAGE_KIND,
            USAGE_SOURCE,
            str(identity),
            document.target.model,
            document.observed_at,
            document.observed_at,
            digest,
            "verified",
            details,
            1,
            document.collector_principal_id,
        )
        if previous is not None:
            if (
                previous.tenant_id,
                previous.organization_id,
                previous.workspace_id,
                previous.source_kind,
                previous.source,
                previous.request_id,
                previous.service_or_model_version,
                previous.data_time,
                previous.created_at,
                previous.checksum,
                previous.verification_status,
                previous.verification_details,
                previous.schema_version,
                previous.actor_id,
            ) != expected:
                raise IdempotencyConflict(
                    "Recorded usage estimate differs from its original source"
                )
        return previous

    async def read(
        self, session: AsyncSession, request: ModelCallRequest, receipt: ModelCallReceipt
    ) -> tuple[ModelUsageEstimateDocument, VerifiedModelObservation, Evidence]:
        """Recompute an existing proof without creating missing usage or budget facts."""
        document, observed = await self._document(session, request, receipt)
        row = await self._existing(session, document)
        if row is None:
            raise ModelTestCostUnavailable("Test cost requires its original recorded usage proof")
        return document, observed, row

    async def record(
        self, session: AsyncSession, request: ModelCallRequest, receipt: ModelCallReceipt
    ) -> UUID:
        document, observed = await self._document(session, request, receipt)
        previous = await self._existing(session, document)
        if previous is not None:
            return previous.id
        context, c = observed.context, request.context
        details = document.model_dump(mode="json")
        digest, identity = payload_checksum(details), document.evidence_id()
        call, _ = await bound_send(session, request, context.send.call_id, receipt.attempt)
        grant = await self._observations._grant(session, request, call)
        if grant.context != observed.grant.context or set(grant.account_ids) != set(
            observed.grant.account_ids
        ):
            raise InvalidMutation("Usage collection authority changed before recording")
        session.add(
            Evidence(
                id=identity,
                tenant_id=c.scope.tenant_id,
                organization_id=c.scope.organization_id,
                workspace_id=c.scope.workspace_id,
                source_kind=USAGE_KIND,
                source=USAGE_SOURCE,
                request_id=str(identity),
                service_or_model_version=context.send.target.model,
                data_time=context.observed_at,
                created_at=context.observed_at,
                checksum=digest,
                verification_status="verified",
                verification_details=details,
                schema_version=1,
                actor_id=grant.context.principal_id,
                correlation_id=grant.context.correlation_id,
                trace_id=grant.context.trace_id,
            )
        )
        await append_change(
            session,
            context=grant.context,
            metadata=MutationMetadata(
                action="model_call:usage_estimated",
                idempotency_key=f"model-usage:{identity}",
                request_digest=digest,
                policy_versions=grant.policy_versions,
            ),
            object_type="evidence",
            object_id=identity,
            object_version=1,
            result={
                "id": str(identity),
                "call_id": str(context.send.call_id),
                "attempt": receipt.attempt,
                "status": document.status,
                "estimated_amount_cny": details["estimated_amount_cny"],
                "actual_cost_status": "unknown",
                "reason_code": document.reason_code,
                "checksum": digest,
            },
            before=None,
            organization_id=c.scope.organization_id,
            workspace_id=c.scope.workspace_id,
        )
        return identity
