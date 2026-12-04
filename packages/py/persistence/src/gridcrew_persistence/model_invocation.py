"""Current authorized claim/reuse adapter; unknown outcomes never cause another POST."""

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, Protocol
from uuid import UUID

from gridcrew_application import InvalidMutation
from gridcrew_application.model_invocation import (
    ModelFallbackDeferred,
    ModelObservationConflict,
    PreparedModelInvocation,
)
from gridcrew_contracts.agent_evidence import AgentDecisionEvidenceReference
from gridcrew_contracts.cognition import ModelInvocationReference
from gridcrew_contracts.gateways import ModelCallReceipt, ModelCallRequest
from gridcrew_contracts.model_sending import ModelAttemptClaim
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.model_call_models import ModelCallStoredReceipt
from gridcrew_persistence.model_calls import (
    ModelCallAuthority,
    ModelCallOutcomeUnknown,
    ModelRepairProof,
    SqlModelCallJournal,
    _attempt,
    _grant_matches,
    _locked_call,
    _request,
)
from gridcrew_persistence.model_observations import SqlModelTransportObservations
from gridcrew_persistence.model_task_usage_ports import (
    ModelTaskUsageExceeded,
    ModelTaskUsageProof,
    ModelTaskUsageUnavailable,
)
from gridcrew_persistence.models import Task


class ModelRepairWindowProof(Protocol):
    async def require_repair_window(
        self, session: AsyncSession, task: Task, request: ModelCallRequest
    ) -> None: ...


@dataclass(frozen=True, slots=True)
class _Ready:
    target_key: str
    retry_receipt_id: UUID | None = None


class SqlModelInvocationStore:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        authority: ModelCallAuthority,
        journal: SqlModelCallJournal,
        observations: SqlModelTransportObservations,
        repairs: ModelRepairProof | None = None,
        *,
        usage_limits: ModelTaskUsageProof | None = None,
        repair_windows: ModelRepairWindowProof | None = None,
    ) -> None:
        self._sessions, self._authority = sessions, authority
        self._journal, self._observations = journal, observations
        self._repairs = repairs
        self._usage_limits = usage_limits
        self._repair_windows = repair_windows

    async def _inspect(
        self, request: ModelCallRequest, call_id: UUID, *, allow_fallback: bool = False
    ) -> ModelInvocationReference | _Ready:
        tenant = request.context.scope.tenant_id
        async with self._sessions() as session, session.begin():
            call = await _locked_call(session, tenant, call_id)
            if _request(call) != request:
                raise InvalidMutation("Invocation differs from its original exact request")
            stage: Literal["reuse", "claim"] = (
                "reuse" if call.state in {"sending", "unknown", "received"} else "claim"
            )
            grant = await self._authority.authorize(session, request, stage)
            _grant_matches(request, grant)
            repair_source = None
            if self._repairs is not None and call.attempt_count > 0:
                attempt = await _attempt(session, call)
                doc = await self._repairs.read(
                    session,
                    request,
                    grant,
                    ModelAttemptClaim(
                        tenant,
                        call_id,
                        attempt.number,
                        attempt.fence,
                        attempt.claim_handle,
                        attempt.lease_until,
                    ),
                )
                if doc is not None:
                    repair_source = doc.source

            def fact(
                state: str, reason: str, receipt: UUID | None = None
            ) -> ModelInvocationReference:
                return ModelInvocationReference.model_validate(
                    {
                        "call_id": call_id,
                        "request_hash": request.request_hash,
                        "state": state,
                        "receipt_id": receipt,
                        "reason_code": reason,
                        "repair_source": repair_source,
                    }
                )

            if call.state in {"sending", "unknown"}:
                return fact("unknown", "model.reconciliation_required")
            if call.state == "received":
                rows = tuple(
                    await session.scalars(
                        select(ModelCallStoredReceipt)
                        .where(
                            ModelCallStoredReceipt.tenant_id == tenant,
                            ModelCallStoredReceipt.call_id == call_id,
                            ModelCallStoredReceipt.attempt_number == call.attempt_count,
                        )
                        .order_by(ModelCallStoredReceipt.created_at, ModelCallStoredReceipt.id)
                        .limit(3)
                    )
                )
                if not rows:
                    raise InvalidMutation("Received call has no stored current-attempt receipt")
                first: ModelCallReceipt | None = None
                first_id: UUID | None = None
                observed_hash: str | None = None
                for row in rows:
                    receipt = ModelCallReceipt.model_validate(row.body)
                    if (
                        (row.tenant_id, row.call_id, row.attempt_number)
                        != (tenant, call_id, call.attempt_count)
                        or receipt.attempt != row.attempt_number
                        or receipt.call_key != request.call_key
                        or receipt.request_hash != request.request_hash
                        or row.checksum != payload_checksum(receipt.model_dump(mode="json"))
                    ):
                        raise InvalidMutation("Stored invocation receipt is inconsistent")
                    verified = await self._observations.read_observation(session, request, receipt)
                    digest = payload_checksum(
                        {
                            "body": hashlib.sha256(verified.body).hexdigest(),
                            "receipt": receipt.model_copy(update={"evidence_ids": ()}).model_dump(
                                mode="json"
                            ),
                        }
                    )
                    if observed_hash is not None and observed_hash != digest:
                        return fact("unknown", "model.contradictory_receipts")
                    observed_hash = digest
                    if first is None:
                        first, first_id = receipt, row.id
                if len(rows) >= 3:
                    return fact("unknown", "model.observation_limit_requires_reconciliation")
                assert first is not None and first_id is not None
                if first.outcome == "unknown":
                    return fact("unknown", "model.reconciliation_required", first_id)
                if (
                    first.usage.input_tokens is not None
                    and first.usage.input_tokens > request.max_input_tokens
                ) or (
                    first.usage.output_tokens is not None
                    and first.usage.output_tokens > request.max_output_tokens
                ):
                    return fact("failed", "model.usage_limit_exceeded", first_id)
                if first.error is None:
                    raise InvalidMutation("Invocation reader requires original transport facts")
                if self._usage_limits is not None:
                    try:
                        await self._usage_limits.verify_candidate(session, request, grant)
                    except ModelTaskUsageExceeded:
                        return fact("failed", "model.task_usage_limit_exceeded", first_id)
                    except ModelTaskUsageUnavailable:
                        return fact("unknown", "model.task_usage_unavailable", first_id)
                policy = grant.model_policy_definition
                if (
                    allow_fallback
                    and repair_source is None
                    and policy is not None
                    and first.requested_target == policy.primary_target
                    and policy.fallback_target in grant.allowed_model_targets
                ):
                    try:
                        not_before = await self._observations.rejection_not_before(
                            session, request, first
                        )
                    except ModelObservationConflict:
                        return fact("unknown", "model.contradictory_receipts", first_id)
                    if not_before is not None:
                        if not_before > datetime.now(UTC):
                            raise ModelFallbackDeferred(not_before)
                        return _Ready(policy.fallback_target, first_id)
                state = (
                    "candidate"
                    if first.error.reason_code == "model.semantic_validation_required"
                    else "failed"
                )
                return fact(state, first.error.reason_code, first_id)
            target_key = None
            if call.state == "claimed":
                attempt = await _attempt(session, call)
                if attempt.sent_at is not None:
                    return fact("unknown", "model.reconciliation_required")
                if datetime.now(UTC) < attempt.lease_until:
                    return fact("busy", "model.current_claim_in_progress")
                # Recover only this expired unsent target, including a fallback claim.
                target_key = attempt.target_key
            elif call.state != "registered":
                raise InvalidMutation("Unrecognized model invocation state")
            policy = grant.model_policy_definition
            target_key = target_key or (policy.primary_target if policy is not None else None)
            if (
                policy is None
                or target_key not in grant.allowed_model_targets
                or len([t for t in grant.verified_targets if t.target_key == target_key]) != 1
            ):
                raise InvalidMutation("Invocation requires its fixed verified target")
            assert target_key is not None
            return _Ready(target_key)

    async def prepare(self, request: ModelCallRequest) -> PreparedModelInvocation:
        call_id = await self._journal.register(request)
        current = await self._inspect(request, call_id, allow_fallback=True)
        if isinstance(current, ModelInvocationReference):
            return PreparedModelInvocation(current, None)
        try:
            claim = await self._journal.claim(
                request.context.scope.tenant_id,
                call_id,
                target_key=current.target_key,
                retry_receipt_id=current.retry_receipt_id,
            )
        except ModelCallOutcomeUnknown:
            claim = None
        if claim is not None:
            return PreparedModelInvocation(None, claim)
        # Another Activity may have claimed or completed the call after inspection.
        current = await self._inspect(request, call_id)
        if isinstance(current, _Ready):
            current = ModelInvocationReference(
                call_id=call_id,
                request_hash=request.request_hash,
                state="busy",
                reason_code="model.claim_changed",
            )
        return PreparedModelInvocation(current, None)

    async def prepare_repair(
        self,
        request: ModelCallRequest,
        original: ModelInvocationReference,
        source: AgentDecisionEvidenceReference,
    ) -> PreparedModelInvocation | None:
        if self._repairs is None:
            return None
        if (
            original.state != "candidate"
            or original.request_hash != request.request_hash
            or original.repair_source is not None
            or source.result != "invalid"
            or (source.call_id, source.receipt_id) != (original.call_id, original.receipt_id)
        ):
            raise InvalidMutation("Repair needs its exact current invalid candidate")
        current = await self._inspect(request, original.call_id)
        if isinstance(current, _Ready):
            raise InvalidMutation("An unsent ordinary call cannot be repaired")
        if current.repair_source is not None:
            if current.repair_source != source:
                raise InvalidMutation("Existing repair belongs to another invalid source")
            return PreparedModelInvocation(current, None)
        if current != original:
            raise InvalidMutation("Original candidate changed before repair")
        async with self._sessions() as session, session.begin():
            grant = await self._authority.authorize(session, request, "claim")
            _grant_matches(request, grant)
            if (
                grant.model_policy_definition is None
                or grant.model_policy_definition.max_repairs == 0
            ):
                return None
            row = await session.scalar(
                select(ModelCallStoredReceipt).where(
                    ModelCallStoredReceipt.tenant_id == request.context.scope.tenant_id,
                    ModelCallStoredReceipt.call_id == original.call_id,
                    ModelCallStoredReceipt.id == source.receipt_id,
                )
            )
            if row is None:
                raise InvalidMutation("Original repair receipt is unavailable")
            target = ModelCallReceipt.model_validate(row.body).requested_target
            # Verify the actual invalid Evidence and original unmodified input
            # before a local retry can be requested. No repair claim exists yet.
            await self._repairs.verify_source(session, request, source)
            if self._repair_windows is None:
                raise InvalidMutation("Structural repair requires its native window proof")
            task = await session.scalar(
                select(Task).where(
                    Task.tenant_id == request.context.scope.tenant_id,
                    Task.id == request.context.owner_id,
                )
            )
            if task is None:
                raise InvalidMutation("Structural repair has no original Task")
            await self._repair_windows.require_repair_window(session, task, request)
        claim = await self._journal.claim(
            request.context.scope.tenant_id,
            original.call_id,
            target_key=target,
            repair_source=source,
        )
        if claim is not None:
            return PreparedModelInvocation(None, claim)
        current = await self._inspect(request, original.call_id)
        if isinstance(current, _Ready) or current.repair_source != source:
            raise InvalidMutation("Repair claim changed without its exact source")
        return PreparedModelInvocation(current, None)

    async def observe(
        self, request: ModelCallRequest, claim: ModelAttemptClaim
    ) -> ModelInvocationReference:
        if claim.tenant_id != request.context.scope.tenant_id:
            raise InvalidMutation("Invocation claim belongs to another tenant")
        current = await self._inspect(request, claim.call_id)
        if isinstance(current, _Ready):
            return ModelInvocationReference(
                call_id=claim.call_id,
                request_hash=request.request_hash,
                state="busy",
                reason_code="model.claim_changed",
            )
        return current
