"""Require tenant-bound current account/price evidence and a real sufficient reservation."""

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import TypeVar
from uuid import UUID

from gridcrew_application import InvalidMutation, ResourceNotFound
from gridcrew_application.model_call_identity import model_operation_id
from gridcrew_application.registry_resolution import scope_allows
from gridcrew_config.model_targets import ModelTargetInventory
from gridcrew_contracts.assembly import AssetScopeContract
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.model_first_business import (
    FORMAL_ACCOUNT_BASES,
    STANDBY,
    FirstBusinessBasis,
    FormalFirstBusinessApproval,
)
from gridcrew_contracts.model_preparation import (
    EstimatedModelPreparationDocument,
    ModelTargetQuotePin,
    read_model_preparation,
)
from gridcrew_contracts.model_reference_prices import ModelReferencePriceDocument
from gridcrew_contracts.model_targets import (
    ModelAccountAccessDocument,
    ModelAccountPriceDocument,
    ModelTargetDescriptor,
)
from gridcrew_domain.assembly import AssetScope, payload_checksum
from gridcrew_domain.model_prices import quote_reservation
from pydantic import ValidationError
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.model_budget import BudgetGrant
from gridcrew_persistence.model_budget_models import ModelBudgetReservation
from gridcrew_persistence.model_first_business import request_basis
from gridcrew_persistence.model_reference_quotes import SqlModelReferenceQuotes
from gridcrew_persistence.models import ActivityOperation, Evidence

Doc = TypeVar("Doc", ModelAccountAccessDocument, ModelAccountPriceDocument)


@dataclass(frozen=True, slots=True)
class ModelFundingQuote:
    pins: tuple[ModelTargetQuotePin, ...]
    amount: Decimal
    reserve_only: frozenset[str] = frozenset()


class SqlModelTargetProof:
    def __init__(
        self,
        inventory: ModelTargetInventory,
        *,
        estimated_inputs_enabled: bool = False,
        references: SqlModelReferenceQuotes | None = None,
        formal_opening: FormalFirstBusinessApproval | None = None,
    ) -> None:
        self._inventory = inventory
        self._estimated_inputs_enabled = estimated_inputs_enabled
        self._references = references
        self._formal_opening = formal_opening

    def require_preparation_enabled(self) -> None:
        if not self._inventory.calls_enabled:
            raise InvalidMutation(
                "Model request preparation requires enabled controlled configuration"
            )

    async def _document(
        self,
        session: AsyncSession,
        request: ModelCallInputs | ModelCallRequest,
        target: ModelTargetDescriptor,
        kind: str,
        cls: type[Doc],
        *,
        identity: UUID | None = None,
    ) -> tuple[Evidence, Doc]:
        return await self.account_document(
            session,
            request.context.scope,
            target,
            kind,
            cls,
            deadline=request.deadline,
            identity=identity,
            request=request,
        )

    @staticmethod
    async def account_document(
        session: AsyncSession,
        scope: AssetScopeContract,
        target: ModelTargetDescriptor,
        kind: str,
        cls: type[Doc],
        *,
        deadline: datetime,
        identity: UUID | None = None,
        request: ModelCallInputs | ModelCallRequest | None = None,
    ) -> tuple[Evidence, Doc]:
        """Read the same proof for pre-dispatch availability; never grant a model send."""
        # Only server-verified evidence qualifies; the public Evidence create route is unverified.
        query = select(Evidence).where(
            Evidence.tenant_id == scope.tenant_id,
            or_(
                Evidence.organization_id.is_(None),
                Evidence.organization_id == scope.organization_id,
            ),
            or_(
                Evidence.workspace_id.is_(None),
                Evidence.workspace_id == scope.workspace_id,
            ),
            Evidence.source_kind == kind,
            Evidence.verification_status == "verified",
            Evidence.service_or_model_version == target.model,
            Evidence.verification_details["target"]["credential_binding_id"].astext
            == str(target.credential_binding_id),
            Evidence.verification_details["target"]["target_key"].astext == target.target_key,
        )
        # An original pin must remain addressable even after many newer observations.
        if identity is not None:
            query = query.where(Evidence.id == identity)
        else:
            query = query.order_by(Evidence.created_at.desc(), Evidence.id).limit(20)
        rows = await session.scalars(query)
        for row in rows:
            formal_base_id = FORMAL_ACCOUNT_BASES.get(row.id)
            if formal_base_id is not None:
                if request is None or request.context.purpose != "formal":
                    continue
                original = await session.get(Evidence, formal_base_id)
                if original is None:
                    continue
                opening = FirstBusinessBasis.model_validate(original.verification_details)
                if (
                    not isinstance(opening.approval, FormalFirstBusinessApproval)
                    or opening.target != target
                    or opening.approval.scope != scope
                    or opening.approval.executor_id != request.context.actor_principal_id
                ):
                    continue
            if identity is not None and row.id != identity:
                continue
            try:
                evidence_scope = AssetScope(row.tenant_id, row.organization_id, row.workspace_id)
            except ValueError:
                continue
            if (
                row.schema_version != 1
                or row.verification_status != "verified"
                or row.tenant_id != scope.tenant_id
                or row.source_kind != kind
                or row.service_or_model_version != target.model
                or not scope_allows(
                    AssetScope(
                        scope.tenant_id,
                        scope.organization_id,
                        scope.workspace_id,
                    ),
                    evidence_scope,
                )
            ):
                continue
            try:
                document = cls.model_validate(row.verification_details)
            except ValidationError:
                continue
            now = datetime.now(UTC)
            if (
                document.target != target
                or row.checksum != payload_checksum(document.model_dump(mode="json"))
                or document.observed_at > now
                or document.expires_at < deadline
                or row.data_time != document.observed_at
            ):
                continue
            expected_request = (
                document.provider_request_id
                if isinstance(document, ModelAccountAccessDocument)
                else document.quote_id
            )
            expected_source = (
                target.base_url
                if isinstance(document, ModelAccountAccessDocument)
                else "gridcrew.server.model-account-price-mapping.v1"
            )
            if row.request_id == expected_request and row.source == expected_source:
                return row, document
        raise ResourceNotFound(
            "Current verified account/model or price mapping evidence is unavailable"
        )

    async def quote(
        self,
        session: AsyncSession,
        request: ModelCallInputs | ModelCallRequest,
        grant: BudgetGrant,
        *,
        pins: tuple[ModelTargetQuotePin, ...] | None = None,
    ) -> ModelFundingQuote:
        inventory, policy = self._inventory, grant.model_policy_definition
        if (
            policy is None
            or inventory.tenant_id != request.context.scope.tenant_id
            or inventory.tenant_id != grant.context.tenant_id
            or (grant.context.principal_id, grant.organization_id, grant.workspace_id)
            != (
                request.context.actor_principal_id,
                request.context.scope.organization_id,
                request.context.scope.workspace_id,
            )
            or datetime.now(UTC) >= request.deadline
            or grant.model_policy_reference != request.policy
            or not inventory.authorized_configuration
            or request.max_input_tokens > policy.max_input_tokens
            or request.max_output_tokens > policy.max_output_tokens
        ):
            raise InvalidMutation(
                "Model targets need current scoped configuration, policy and permission"
            )
        if len(grant.allowed_model_targets) != 2 or set(grant.allowed_model_targets) != {
            policy.primary_target,
            policy.fallback_target,
        }:
            raise InvalidMutation(
                "Model target allowance differs from the fixed primary and fallback"
            )
        if policy.uses_observed_usage and self._estimated_inputs_enabled is not True:
            raise InvalidMutation("Observed usage policy is disabled in this deployment")
        required = []
        verified = []
        reserve_only = set()
        for key, price_version in (
            (policy.primary_target, policy.primary_price_version),
            (policy.fallback_target, policy.fallback_price_version),
        ):
            try:
                target = ModelTargetDescriptor.model_validate(inventory.descriptor_data(key))
            except (ValueError, ValidationError):
                raise InvalidMutation(
                    "Approved model target or credential reference is unavailable"
                ) from None
            if target.price_version != price_version:
                raise InvalidMutation("Configured price reference differs from the fixed policy")
            pin = next((p for p in pins or () if p.target == target), None)
            if pins is not None and pin is None:
                raise InvalidMutation(
                    "Pinned account target differs from its current exact snapshot"
                )
            access_id = pin.access_evidence_id if pin else None
            access_doc: ModelAccountAccessDocument | FirstBusinessBasis
            try:
                access, access_doc = await self._document(
                    session,
                    request,
                    target,
                    "model_account_access_v1",
                    ModelAccountAccessDocument,
                    identity=access_id,
                )
            except ResourceNotFound:
                if not policy.uses_observed_usage or self._references is None:
                    raise
                access, access_doc = await request_basis(
                    session,
                    request,
                    target,
                    access_id,
                    formal=self._formal_opening,
                    context=grant.context,
                )
                if target.target_key == STANDBY:
                    reserve_only.add(key)
            if (
                self._formal_opening is not None
                and request.context.purpose == "formal"
                and request.context.scope == self._formal_opening.scope
                and key == STANDBY
            ):
                reserve_only.add(key)
            reference = None
            if self._references is not None and policy.uses_observed_usage:
                reference = await self._references.resolve(
                    session, request, target, access, access_doc, pin
                )
            quote: ModelAccountPriceDocument | ModelReferencePriceDocument
            if reference is not None:
                price, quote = reference
            else:
                price, quote = await self._document(
                    session,
                    request,
                    target,
                    "model_account_price_v1",
                    ModelAccountPriceDocument,
                    identity=pin.price_evidence_id if pin else None,
                )
            if (
                quote.access_evidence_checksum != access.checksum
                or quote.input_tokens_upper_inclusive < request.max_input_tokens
            ):
                raise InvalidMutation(
                    "Account quote differs from its exact access proof or token range"
                )
            actual_pin = ModelTargetQuotePin(
                target=target,
                access_evidence_id=access.id,
                access_evidence_checksum=access.checksum,
                price_evidence_id=price.id,
                price_evidence_checksum=price.checksum,
            )
            if pin is not None and actual_pin != pin:
                raise InvalidMutation("Pinned account or price Evidence changed")
            verified.append(actual_pin)
            required.append(
                quote_reservation(
                    input_tokens=request.max_input_tokens,
                    output_tokens=request.max_output_tokens,
                    attempts=policy.max_model_calls,
                    input_rate=quote.input_cny_per_million,
                    output_rate=quote.output_cny_per_million,
                )
            )
        return ModelFundingQuote(tuple(verified), max(required), frozenset(reserve_only))

    async def verify_targets(
        self, session: AsyncSession, request: ModelCallRequest, grant: BudgetGrant, stage: str
    ) -> tuple[ModelTargetDescriptor, ...]:
        if stage not in {"register", "claim", "send", "retry"}:
            raise InvalidMutation("Unknown model target verification stage")
        inventory, policy = self._inventory, grant.model_policy_definition
        if policy is None or (stage == "send" and not inventory.calls_enabled):
            raise InvalidMutation("Actual model send must be explicitly enabled")
        operation = await session.get(
            ActivityOperation, (request.context.scope.tenant_id, model_operation_id(request))
        )
        prepared = None
        if operation is not None and operation.external_receipt is not None:
            try:
                prepared = read_model_preparation(
                    operation.external_receipt,
                    estimated_inputs_enabled=self._estimated_inputs_enabled,
                )
            except ValueError:
                raise InvalidMutation(
                    "Pinned model preparation profile is invalid or disabled"
                ) from None
            if operation.result_digest != payload_checksum(prepared.model_dump(mode="json")) or (
                prepared.tenant_id,
                prepared.task_id,
                prepared.operation_id,
                prepared.request_hash,
                prepared.reservation_id,
            ) != (
                request.context.scope.tenant_id,
                request.context.owner_id,
                model_operation_id(request),
                request.request_hash,
                request.budget_reservation_id,
            ):
                raise InvalidMutation("Model preparation differs from its exact funded request")
            if (
                isinstance(prepared, EstimatedModelPreparationDocument)
                != policy.uses_observed_usage
            ):
                raise InvalidMutation("Model preparation mode differs from its fixed policy")
        if stage == "send" and prepared is None:
            raise InvalidMutation("Actual model send requires its original pinned preparation")
        quote = await self.quote(
            session, request, grant, pins=prepared.quote_pins if prepared else None
        )
        reservation = await session.scalar(
            select(ModelBudgetReservation).where(
                ModelBudgetReservation.tenant_id == inventory.tenant_id,
                ModelBudgetReservation.id == request.budget_reservation_id,
            )
        )
        if (
            reservation is None
            or reservation.tenant_id != inventory.tenant_id
            or reservation.id != request.budget_reservation_id
            or reservation.operation_id != model_operation_id(request)
            or reservation.request_hash != request.request_hash
            or reservation.state not in {"held", "pending"}
            or reservation.amount < quote.amount
            or (prepared is not None and prepared.amount_cny != reservation.amount)
            or reservation.amount > Decimal(policy.budgets.task) / Decimal(policy.budgets.scale)
        ):
            raise InvalidMutation(
                "Model request needs actual funds for both targets and all allowed attempts"
            )

        return tuple(
            pin.target for pin in quote.pins if pin.target.target_key not in quote.reserve_only
        )
