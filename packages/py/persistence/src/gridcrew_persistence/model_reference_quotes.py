"""Default-disabled scoped public prices; never confirmed account quotes or charges."""

from datetime import UTC, datetime
from typing import Protocol
from uuid import NAMESPACE_URL, UUID, uuid5

from gridcrew_application import (
    AuthorizationSubject,
    IdempotencyConflict,
    InvalidMutation,
    ResourceNotFound,
)
from gridcrew_application.platform import MutationMetadata
from gridcrew_application.policy import AuthorizationService
from gridcrew_application.registry_resolution import scope_allows
from gridcrew_contracts.assembly import AssetScopeContract
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.model_first_business import FirstBusinessBasis
from gridcrew_contracts.model_preparation import ModelTargetQuotePin
from gridcrew_contracts.model_reference_prices import (
    ModelReferencePriceDocument,
    reference_snapshot_for_target,
)
from gridcrew_contracts.model_targets import ModelAccountAccessDocument, ModelTargetDescriptor
from gridcrew_domain.assembly import AssetScope, payload_checksum
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.change_log import append_change
from gridcrew_persistence.model_first_business import validate_basis, validate_request
from gridcrew_persistence.model_observations import model_collector_context
from gridcrew_persistence.models import Evidence

SOURCE = "gridcrew.model.public-reference-price.v1"
KIND = "model_public_reference_price_v1"
NAMESPACE = uuid5(NAMESPACE_URL, SOURCE)


def reference_quote_identity(
    scope: AssetScopeContract, target: ModelTargetDescriptor, access_checksum: str
) -> UUID:
    """Pure identity shared with independent historical readers; no collector or writes."""
    return uuid5(
        NAMESPACE,
        payload_checksum(
            {
                "scope": scope.model_dump(mode="json"),
                "target": target.model_dump(mode="json"),
                "access_checksum": access_checksum,
                "snapshot_checksum": reference_snapshot_for_target(target),
            }
        ),
    )


class PublicPriceCatalog(Protocol):
    def quote(
        self,
        target: ModelTargetDescriptor,
        access_checksum: str,
        bound_at: datetime,
        expires_at: datetime,
    ) -> ModelReferencePriceDocument: ...


class SqlModelReferenceQuotes:
    def __init__(
        self,
        authorization: AuthorizationService,
        collector: AuthorizationSubject,
        catalog: PublicPriceCatalog,
        *,
        enabled: bool = False,
    ) -> None:
        self._authorization, self._collector, self._catalog = authorization, collector, catalog
        self._enabled = enabled

    def _require(self) -> None:
        if self._enabled is not True:
            raise InvalidMutation("Public reference model pricing is disabled")

    def _identity(
        self,
        request: ModelCallInputs | ModelCallRequest,
        target: ModelTargetDescriptor,
        access: Evidence,
    ) -> UUID:
        return reference_quote_identity(request.context.scope, target, access.checksum)

    def _access(
        self,
        request: ModelCallInputs | ModelCallRequest,
        target: ModelTargetDescriptor,
        access: Evidence,
        doc: ModelAccountAccessDocument | FirstBusinessBasis,
        at: datetime,
    ) -> None:
        scope = request.context.scope
        if isinstance(doc, FirstBusinessBasis):
            try:
                validate_request(doc, request)
                validate_basis(access, doc, scope, target, at, request.deadline)
            except ValueError:
                raise InvalidMutation("Public price differs from the deployment basis") from None
            return
        if (
            access.tenant_id != scope.tenant_id
            or access.source_kind != "model_account_access_v1"
            or access.source != target.base_url
            or access.request_id != doc.provider_request_id
            or access.schema_version != 1
            or access.verification_status != "verified"
            or access.service_or_model_version != target.model
            or doc.target != target
            or access.checksum != payload_checksum(doc.model_dump(mode="json"))
            or access.data_time != doc.observed_at
            or not doc.observed_at <= at < doc.expires_at
            or doc.expires_at < request.deadline
            or not scope_allows(
                AssetScope(scope.tenant_id, scope.organization_id, scope.workspace_id),
                AssetScope(access.tenant_id, access.organization_id, access.workspace_id),
            )
        ):
            raise InvalidMutation(
                "Public price binding requires its original verified account access"
            )

    async def read(
        self,
        session: AsyncSession,
        request: ModelCallInputs | ModelCallRequest,
        target: ModelTargetDescriptor,
        access: Evidence,
        access_doc: ModelAccountAccessDocument | FirstBusinessBasis,
        pin: ModelTargetQuotePin,
        *,
        at: datetime,
    ) -> tuple[Evidence, ModelReferencePriceDocument]:
        self._require()
        await model_collector_context(session, self._authorization, self._collector, request)
        self._access(request, target, access, access_doc, at)
        identity = self._identity(request, target, access)
        row = await session.get(Evidence, pin.price_evidence_id)
        if row is None:
            raise ResourceNotFound("Original public reference price binding is unavailable")
        try:
            doc = ModelReferencePriceDocument.model_validate(row.verification_details)
            expected = self._catalog.quote(
                target, access.checksum, doc.bound_at, access_doc.expires_at
            )
        except ValueError:
            raise InvalidMutation("Public reference price binding is invalid") from None
        scope = request.context.scope
        if (
            pin.target != target
            or pin.access_evidence_id != access.id
            or pin.access_evidence_checksum != access.checksum
            or row.id != identity
            or row.checksum != pin.price_evidence_checksum
            or doc != expected
            or (row.tenant_id, row.organization_id, row.workspace_id)
            != (scope.tenant_id, scope.organization_id, scope.workspace_id)
            or row.source_kind != KIND
            or row.source != SOURCE
            or row.request_id != str(identity)
            or row.schema_version != 1
            or row.verification_status != "verified"
            or row.service_or_model_version != target.model
            or row.data_time != doc.bound_at
            or row.checksum != payload_checksum(doc.model_dump(mode="json"))
            or not doc.bound_at <= at < doc.expires_at
            or doc.expires_at < request.deadline
        ):
            raise InvalidMutation("Public price binding differs from its fixed original")
        return row, doc

    async def resolve(
        self,
        session: AsyncSession,
        request: ModelCallInputs | ModelCallRequest,
        target: ModelTargetDescriptor,
        access: Evidence,
        access_doc: ModelAccountAccessDocument | FirstBusinessBasis,
        pin: ModelTargetQuotePin | None,
    ) -> tuple[Evidence, ModelReferencePriceDocument] | None:
        self._require()
        if pin is not None:
            previous = await session.get(Evidence, pin.price_evidence_id)
            if previous is not None and previous.source_kind == "model_account_price_v1":
                return None  # Preserve old confirmed-account pins and their original reader.
            return await self.read(
                session, request, target, access, access_doc, pin, at=datetime.now(UTC)
            )
        context, task, versions = await model_collector_context(
            session, self._authorization, self._collector, request
        )
        now = datetime.now(UTC)
        self._access(request, target, access, access_doc, now)
        identity = self._identity(request, target, access)
        previous = await session.get(Evidence, identity)
        if previous is None:
            doc = self._catalog.quote(target, access.checksum, now, access_doc.expires_at)
            details = doc.model_dump(mode="json")
            row = Evidence(
                id=identity,
                tenant_id=task.tenant_id,
                organization_id=task.organization_id,
                workspace_id=task.workspace_id,
                source_kind=KIND,
                source=SOURCE,
                request_id=str(identity),
                service_or_model_version=target.model,
                data_time=doc.bound_at,
                created_at=doc.bound_at,
                checksum=payload_checksum(details),
                verification_status="verified",
                verification_details=details,
                schema_version=1,
                actor_id=context.principal_id,
                correlation_id=context.correlation_id,
                trace_id=context.trace_id,
            )
            session.add(row)
            await append_change(
                session,
                context=context,
                metadata=MutationMetadata(
                    action="model_call:reference_quote_bound",
                    idempotency_key=f"model-reference-price:{identity}",
                    request_digest=row.checksum,
                    policy_versions=versions,
                ),
                object_type="evidence",
                object_id=identity,
                object_version=1,
                before=None,
                organization_id=task.organization_id,
                workspace_id=task.workspace_id,
                result={
                    "id": str(identity),
                    "snapshot_checksum": doc.snapshot_checksum,
                    "status": "public_reference_only",
                },
            )
            await session.flush()
        else:
            row = previous
        actual_pin = ModelTargetQuotePin(
            target=target,
            access_evidence_id=access.id,
            access_evidence_checksum=access.checksum,
            price_evidence_id=identity,
            price_evidence_checksum=row.checksum,
        )
        try:
            return await self.read(session, request, target, access, access_doc, actual_pin, at=now)
        except InvalidMutation:
            if previous is not None:
                raise IdempotencyConflict(
                    "Original public reference price binding differs"
                ) from None
            raise
