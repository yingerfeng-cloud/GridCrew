"""Private transport Evidence producer and receipt proof; neither sends nor settles models."""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID, uuid5

from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationSubject,
    IdempotencyConflict,
    InvalidMutation,
    ResourceAttributes,
    ResourceNotFound,
    ResourceScope,
)
from gridcrew_application.artifacts import StoredObjectMetadata
from gridcrew_application.model_call_identity import model_operation_id
from gridcrew_application.model_invocation import ModelObservationConflict
from gridcrew_application.model_retry_hints import model_retry_not_before
from gridcrew_application.platform import MutationMetadata
from gridcrew_application.policy import Action, AuthorizationService
from gridcrew_contracts.gateways import (
    CallCost,
    ModelCallInputs,
    ModelCallReceipt,
    ModelCallRequest,
)
from gridcrew_contracts.model_observations import (
    ModelObservationDocument,
    ModelObservationDocumentV2,
    ModelSendSnapshot,
    ModelWireContext,
    TransportObservationDocument,
)
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.change_log import append_change
from gridcrew_persistence.model_budget import BudgetGrant
from gridcrew_persistence.model_budget_models import (
    ModelBudgetAccount,
    ModelBudgetReservation,
    ModelBudgetReservationAccount,
)
from gridcrew_persistence.model_call_models import (
    ModelCall,
    ModelCallAttempt,
    ModelCallSendBinding,
    ModelCallStoredReceipt,
)
from gridcrew_persistence.model_calls import _request
from gridcrew_persistence.model_observation_documents import (
    KIND as KIND,
)
from gridcrew_persistence.model_observation_documents import (
    NAMESPACE as NAMESPACE,
)
from gridcrew_persistence.model_observation_documents import (
    SOURCE as SOURCE,
)
from gridcrew_persistence.model_observation_documents import (
    observation_document,
    read_model_bytes,
    read_observation_bytes,
    verify_observation_document,
)
from gridcrew_persistence.model_observation_documents import (
    receipt_checksum as receipt_checksum,
)
from gridcrew_persistence.model_observation_documents import (
    request_id_checksum as request_id_checksum,
)
from gridcrew_persistence.model_read_locks import shared_model_read_lock
from gridcrew_persistence.models import Evidence, Task

Normalizer = Callable[[ModelWireContext, bytes], ModelCallReceipt]


class ObservationBlobs(Protocol):
    def put_bytes(
        self, key: str, payload: bytes, *, media_type: str, checksum: str | None = None
    ) -> None: ...
    def head(self, key: str) -> StoredObjectMetadata: ...
    def get_bytes_bounded(self, key: str, max_bytes: int) -> bytes: ...


class ModelUsageRecorder(Protocol):
    async def record(
        self,
        session: AsyncSession,
        request: ModelCallRequest,
        receipt: ModelCallReceipt,
    ) -> UUID: ...


@dataclass(frozen=True, slots=True)
class VerifiedModelObservation:
    """Private verified read result; no semantic, execution or billing approval."""

    grant: BudgetGrant = field(repr=False)
    context: ModelWireContext = field(repr=False)
    body: bytes = field(repr=False)


async def model_collector_context(
    session: AsyncSession,
    authorization: AuthorizationService,
    subject: AuthorizationSubject,
    request: ModelCallInputs | ModelCallRequest,
) -> tuple[ActorContext, Task, tuple[str, ...]]:
    """Current exact Task scope for an independent internal Evidence collector."""
    if (
        subject.actor_type != ActorType.SERVICE
        or subject.authentication_method != AuthenticationMethod.TRUSTED_SYSTEM
        or subject.tenant_id != request.context.scope.tenant_id
        or subject.principal_id == request.context.actor_principal_id
    ):
        raise AuthorizationDenied("Model capture needs an independent scoped service collector")
    task = await session.scalar(
        select(Task).where(Task.tenant_id == subject.tenant_id, Task.id == request.context.owner_id)
    )
    if task is None or (task.organization_id, task.workspace_id, task.employee_release_id) != (
        request.context.scope.organization_id,
        request.context.scope.workspace_id,
        request.context.release.object_id,
    ):
        raise InvalidMutation("Capture Task differs from original scope or Release")
    context = None
    versions: set[str] = set()
    for action in (Action.EVIDENCE_CREATE, Action.EXECUTION_READ):
        context, decision = await authorization.authorize(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                action.value,
                "evidence" if action is Action.EVIDENCE_CREATE else "workflow_execution",
                None if action is Action.EVIDENCE_CREATE else task.id,
                ResourceScope(task.tenant_id, task.organization_id, task.workspace_id),
            ),
            resource=ResourceAttributes(
                owner_principal_id=subject.principal_id
                if action is Action.EVIDENCE_CREATE
                else task.owner_principal_id,
            ),
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if (
            context is None
            or not decision.allowed
            or context.actor_type != ActorType.SERVICE
            or (context.tenant_id, context.principal_id)
            != (subject.tenant_id, subject.principal_id)
        ):
            raise AuthorizationDenied("Current model collector permission is unavailable")
        versions.update(decision.policy_versions)
    assert context is not None
    return replace(context, policy_versions=tuple(sorted(versions))), task, tuple(sorted(versions))


async def bound_send(
    session: AsyncSession,
    request: ModelCallRequest,
    call_id: UUID,
    number: int,
    *,
    lock_call: bool = True,
) -> tuple[ModelCall, ModelSendSnapshot]:
    tenant = request.context.scope.tenant_id
    query = select(ModelCall).where(ModelCall.tenant_id == tenant, ModelCall.id == call_id)
    call = await session.scalar(
        query.with_for_update(read=shared_model_read_lock(session)) if lock_call else query
    )
    if (
        call is None
        or _request(call) != request
        or call.operation_id != model_operation_id(request)
    ):
        raise ResourceNotFound("Original model request is unavailable")
    attempt = await session.get(ModelCallAttempt, (tenant, call_id, number))
    binding = await session.get(ModelCallSendBinding, (tenant, call_id, number))
    if attempt is None or binding is None:
        raise ResourceNotFound("Exact model send binding is unavailable")
    try:
        snapshot = ModelSendSnapshot.model_validate(binding.snapshot)
    except ValueError:
        raise InvalidMutation("Stored model send binding is invalid") from None
    if (
        (binding.tenant_id, binding.call_id, binding.attempt_number) != (tenant, call_id, number)
        or (attempt.tenant_id, attempt.call_id, attempt.number) != (tenant, call_id, number)
        or snapshot.tenant_id != tenant
        or snapshot.call_id != call_id
        or snapshot.attempt != number
        or snapshot.fence != attempt.fence
        or snapshot.request_hash != request.request_hash
        or snapshot.target.target_key != attempt.target_key
        or snapshot.sent_at != attempt.sent_at
        or attempt.state not in {"sending", "unknown", "received"}
        or attempt.owner_principal_id != request.context.actor_principal_id
        or payload_checksum(snapshot.model_dump(mode="json")) != binding.checksum
    ):
        raise InvalidMutation("Original model send identity differs")
    return call, snapshot


class SqlModelTransportObservations:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        authorization: AuthorizationService,
        collector: AuthorizationSubject,
        blobs: ObservationBlobs,
        normalizer: Normalizer,
        *,
        environment: str,
        usage_factory: Callable[[SqlModelTransportObservations], ModelUsageRecorder] | None = None,
        rejection_classifier: Callable[[ModelWireContext, bytes], bool] | None = None,
    ) -> None:
        if environment not in {"local", "test", "development", "staging", "production"}:
            raise ValueError("explicit_observation_storage_environment_required")
        self._sessions, self._authorization, self._collector = sessions, authorization, collector
        self._blobs, self._normalize, self._environment = blobs, normalizer, environment
        self._usage = usage_factory(self) if usage_factory is not None else None
        self._rejection_classifier = rejection_classifier

    def _key(self, send: ModelSendSnapshot, checksum: str) -> str:
        return (
            f"{self._environment}/tenants/{send.tenant_id}/model-observations/"
            f"{send.call_id}/{send.attempt}/{checksum}.bin"
        )

    async def _grant(
        self, session: AsyncSession, request: ModelCallRequest, call: ModelCall
    ) -> BudgetGrant:
        context, task, versions = await model_collector_context(
            session, self._authorization, self._collector, request
        )
        subject = self._collector
        reservation = await session.scalar(
            select(ModelBudgetReservation).where(
                ModelBudgetReservation.tenant_id == subject.tenant_id,
                ModelBudgetReservation.id == request.budget_reservation_id,
            )
        )
        if (
            reservation is None
            or reservation.operation_id != call.operation_id
            or reservation.request_hash != request.request_hash
            or reservation.sent_at is None
        ):
            raise InvalidMutation("Observed send has no original funded reservation")
        accounts = tuple(
            await session.scalars(
                select(ModelBudgetAccount)
                .join(
                    ModelBudgetReservationAccount,
                    (ModelBudgetReservationAccount.tenant_id == ModelBudgetAccount.tenant_id)
                    & (ModelBudgetReservationAccount.account_id == ModelBudgetAccount.id),
                )
                .where(
                    ModelBudgetReservationAccount.tenant_id == subject.tenant_id,
                    ModelBudgetReservationAccount.reservation_id == reservation.id,
                )
                .order_by(ModelBudgetAccount.kind)
            )
        )
        if (
            len(accounts) != 4
            or len({a.id for a in accounts}) != 4
            or {a.kind for a in accounts} != {"total", "daily", "round", "task"}
            or any(
                a.tenant_id != subject.tenant_id or a.profile_key != "m3-acceptance-v1"
                for a in accounts
            )
        ):
            raise InvalidMutation("Observation requires all four original budget dimensions")
        assert context is not None
        context = replace(context, policy_versions=tuple(sorted(versions)))
        return BudgetGrant(
            context,
            tuple(a.id for a in accounts),
            task.organization_id,
            task.workspace_id,
            context.policy_versions,
        )

    async def _bytes(self, key: str, checksum: str, size: int) -> bytes:
        return await read_model_bytes(self._blobs, key, checksum, size)

    async def record(self, context: ModelWireContext, body: bytes) -> ModelCallReceipt:
        """Private adapter input; persist captured bytes before returning an observed receipt."""
        try:
            context = ModelWireContext.model_validate(context.model_dump())
        except ValueError:
            raise InvalidMutation("Invalid actual transport observation") from None
        if (
            not isinstance(body, bytes)
            or len(body) > 262144
            or context.observed_at > datetime.now(UTC)
        ):
            raise InvalidMutation("Observation requires bounded actual bytes and elapsed time")
        # Parse before any write. This normalizer must never apply or execute candidate text.
        receipt = self._normalize(context, body)
        if (
            (
                receipt.call_key,
                receipt.request_hash,
                receipt.attempt,
                receipt.provider_key,
                receipt.requested_target,
                receipt.sent_at,
                receipt.received_at,
            )
            != (
                context.request.call_key,
                context.request.request_hash,
                context.send.attempt,
                context.send.target.provider_profile,
                context.send.target.target_key,
                context.send.sent_at,
                context.received_at,
            )
            or receipt.outcome != ("unknown" if context.http_status is None else "failed")
            or receipt.cost != CallCost(status="unknown")
            or receipt.cancelled_late
            or receipt.validated_contract is not None
            or receipt.response is not None
            or receipt.schema_validation != "not_checked"
            or receipt.evidence_ids
        ):
            raise InvalidMutation(
                "Transport observation cannot certify execution, semantic validation or charges"
            )
        checksum = hashlib.sha256(body).hexdigest()
        key = self._key(context.send, checksum)
        doc: TransportObservationDocument = ModelObservationDocument(
            tenant_id=context.send.tenant_id,
            call_id=context.send.call_id,
            attempt=context.send.attempt,
            send_checksum=payload_checksum(context.send.model_dump(mode="json")),
            request_hash=context.request.request_hash,
            observed_at=context.observed_at,
            http_status=context.http_status,
            received_at=context.received_at,
            transport_error=context.transport_error,
            provider_request_id_checksum=request_id_checksum(receipt.provider_request_id),
            body_checksum=checksum,
            body_bytes=len(body),
            object_key=key,
            receipt_checksum=receipt_checksum(receipt),
        )
        if context.retry_hint is not None:
            doc = ModelObservationDocumentV2(
                **doc.model_dump(exclude={"profile"}), retry_hint=context.retry_hint
            )
        details = doc.model_dump(mode="json")
        digest = payload_checksum(details)
        identity = uuid5(NAMESPACE, digest)
        async with self._sessions() as session, session.begin():
            call, send = await bound_send(
                session, context.request, context.send.call_id, context.send.attempt
            )
            if send != context.send:
                raise InvalidMutation("Observation differs from its actual sent target")
            grant = await self._grant(session, context.request, call)
            # Same-object writes are content addressed. A crash can leave an unreferenced object,
            # never a receipt claiming that missing/unverified bytes were successfully persisted.
            await asyncio.to_thread(
                self._blobs.put_bytes,
                key,
                body,
                media_type="application/octet-stream",
                checksum=checksum,
            )
            await self._bytes(key, checksum, len(body))
            existing = await session.get(Evidence, identity)
            if existing is not None:
                if (
                    existing.tenant_id != send.tenant_id
                    or existing.checksum != digest
                    or existing.verification_details != details
                    or existing.source_kind != KIND
                    or existing.source != SOURCE
                    or existing.verification_status != "verified"
                ):
                    raise IdempotencyConflict(
                        "Model observation identity already has different facts"
                    )
            else:
                session.add(
                    Evidence(
                        id=identity,
                        tenant_id=send.tenant_id,
                        organization_id=grant.organization_id,
                        workspace_id=grant.workspace_id,
                        source_kind=KIND,
                        source=SOURCE,
                        request_id=str(identity),
                        service_or_model_version=send.target.model,
                        data_time=context.observed_at,
                        checksum=digest,
                        verification_status="verified",
                        verification_details=details,
                        schema_version=2 if isinstance(doc, ModelObservationDocumentV2) else 1,
                        actor_id=grant.context.principal_id,
                        correlation_id=grant.context.correlation_id,
                        trace_id=grant.context.trace_id,
                    )
                )
                await append_change(
                    session,
                    context=grant.context,
                    metadata=MutationMetadata(
                        action="model_call:transport_observed",
                        idempotency_key=f"model-observation:{identity}",
                        request_digest=digest,
                        policy_versions=grant.policy_versions,
                    ),
                    object_type="evidence",
                    object_id=identity,
                    object_version=1,
                    result={
                        "id": str(identity),
                        "call_id": str(send.call_id),
                        "attempt": send.attempt,
                        "checksum": digest,
                    },
                    before=None,
                    organization_id=grant.organization_id,
                    workspace_id=grant.workspace_id,
                )
            if self._usage is not None:
                await session.flush()
                await self._usage.record(
                    session,
                    context.request,
                    receipt.model_copy(update={"evidence_ids": (identity,)}),
                )
        return receipt.model_copy(update={"evidence_ids": (identity,)})

    async def verify_observation(
        self, session: AsyncSession, request: ModelCallRequest, receipt: ModelCallReceipt
    ) -> BudgetGrant:
        return (await self.read_observation(session, request, receipt)).grant

    async def is_unaccepted(
        self, session: AsyncSession, request: ModelCallRequest, receipt: ModelCallReceipt
    ) -> bool:
        """Re-read original send/bytes; caller-supplied error fields are never proof."""
        not_before = await self.rejection_not_before(session, request, receipt)
        return not_before is not None and not_before <= datetime.now(UTC)

    async def rejection_not_before(
        self, session: AsyncSession, request: ModelCallRequest, receipt: ModelCallReceipt
    ) -> datetime | None:
        """Return a verified wait fact; do not claim, send or hold a timer in SQL."""
        verified = await self.read_observation(session, request, receipt)
        if not self._unaccepted_receipt(receipt, verified):
            return None
        verified = await self.read_consistent_observation(session, request, receipt)
        return model_retry_not_before(verified.context)

    def _unaccepted_receipt(
        self, receipt: ModelCallReceipt, verified: VerifiedModelObservation
    ) -> bool:
        return (
            receipt.outcome == "failed"
            and receipt.error is not None
            and receipt.error.category == "transient_dependency"
            and self._rejection_classifier is not None
            and self._rejection_classifier(verified.context, verified.body) is True
        )

    async def verify_retry(
        self, session: AsyncSession, request: ModelCallRequest, receipt: ModelCallReceipt
    ) -> None:
        original = await self.read_observation(session, request, receipt)
        if not self._unaccepted_receipt(receipt, original):
            raise InvalidMutation("Failover requires a verified unaccepted original request")
        not_before = model_retry_not_before(original.context)
        if not_before is None or not_before > datetime.now(UTC):
            raise InvalidMutation("Failover requires the original provider wait to have elapsed")
        await self.verify_consistent_receipts(session, request, receipt)

    async def verify_consistent_receipts(
        self, session: AsyncSession, request: ModelCallRequest, receipt: ModelCallReceipt
    ) -> None:
        await self.read_consistent_observation(session, request, receipt)

    async def read_consistent_observation(
        self, session: AsyncSession, request: ModelCallRequest, receipt: ModelCallReceipt
    ) -> VerifiedModelObservation:
        """Read current original bytes and check all committed receipts in one operation.

        Return this operation's verified observation so callers need not read it
        separately before checking consistency. Nothing is cached between reads.
        """
        original = await self.read_observation(session, request, receipt)
        rows = tuple(
            await session.scalars(
                select(ModelCallStoredReceipt)
                .where(
                    ModelCallStoredReceipt.tenant_id == original.context.send.tenant_id,
                    ModelCallStoredReceipt.call_id == original.context.send.call_id,
                    ModelCallStoredReceipt.attempt_number == receipt.attempt,
                )
                .order_by(ModelCallStoredReceipt.created_at, ModelCallStoredReceipt.id)
                .limit(3)
            )
        )
        if not 1 <= len(rows) <= 2:
            raise InvalidMutation("Failover needs bounded unambiguous original receipts")
        found = False
        for row in rows:
            other = ModelCallReceipt.model_validate(row.body)
            if (
                (row.tenant_id, row.call_id, row.attempt_number)
                != (
                    original.context.send.tenant_id,
                    original.context.send.call_id,
                    receipt.attempt,
                )
                or row.checksum != payload_checksum(other.model_dump(mode="json"))
                or receipt_checksum(other) != receipt_checksum(receipt)
            ):
                raise ModelObservationConflict("Conflicting stored response blocks failover")
            if other != receipt:
                verified = await self.read_observation(session, request, other)
                if (
                    verified.body != original.body
                    or verified.context.retry_hint != original.context.retry_hint
                ):
                    raise ModelObservationConflict(
                        "Conflicting original response or wait facts block failover"
                    )
            found = found or other == receipt
        if not found:
            raise InvalidMutation("Failover receipt has not been committed")
        return original

    async def read_observation(
        self, session: AsyncSession, request: ModelCallRequest, receipt: ModelCallReceipt
    ) -> VerifiedModelObservation:
        return await self._read_observation(session, request, receipt, lock_call=True)

    async def read_usage_observation(
        self, session: AsyncSession, request: ModelCallRequest, receipt: ModelCallReceipt
    ) -> tuple[VerifiedModelObservation, bool]:
        # The Task usage guard already holds its Task lock. Do not lock other calls
        # while the caller holds a current-call lock: that would invert lock order.
        verified = await self._read_observation(session, request, receipt, lock_call=False)
        return verified, self._unaccepted_receipt(receipt, verified)

    async def _read_observation(
        self,
        session: AsyncSession,
        request: ModelCallRequest,
        receipt: ModelCallReceipt,
        *,
        lock_call: bool,
    ) -> VerifiedModelObservation:
        """Reverify exact send, scope, metadata, stored bytes and normalized receipt."""
        if len(receipt.evidence_ids) != 1:
            raise InvalidMutation("Transport receipt requires its one exact observation Evidence")
        row = await session.get(Evidence, receipt.evidence_ids[0])
        if (
            row is None
            or row.tenant_id != request.context.scope.tenant_id
            or row.source_kind != KIND
            or row.source != SOURCE
            or row.verification_status != "verified"
            or row.schema_version not in (1, 2)
        ):
            raise ResourceNotFound("Verified server transport observation is unavailable")
        doc = observation_document(row)
        call, send = await bound_send(
            session, request, doc.call_id, doc.attempt, lock_call=lock_call
        )
        grant = await self._grant(session, request, call)
        if (row.organization_id, row.workspace_id) != (grant.organization_id, grant.workspace_id):
            raise InvalidMutation("Transport evidence and receipt identities differ")
        verify_observation_document(row, doc, request, send, receipt, environment=self._environment)
        body = await read_observation_bytes(self._blobs, self._authorization, self._collector, row)
        context = ModelWireContext(
            request=request,
            send=send,
            observed_at=doc.observed_at,
            http_status=doc.http_status,
            received_at=doc.received_at,
            transport_error=doc.transport_error,
            provider_request_id=receipt.provider_request_id,
            retry_hint=doc.retry_hint if isinstance(doc, ModelObservationDocumentV2) else None,
        )
        expected = self._normalize(context, body)
        if receipt_checksum(expected) != receipt_checksum(receipt):
            raise InvalidMutation("Receipt differs from the actual stored transport bytes")
        return VerifiedModelObservation(grant, context, body)
