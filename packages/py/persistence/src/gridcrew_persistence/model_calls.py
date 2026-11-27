"""Persistent call facts with fencing; all authority and I/O remain separate."""

import hashlib
from datetime import UTC, datetime, timedelta
from typing import Literal, Protocol
from uuid import UUID, uuid4

from gridcrew_application import IdempotencyConflict, InvalidMutation, ResourceNotFound
from gridcrew_application.historical_model_authorization import PreparedSendAuthorization
from gridcrew_application.model_call_identity import (
    model_call_key,
    model_operation_id,
    model_request_hash,
)
from gridcrew_application.model_egress_capture import capture_send_authorizations
from gridcrew_application.platform import MutationMetadata
from gridcrew_contracts.agent_evidence import AgentDecisionEvidenceReference
from gridcrew_contracts.gateways import ModelCallReceipt, ModelCallRequest
from gridcrew_contracts.model_authorizations import (
    ModelAuthorizationBinding,
    ModelAuthorizationEnvelope,
)
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.model_first_business import PRIMARY, PRIMARY_BASIS_IDS
from gridcrew_contracts.model_input_estimates import ModelInputEvidenceBinding
from gridcrew_contracts.model_observations import ModelSendSnapshot
from gridcrew_contracts.model_repairs import ModelRepairDocument
from gridcrew_contracts.model_sending import ModelAttemptClaim as ModelAttemptClaim
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.change_log import append_change
from gridcrew_persistence.evaluation_model_stop import (
    lock_evaluation_model_run,
    require_evaluation_model_sending,
)
from gridcrew_persistence.model_budget import BudgetGrant
from gridcrew_persistence.model_budget import _event as budget_event
from gridcrew_persistence.model_budget_models import ModelBudgetReservation
from gridcrew_persistence.model_call_models import (
    ModelCall,
    ModelCallAttempt,
    ModelCallSendBinding,
    ModelCallStoredReceipt,
)
from gridcrew_persistence.model_first_business import consume_first_send
from gridcrew_persistence.model_task_usage_ports import ModelTaskUsageProof
from gridcrew_persistence.models import ActivityOperation, Task


class ModelCallOutcomeUnknown(InvalidMutation):
    pass


class ModelCallAuthority(Protocol):
    async def authorize(
        self,
        session: AsyncSession,
        request: ModelCallRequest,
        stage: Literal["register", "claim", "send", "receipt", "retry", "reuse"],
        receipt: ModelCallReceipt | None = None,
    ) -> BudgetGrant: ...


class ModelInputProof(Protocol):
    async def verify_input(
        self,
        session: AsyncSession,
        request: ModelCallRequest,
        claim: ModelAttemptClaim,
        target: ModelTargetDescriptor,
        binding: ModelInputEvidenceBinding,
    ) -> None: ...


class ModelRepairProof(Protocol):
    async def verify_source(
        self,
        session: AsyncSession,
        request: ModelCallRequest,
        source: AgentDecisionEvidenceReference,
    ) -> None: ...

    async def bind(
        self,
        session: AsyncSession,
        request: ModelCallRequest,
        grant: BudgetGrant,
        claim: ModelAttemptClaim,
        source: AgentDecisionEvidenceReference,
    ) -> None: ...
    async def read(
        self,
        session: AsyncSession,
        request: ModelCallRequest,
        grant: BudgetGrant,
        claim: ModelAttemptClaim,
    ) -> ModelRepairDocument | None: ...
    async def renew(
        self,
        session: AsyncSession,
        request: ModelCallRequest,
        grant: BudgetGrant,
        old: ModelAttemptClaim,
        new: ModelAttemptClaim,
    ) -> None: ...


class ModelSendAuthorizationProof(Protocol):
    async def prepare(
        self,
        session: AsyncSession,
        request: ModelCallRequest,
        claim: ModelAttemptClaim,
        target: ModelTargetDescriptor,
        input: ModelInputEvidenceBinding,
        envelope: ModelAuthorizationEnvelope,
    ) -> PreparedSendAuthorization: ...

    async def commit(
        self,
        session: AsyncSession,
        prepared: PreparedSendAuthorization,
        sent_at: datetime,
    ) -> ModelAuthorizationBinding: ...


def send_claim_matches(
    call: ModelCall, attempt: ModelCallAttempt, claim: ModelAttemptClaim, now: datetime
) -> bool:
    return (
        call.state == "claimed"
        and attempt.state == "claimed"
        and call.tenant_id == claim.tenant_id
        and call.id == claim.call_id
        and call.fence == claim.fence == attempt.fence
        and call.attempt_count == claim.number == attempt.number
        and attempt.claim_handle == claim.token
        and now < attempt.lease_until
        and now < call.deadline
        and attempt.sent_at is None
    )


class SqlModelCallJournal:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        authority: ModelCallAuthority,
        *,
        inputs: ModelInputProof | None = None,
        repairs: ModelRepairProof | None = None,
        authorizations: ModelSendAuthorizationProof | None = None,
        usage_limits: ModelTaskUsageProof | None = None,
    ) -> None:
        self._sessions, self._authority = sessions, authority
        self._inputs = inputs
        self._repairs = repairs
        self._authorizations = authorizations
        self._usage_limits = usage_limits

    async def register(self, request: ModelCallRequest) -> UUID:
        if request.call_key != model_call_key(
            request
        ) or request.request_hash != model_request_hash(request):
            raise InvalidMutation("Model call key or semantic hash differs")
        if request.context.owner_type != "task":
            raise InvalidMutation("A concrete Temporal Task operation is required")
        tenant = request.context.scope.tenant_id
        operation_id = model_operation_id(request)
        async with self._sessions() as session, session.begin():
            await _lock_operation(session, tenant, operation_id)
            operation = await session.scalar(
                select(ActivityOperation).where(
                    ActivityOperation.tenant_id == tenant,
                    ActivityOperation.operation_id == operation_id,
                )
            )
            if (
                operation is None
                or operation.task_id != request.context.owner_id
                or operation.request_hash != request.request_hash
                or operation.target_id != request.context.release.object_id
                or operation.operation_type != "model_call"
            ):
                raise InvalidMutation("Model request has no matching concrete operation")
            existing = await session.scalar(
                select(ModelCall).where(
                    ModelCall.tenant_id == tenant, ModelCall.call_key == request.call_key
                )
            )
            stage: Literal["register", "reuse"] = (
                "reuse"
                if existing is not None and existing.state in {"sending", "unknown", "received"}
                else "register"
            )
            grant = await self._authority.authorize(session, request, stage)
            _grant_matches(request, grant)
            if existing is not None:
                if _request(existing) != request:
                    raise IdempotencyConflict("Call key already binds a different request")
                return existing.id
            reservation = await session.scalar(
                select(ModelBudgetReservation).where(
                    ModelBudgetReservation.tenant_id == tenant,
                    ModelBudgetReservation.id == request.budget_reservation_id,
                )
            )
            if (
                reservation is None
                or reservation.operation_id != operation_id
                or reservation.request_hash != request.request_hash
                or reservation.state != "held"
                or reservation.sent_at is not None
            ):
                raise InvalidMutation("Model request needs its actual unsent budget reservation")
            identity = uuid4()
            session.add(
                ModelCall(
                    id=identity,
                    tenant_id=tenant,
                    operation_id=operation_id,
                    call_key=request.call_key,
                    request_hash=request.request_hash,
                    model_policy_id=request.policy.object_id,
                    model_policy_version=request.policy.version,
                    revision=1,
                    request_body=request.model_dump(mode="json"),
                    budget_reservation_id=reservation.id,
                    deadline=request.deadline,
                    state="registered",
                    fence=0,
                    attempt_count=0,
                )
            )
            await _call_event(session, grant, identity, request, "registered", 0)
            return identity

    async def claim(
        self,
        tenant: UUID,
        call_id: UUID,
        *,
        target_key: str,
        lease_seconds: int = 60,
        retry_receipt_id: UUID | None = None,
        repair_source: AgentDecisionEvidenceReference | None = None,
    ) -> ModelAttemptClaim | None:
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 60:
            raise InvalidMutation("Claim lease must be between one and sixty seconds")
        async with self._sessions() as session, session.begin():
            call = await _locked_call(session, tenant, call_id)
            request = _request(call)
            grant = await self._authority.authorize(session, request, "claim")
            _grant_matches(request, grant)
            if (
                type(grant.task_model_call_limit) is not int
                or not 1 <= grant.task_model_call_limit <= 6
                or target_key not in grant.allowed_model_targets
            ):
                raise InvalidMutation("Claim needs its fixed policy attempt cap and allowed target")
            now = datetime.now(UTC)
            if now >= call.deadline:
                raise InvalidMutation("Original model call deadline expired")
            if call.state in {"sending", "unknown"}:
                raise ModelCallOutcomeUnknown("Sent or unknown attempt requires reconciliation")
            if call.state == "received":
                if retry_receipt_id is None and repair_source is None:
                    return None
                if repair_source is not None and (
                    self._repairs is None
                    or retry_receipt_id is not None
                    or repair_source.call_id != call.id
                    or grant.model_policy_definition is None
                    or grant.model_policy_definition.max_repairs != 1
                ):
                    raise InvalidMutation("An exact permitted structural repair is required")
                prior = await session.scalar(
                    select(ModelCallStoredReceipt).where(
                        ModelCallStoredReceipt.tenant_id == tenant,
                        ModelCallStoredReceipt.id
                        == (
                            repair_source.receipt_id
                            if repair_source is not None
                            else retry_receipt_id
                        ),
                        ModelCallStoredReceipt.call_id == call.id,
                        ModelCallStoredReceipt.attempt_number == call.attempt_count,
                    )
                )
                if prior is None:
                    raise InvalidMutation("Explicit retry receipt is unavailable")
                receipt = ModelCallReceipt.model_validate(prior.body)
                policy = grant.model_policy_definition
                if repair_source is not None:
                    if (
                        prior.checksum != payload_checksum(receipt.model_dump(mode="json"))
                        or receipt.request_hash != request.request_hash
                        or receipt.call_key != request.call_key
                        or receipt.attempt != call.attempt_count
                        or receipt.requested_target != target_key
                    ):
                        raise InvalidMutation(
                            "Repair source differs from the exact current receipt"
                        )
                elif (
                    prior.checksum != payload_checksum(receipt.model_dump(mode="json"))
                    or receipt.call_key != request.call_key
                    or receipt.request_hash != request.request_hash
                    or receipt.attempt != call.attempt_count
                    or receipt.outcome != "failed"
                    or receipt.error is None
                    or receipt.error.category != "transient_dependency"
                    or receipt.received_at is None
                    or policy is None
                    or receipt.requested_target != policy.primary_target
                    or target_key != policy.fallback_target
                ):
                    raise ModelCallOutcomeUnknown(
                        "Failover needs the exact primary failure and fixed fallback target"
                    )
                if repair_source is None:
                    grant = await self._authority.authorize(session, request, "retry", receipt)
                    _grant_matches(request, grant)
                if (
                    type(grant.task_model_call_limit) is not int
                    or not 1 <= grant.task_model_call_limit <= 6
                    or target_key not in grant.allowed_model_targets
                ):
                    raise InvalidMutation("Retry needs its current fixed policy cap and target")
            await require_evaluation_model_sending(session, call)
            old_claim = None
            if call.state == "claimed":
                old = await _attempt(session, call)
                if now < old.lease_until:
                    return None
                if old.sent_at is not None:
                    raise ModelCallOutcomeUnknown("Expired lease is not proof of an unsent call")
                old_claim = ModelAttemptClaim(
                    tenant, call.id, old.number, old.fence, old.claim_handle, old.lease_until
                )
                if repair_source is not None:
                    raise InvalidMutation(
                        "An existing unsent claim must be renewed from its own intent"
                    )
                old.state = "abandoned_unsent"
            # A shared Task lock caps attempts across logical calls, repair and fallback.
            await session.scalar(
                select(Task)
                .where(Task.tenant_id == tenant, Task.id == request.context.owner_id)
                .with_for_update()
            )
            count = await session.scalar(
                select(func.count())
                .select_from(ModelCallAttempt)
                .join(
                    ModelCall,
                    (ModelCall.tenant_id == ModelCallAttempt.tenant_id)
                    & (ModelCall.id == ModelCallAttempt.call_id),
                )
                .join(
                    ActivityOperation,
                    (ActivityOperation.tenant_id == ModelCall.tenant_id)
                    & (ActivityOperation.operation_id == ModelCall.operation_id),
                )
                .where(
                    ModelCall.tenant_id == tenant,
                    ActivityOperation.task_id == request.context.owner_id,
                )
            )
            if (count or 0) >= _attempt_limit(grant) or call.attempt_count >= _attempt_limit(grant):
                raise InvalidMutation("Task model attempt limit exhausted")
            call.revision += 1
            call.fence += 1
            call.attempt_count += 1
            call.state = "claimed"
            claim = ModelAttemptClaim(
                tenant,
                call.id,
                call.attempt_count,
                call.fence,
                uuid4(),
                min(now + timedelta(seconds=lease_seconds), call.deadline),
            )
            session.add(
                ModelCallAttempt(
                    tenant_id=tenant,
                    call_id=call.id,
                    number=claim.number,
                    fence=claim.fence,
                    claim_handle=claim.token,
                    owner_principal_id=grant.context.principal_id,
                    lease_until=claim.lease_until,
                    target_key=target_key,
                    state="claimed",
                )
            )
            if repair_source is not None:
                assert self._repairs is not None
                await session.flush()
                await self._repairs.bind(session, request, grant, claim, repair_source)
            elif old_claim is not None and self._repairs is not None:
                await session.flush()
                await self._repairs.renew(session, request, grant, old_claim, claim)
            if repair_source is not None or (old_claim is not None and self._repairs is not None):
                current = await self._authority.authorize(session, request, "claim")
                _grant_matches(request, current)
                if (
                    current.model_policy_definition != grant.model_policy_definition
                    or target_key not in current.allowed_model_targets
                    or datetime.now(UTC) >= claim.lease_until
                    or _request(call) != request
                    or call.state != "claimed"
                    or (call.attempt_count, call.fence) != (claim.number, claim.fence)
                ):
                    raise InvalidMutation("Repair qualification or claim expired while binding")
            await _call_event(session, grant, call.id, request, "claimed", call.attempt_count)
            return claim

    async def mark_sending(self, claim: ModelAttemptClaim) -> bool:
        return await self._begin_send(claim, expected_target=None, expected_input=None) is not None

    async def begin_send(
        self,
        claim: ModelAttemptClaim,
        *,
        expected_target: ModelTargetDescriptor,
        expected_input: ModelInputEvidenceBinding,
    ) -> ModelSendSnapshot | None:
        if self._inputs is None:
            raise InvalidMutation("Actual sending requires the input Evidence proof")
        return await self._begin_send(
            claim, expected_target=expected_target, expected_input=expected_input
        )

    async def _begin_send(
        self,
        claim: ModelAttemptClaim,
        *,
        expected_target: ModelTargetDescriptor | None,
        expected_input: ModelInputEvidenceBinding | None,
    ) -> ModelSendSnapshot | None:
        if self._authorizations is not None and (expected_target is None or expected_input is None):
            raise InvalidMutation("Original send authorization requires actual prepared input")
        async with self._sessions() as session, session.begin():
            call = await _locked_call(session, claim.tenant_id, claim.call_id)
            request = _request(call)
            grant = await self._authority.authorize(session, request, "send")
            _grant_matches(request, grant)
            attempt = await _attempt(session, call)
            now = datetime.now(UTC)
            if attempt.target_key not in grant.allowed_model_targets:
                raise InvalidMutation("Send target is not in its current fixed policy")
            if not send_claim_matches(call, attempt, claim, now):
                return None
            await require_evaluation_model_sending(session, call)
            await self._verify_fallback(session, call, attempt, request, grant)
            budget = await session.scalar(
                select(ModelBudgetReservation)
                .where(
                    ModelBudgetReservation.tenant_id == call.tenant_id,
                    ModelBudgetReservation.id == call.budget_reservation_id,
                )
                .with_for_update()
            )
            if budget is None or budget.state not in {"held", "pending"}:
                raise InvalidMutation("Send requires an unresolved held budget")
            targets = [
                target
                for target in grant.verified_targets
                if target.target_key == attempt.target_key
            ]
            if len(targets) != 1:
                raise InvalidMutation("Send requires its verified exact account/target descriptor")
            if expected_target is not None and targets[0] != expected_target:
                raise InvalidMutation("Prepared target differs from its verified send descriptor")
            envelope = None
            if expected_input is not None:
                assert self._inputs is not None
                if (
                    expected_input.tenant_id,
                    expected_input.call_id,
                    expected_input.attempt,
                    expected_input.fence,
                    expected_input.request_hash,
                ) != (
                    claim.tenant_id,
                    claim.call_id,
                    claim.number,
                    claim.fence,
                    request.request_hash,
                ):
                    raise InvalidMutation("Input binding differs from its exact claim")
                await self._inputs.verify_input(session, request, claim, targets[0], expected_input)
                await self._verify_fallback(session, call, attempt, request, grant)
            previous_policy = grant.model_policy_definition
            if self._usage_limits is not None:
                await self._usage_limits.verify_sending(session, request, grant, claim)
            if expected_input is not None or self._usage_limits is not None:
                # Neither proof sends a model request or executes a business
                # action. Recheck current authority after both, before archiving
                # authorization or committing a send. Repeating the complete
                # source/Release proof between those reads consumes the same
                # native Activity window without protecting an external action.
                if self._authorizations is None:
                    grant = await self._authority.authorize(session, request, "send")
                else:
                    with capture_send_authorizations(request) as captured:
                        grant = await self._authority.authorize(session, request, "send")
                    envelope = captured.envelope()
                _grant_matches(request, grant)
                if (
                    targets[0] not in grant.verified_targets
                    or attempt.target_key not in grant.allowed_model_targets
                ):
                    raise InvalidMutation("Verified model target changed during input proof")
                if self._usage_limits is not None and (
                    grant.model_policy_definition != previous_policy
                ):
                    raise InvalidMutation("Model authority changed during actual usage proof")
            prepared_authorization = None
            if self._authorizations is not None:
                assert envelope is not None and expected_input is not None
                prepared_authorization = await self._authorizations.prepare(
                    session, request, claim, targets[0], expected_input, envelope
                )
                with capture_send_authorizations(request) as final_capture:
                    grant = await self._authority.authorize(session, request, "send")
                _grant_matches(request, grant)
                if (
                    final_capture.envelope() != envelope
                    or targets[0] not in grant.verified_targets
                    or attempt.target_key not in grant.allowed_model_targets
                ):
                    raise InvalidMutation("Original send authorization changed during storage")
            now = datetime.now(UTC)
            if not send_claim_matches(call, attempt, claim, now):
                return None
            authorization_binding = None
            if prepared_authorization is not None:
                assert self._authorizations is not None
                authorization_binding = await self._authorizations.commit(
                    session, prepared_authorization, now
                )
                if not send_claim_matches(call, attempt, claim, datetime.now(UTC)):
                    raise InvalidMutation("Original authorization claim expired before sending")
            native_window = grant.native_send_window
            if native_window is not None:
                if (
                    native_window.tenant_id,
                    native_window.task_id,
                    native_window.binding.run_generation,
                ) != (
                    request.context.scope.tenant_id,
                    request.context.owner_id,
                    request.context.run_generation,
                ):
                    raise InvalidMutation("Native sending window belongs to another Task")
                try:
                    native_window.require_sending(request.deadline, datetime.now(UTC))
                except ModelExecutionProofRejected:
                    raise InvalidMutation("Native Activity has insufficient send time") from None
            snapshot = ModelSendSnapshot(
                tenant_id=call.tenant_id,
                call_id=call.id,
                attempt=attempt.number,
                fence=attempt.fence,
                request_hash=call.request_hash,
                target=targets[0],
                sent_at=now,
                authorization=authorization_binding,
                native_window=native_window,
            )
            body = snapshot.model_dump(mode="json")
            if targets[0].target_key == PRIMARY and request.context.purpose in {
                "evaluation",
                "formal",
            }:
                operation = await session.get(
                    ActivityOperation, (call.tenant_id, call.operation_id)
                )
                prepared = operation.external_receipt if operation else None
                pins = (prepared or {}).get("quote_pins", [])
                if not isinstance(pins, (list, tuple)) or not all(
                    isinstance(pin, dict) for pin in pins
                ):
                    raise InvalidMutation("Stored model preparation has invalid quote pins")
                selected = {pin.get("access_evidence_id") for pin in pins}
                for identity in PRIMARY_BASIS_IDS:
                    if str(identity) in selected:
                        await consume_first_send(
                            session, grant.context, request, snapshot, identity
                        )
            session.add(
                ModelCallSendBinding(
                    tenant_id=call.tenant_id,
                    call_id=call.id,
                    attempt_number=attempt.number,
                    snapshot=body,
                    checksum=payload_checksum(body),
                    input_evidence_id=expected_input.evidence_id if expected_input else None,
                    input_evidence_checksum=expected_input.evidence_checksum
                    if expected_input
                    else None,
                    input_payload_checksum=expected_input.payload_checksum
                    if expected_input
                    else None,
                )
            )
            if budget.sent_at is None:
                budget.sent_at = now
                await budget_event(session, grant, budget, "sending")
            call.revision += 1
            attempt.sent_at = now
            attempt.state = "sending"
            call.state = "sending"
            await _call_event(session, grant, call.id, request, "sending", call.attempt_count)
            return snapshot

    async def _verify_fallback(
        self,
        session: AsyncSession,
        call: ModelCall,
        attempt: ModelCallAttempt,
        request: ModelCallRequest,
        grant: BudgetGrant,
    ) -> None:
        """An unsent fallback claim cannot outlive its original rejection proof."""
        policy = grant.model_policy_definition
        if policy is None:
            return
        if self._repairs is not None:
            doc = await self._repairs.read(
                session,
                request,
                grant,
                ModelAttemptClaim(
                    call.tenant_id,
                    call.id,
                    attempt.number,
                    attempt.fence,
                    attempt.claim_handle,
                    attempt.lease_until,
                ),
            )
            if doc is not None:
                return
        if attempt.number == 1 and attempt.target_key == policy.primary_target:
            return
        primary = await session.scalar(
            select(ModelCallAttempt)
            .where(
                ModelCallAttempt.tenant_id == call.tenant_id,
                ModelCallAttempt.call_id == call.id,
                ModelCallAttempt.number < attempt.number,
                ModelCallAttempt.sent_at.is_not(None),
            )
            .order_by(ModelCallAttempt.number.desc())
            .limit(1)
        )
        if attempt.target_key == policy.primary_target:
            if primary is not None:
                raise InvalidMutation("Further primary sending requires its bound repair intent")
            return
        if (
            primary is None
            or primary.state != "received"
            or primary.target_key != policy.primary_target
        ):
            raise InvalidMutation("Fallback send requires its original rejected primary attempt")
        row = await session.scalar(
            select(ModelCallStoredReceipt)
            .where(
                ModelCallStoredReceipt.tenant_id == call.tenant_id,
                ModelCallStoredReceipt.call_id == call.id,
                ModelCallStoredReceipt.attempt_number == primary.number,
            )
            .order_by(ModelCallStoredReceipt.created_at, ModelCallStoredReceipt.id)
            .limit(1)
        )
        if row is None:
            raise InvalidMutation("Original primary rejection receipt is unavailable")
        receipt = ModelCallReceipt.model_validate(row.body)
        if receipt.requested_target != policy.primary_target or row.checksum != payload_checksum(
            receipt.model_dump(mode="json")
        ):
            raise InvalidMutation("Original primary rejection receipt differs")
        current = await self._authority.authorize(session, request, "retry", receipt)
        _grant_matches(request, current)
        if current.model_policy_definition != policy:
            raise InvalidMutation("Fallback policy changed while proving its original rejection")

    async def append_receipt(self, tenant: UUID, call_id: UUID, receipt: ModelCallReceipt) -> UUID:
        async with self._sessions() as session, session.begin():
            call = await _locked_call(session, tenant, call_id)
            request = _request(call)
            if self._usage_limits is not None:
                await self._usage_limits.lock_receipt(session, request)
            grant = await self._authority.authorize(session, request, "receipt", receipt)
            _grant_matches(request, grant, collector=True)
            if receipt.call_key != call.call_key or receipt.request_hash != call.request_hash:
                raise InvalidMutation("Receipt belongs to another call")
            attempt = await session.get(ModelCallAttempt, (tenant, call.id, receipt.attempt))
            if attempt is None:
                raise InvalidMutation("Receipt attempt is unavailable")
            body = receipt.model_dump(mode="json")
            sha = payload_checksum(body)
            previous = await session.scalar(
                select(ModelCallStoredReceipt).where(
                    ModelCallStoredReceipt.tenant_id == tenant,
                    ModelCallStoredReceipt.call_id == call.id,
                    ModelCallStoredReceipt.attempt_number == receipt.attempt,
                    ModelCallStoredReceipt.checksum == sha,
                )
            )
            if previous is not None:
                return previous.id
            identity = uuid4()
            call.revision += 1
            session.add(
                ModelCallStoredReceipt(
                    id=identity,
                    tenant_id=tenant,
                    call_id=call.id,
                    attempt_number=receipt.attempt,
                    checksum=sha,
                    body=body,
                )
            )
            # An old or contradictory receipt is preserved but never replaces the current claim.
            if (
                attempt.sent_at is not None
                and attempt.number == call.attempt_count
                and call.state in {"sending", "unknown"}
            ):
                unknown = receipt.outcome == "unknown"
                attempt.state = call.state = "unknown" if unknown else "received"
                if unknown or receipt.cost.status != "actual":
                    budget = await session.get(ModelBudgetReservation, call.budget_reservation_id)
                    if budget is not None and budget.state == "held":
                        budget.state = "pending"
                        await budget_event(session, grant, budget, "unknown")
            await _call_event(session, grant, call.id, request, "receipt", receipt.attempt, sha)
            return identity


async def _lock_operation(session: AsyncSession, tenant: UUID, operation: UUID) -> None:
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"model-budget:{tenant}:{operation}"},
    )


async def _locked_call(session: AsyncSession, tenant: UUID, identity: UUID) -> ModelCall:
    # Waiting for another receipt must refresh the snapshot before the send gate.
    # The immutable association is read before acquiring any operation/call lock.
    await session.connection(execution_options={"isolation_level": "READ COMMITTED"})
    header = await session.scalar(
        select(ModelCall).where(ModelCall.tenant_id == tenant, ModelCall.id == identity)
    )
    if header is None:
        raise ResourceNotFound("Model call not found")
    await lock_evaluation_model_run(session, tenant, header.operation_id)
    await _lock_operation(session, tenant, header.operation_id)
    call = await session.scalar(
        select(ModelCall)
        .where(ModelCall.tenant_id == tenant, ModelCall.id == identity)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if call is None:
        raise ResourceNotFound("Model call not found")
    return call


async def _attempt(session: AsyncSession, call: ModelCall) -> ModelCallAttempt:
    row = await session.get(ModelCallAttempt, (call.tenant_id, call.id, call.attempt_count))
    if row is None:
        raise InvalidMutation("Claim attempt is unavailable")
    return row


def _request(call: ModelCall) -> ModelCallRequest:
    try:
        request = ModelCallRequest.model_validate(call.request_body)
        if (
            model_call_key(request) != call.call_key
            or model_request_hash(request) != call.request_hash
            or request.budget_reservation_id != call.budget_reservation_id
            or request.deadline != call.deadline
        ):
            raise ValueError("identity mismatch")
        return request
    except ValueError:
        raise InvalidMutation("Stored model request identity is damaged") from None


def _grant_matches(
    request: ModelCallRequest, grant: BudgetGrant, *, collector: bool = False
) -> None:
    if (
        grant.context.tenant_id,
        request.context.actor_principal_id if collector else grant.context.principal_id,
        grant.organization_id,
        grant.workspace_id,
    ) != (
        request.context.scope.tenant_id,
        request.context.actor_principal_id,
        request.context.scope.organization_id,
        request.context.scope.workspace_id,
    ):
        raise InvalidMutation("Model authority differs from its exact request actor and scope")


async def _call_event(
    session: AsyncSession,
    grant: BudgetGrant,
    identity: UUID,
    request: ModelCallRequest,
    event: str,
    attempt: int,
    proof: str = "",
) -> None:
    call = await session.get(ModelCall, identity)
    if call is None:
        raise InvalidMutation("Model call audit fact is unavailable")
    body = {
        "call_id": str(identity),
        "call_key": request.call_key,
        "request_hash": request.request_hash,
        "attempt": attempt,
        "fact": event,
        "receipt_checksum": proof or None,
    }
    event_key = hashlib.sha256(f"{identity}:{event}:{attempt}:{proof}".encode()).hexdigest()
    metadata = MutationMetadata(
        action=f"model_call:{event}",
        idempotency_key=f"model-call:{event_key}",
        request_digest=payload_checksum(body),
        policy_versions=grant.policy_versions,
        reason="Controlled Model Gateway call fact",
    )
    await append_change(
        session,
        context=grant.context,
        metadata=metadata,
        object_type="model_call",
        object_id=identity,
        object_version=call.revision,
        result=body,
        before=None,
        organization_id=grant.organization_id,
        workspace_id=grant.workspace_id,
    )


def _attempt_limit(grant: BudgetGrant) -> int:
    limit = grant.task_model_call_limit
    if type(limit) is not int or not 1 <= limit <= 6:
        raise InvalidMutation("A fixed model attempt cap is required")
    return limit
