"""Require tenant-bound current account/price evidence and a real sufficient reservation."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import TypeVar

from gridcrew_application import InvalidMutation, ResourceNotFound
from gridcrew_application.model_call_identity import model_operation_id
from gridcrew_application.registry_resolution import scope_allows
from gridcrew_config.model_targets import ModelTargetInventory
from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.model_targets import (
    ModelAccountAccessDocument,
    ModelAccountPriceDocument,
    ModelTargetDescriptor,
)
from gridcrew_domain.assembly import AssetScope, payload_checksum
from gridcrew_domain.model_prices import quote_reservation
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.model_budget import BudgetGrant
from gridcrew_persistence.model_budget_models import ModelBudgetReservation
from gridcrew_persistence.models import Evidence

Doc = TypeVar("Doc", ModelAccountAccessDocument, ModelAccountPriceDocument)


class SqlModelTargetProof:
    def __init__(self, inventory: ModelTargetInventory) -> None:
        self._inventory = inventory

    async def _document(
        self,
        session: AsyncSession,
        request: ModelCallRequest,
        target: ModelTargetDescriptor,
        kind: str,
        cls: type[Doc],
    ) -> tuple[Evidence, Doc]:
        # Only server-verified evidence qualifies; the public Evidence create route is unverified.
        rows = await session.scalars(
            select(Evidence)
            .where(
                Evidence.tenant_id == request.context.scope.tenant_id,
                Evidence.source_kind == kind,
                Evidence.verification_status == "verified",
                Evidence.service_or_model_version == target.model,
                Evidence.verification_details["target"]["credential_binding_id"].astext
                == str(target.credential_binding_id),
                Evidence.verification_details["target"]["target_key"].astext == target.target_key,
            )
            .order_by(Evidence.created_at.desc(), Evidence.id)
            .limit(20)
        )
        for row in rows:
            try:
                evidence_scope = AssetScope(row.tenant_id, row.organization_id, row.workspace_id)
            except ValueError:
                continue
            if (
                row.schema_version != 1
                or row.verification_status != "verified"
                or row.tenant_id != request.context.scope.tenant_id
                or row.source_kind != kind
                or row.service_or_model_version != target.model
                or not scope_allows(
                    AssetScope(
                        request.context.scope.tenant_id,
                        request.context.scope.organization_id,
                        request.context.scope.workspace_id,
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
                or document.expires_at < request.deadline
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

    async def verify_targets(
        self, session: AsyncSession, request: ModelCallRequest, grant: BudgetGrant, stage: str
    ) -> tuple[ModelTargetDescriptor, ...]:
        inventory, policy = self._inventory, grant.model_policy_definition
        if (
            stage not in {"register", "claim", "send", "retry"}
            or policy is None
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
            or (stage == "send" and not inventory.calls_enabled)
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
        required = []
        verified = []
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
            access, _ = await self._document(
                session, request, target, "model_account_access_v1", ModelAccountAccessDocument
            )
            _, quote = await self._document(
                session, request, target, "model_account_price_v1", ModelAccountPriceDocument
            )
            if (
                quote.access_evidence_checksum != access.checksum
                or quote.input_tokens_upper_inclusive < request.max_input_tokens
            ):
                raise InvalidMutation(
                    "Account quote differs from its exact access proof or token range"
                )
            verified.append(target)
            required.append(
                quote_reservation(
                    input_tokens=request.max_input_tokens,
                    output_tokens=request.max_output_tokens,
                    attempts=policy.max_model_calls,
                    input_rate=quote.input_cny_per_million,
                    output_rate=quote.output_cny_per_million,
                )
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
            or reservation.amount < max(required)
            or reservation.amount > Decimal(policy.budgets.task) / Decimal(policy.budgets.scale)
        ):
            raise InvalidMutation(
                "Model request needs actual funds for both targets and all allowed attempts"
            )

        return tuple(verified)
