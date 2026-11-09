"""Default-disabled actual usage admission from original sends and raw observations.

No lifecycle, quote, settlement or synthetic token facts are written here. The Task
row serializes sends and late receipts; reads of other calls never take call locks.
"""

import hashlib
from uuid import UUID

from gridcrew_application import InvalidMutation
from gridcrew_application.model_call_identity import model_operation_id
from gridcrew_contracts.gateways import ModelCallReceipt, ModelCallRequest
from gridcrew_contracts.model_sending import ModelAttemptClaim
from gridcrew_contracts.runtime_policies import ModelPolicyDefinition
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.model_budget import BudgetGrant, TestCostVerification
from gridcrew_persistence.model_call_models import (
    ModelCall,
    ModelCallAttempt,
    ModelCallStoredReceipt,
)
from gridcrew_persistence.model_calls import _request
from gridcrew_persistence.model_observations import SqlModelTransportObservations
from gridcrew_persistence.model_read_locks import shared_model_read_lock
from gridcrew_persistence.model_task_usage_ports import (
    ModelTaskUsageExceeded,
    ModelTaskUsageUnavailable,
)
from gridcrew_persistence.models import ActivityOperation, Task


class SqlModelTaskUsageLimits:
    def __init__(
        self,
        observations: SqlModelTransportObservations,
        *,
        enabled: bool = False,
        test_costs: TestCostVerification | None = None,
    ) -> None:
        self._observations, self._enabled = observations, enabled
        self._test_costs = test_costs

    async def lock_receipt(self, session: AsyncSession, request: ModelCallRequest) -> None:
        # Late facts remain recordable after sends are disabled or a Task is cancelled.
        # This lock grants neither a send nor acceptance of a model decision.
        c = request.context
        task = await session.scalar(
            select(Task)
            .where(Task.tenant_id == c.scope.tenant_id, Task.id == c.owner_id)
            .with_for_update(read=shared_model_read_lock(session))
        )
        if task is None or (
            task.tenant_id,
            task.id,
            task.organization_id,
            task.workspace_id,
            task.employee_release_id,
        ) != (
            c.scope.tenant_id,
            c.owner_id,
            c.scope.organization_id,
            c.scope.workspace_id,
            c.release.object_id,
        ):
            raise ModelTaskUsageUnavailable("Task usage scope is unavailable or differs")

    async def verify_sending(
        self,
        session: AsyncSession,
        request: ModelCallRequest,
        grant: BudgetGrant,
        claim: ModelAttemptClaim,
    ) -> None:
        total = await self._total(session, request, grant, expected_claim=claim)
        assert grant.model_policy_definition is not None
        if total >= grant.model_policy_definition.max_case_tokens:
            raise ModelTaskUsageExceeded("Task actual token allowance is exhausted")
        if self._test_costs is not None:
            await self._test_costs.assert_available(session, request.context.scope.tenant_id)

    async def verify_candidate(
        self,
        session: AsyncSession,
        request: ModelCallRequest,
        grant: BudgetGrant,
    ) -> None:
        await self._total(session, request, grant, expected_claim=None)
        if self._test_costs is not None:
            await self._test_costs.assert_available(session, request.context.scope.tenant_id)

    async def _total(
        self,
        session: AsyncSession,
        request: ModelCallRequest,
        grant: BudgetGrant,
        *,
        expected_claim: ModelAttemptClaim | None,
    ) -> int:
        if self._enabled is not True:
            raise InvalidMutation("Task actual usage admission is disabled")
        await self.lock_receipt(session, request)
        c, policy = request.context, grant.model_policy_definition
        if (
            policy is None
            or grant.model_policy_reference != request.policy
            or (
                grant.context.tenant_id,
                grant.context.principal_id,
                grant.organization_id,
                grant.workspace_id,
            )
            != (
                c.scope.tenant_id,
                c.actor_principal_id,
                c.scope.organization_id,
                c.scope.workspace_id,
            )
        ):
            raise ModelTaskUsageUnavailable("Task usage requires its fixed policy and identity")
        try:
            policy = ModelPolicyDefinition.model_validate(policy.model_dump())
        except ValueError:
            raise ModelTaskUsageUnavailable("Task usage policy is invalid") from None
        rows = tuple(
            (
                await session.execute(
                    select(ModelCall, ModelCallAttempt, ActivityOperation)
                    .join(
                        ModelCallAttempt,
                        (ModelCallAttempt.tenant_id == ModelCall.tenant_id)
                        & (ModelCallAttempt.call_id == ModelCall.id),
                    )
                    .join(
                        ActivityOperation,
                        (ActivityOperation.tenant_id == ModelCall.tenant_id)
                        & (ActivityOperation.operation_id == ModelCall.operation_id),
                    )
                    .where(
                        ModelCall.tenant_id == c.scope.tenant_id,
                        ActivityOperation.task_id == c.owner_id,
                    )
                    .order_by(ModelCall.id, ModelCallAttempt.number)
                    .limit(7)
                )
            ).all()
        )
        if type(grant.task_model_call_limit) is not int or not (
            1 <= grant.task_model_call_limit <= policy.max_model_calls
        ):
            raise ModelTaskUsageUnavailable("Task usage attempt policy differs")
        if len(rows) > grant.task_model_call_limit:
            raise ModelTaskUsageExceeded("Task model attempt allowance is exceeded")
        identities: set[tuple[UUID, int]] = set()
        total, found_claim, found_current = 0, False, False
        for call, attempt, operation in rows:
            original = _request(call)
            identity = (call.id, attempt.number)
            if (
                identity in identities
                or (
                    call.tenant_id,
                    attempt.tenant_id,
                    attempt.call_id,
                    operation.tenant_id,
                    operation.operation_id,
                    operation.task_id,
                    operation.request_hash,
                )
                != (
                    c.scope.tenant_id,
                    c.scope.tenant_id,
                    call.id,
                    c.scope.tenant_id,
                    call.operation_id,
                    c.owner_id,
                    call.request_hash,
                )
                or (
                    original.context.scope,
                    original.context.owner_type,
                    original.context.owner_id,
                    original.context.actor_principal_id,
                    original.context.release,
                    original.policy,
                )
                != (c.scope, "task", c.owner_id, c.actor_principal_id, c.release, request.policy)
            ):
                raise ModelTaskUsageUnavailable("Task usage source identity differs")
            if operation.operation_type != "model_call" or call.operation_id != model_operation_id(
                original
            ):
                raise ModelTaskUsageUnavailable(
                    "Task usage operation differs from its model request"
                )
            identities.add(identity)
            found_current = found_current or original == request
            if expected_claim is not None and identity == (
                expected_claim.call_id,
                expected_claim.number,
            ):
                found_claim = (
                    original == request
                    and call.state == "claimed"
                    and call.fence == expected_claim.fence
                    and attempt.tenant_id == expected_claim.tenant_id
                    and attempt.fence == expected_claim.fence
                    and attempt.claim_handle == expected_claim.token
                    and attempt.sent_at is None
                    and attempt.state == "claimed"
                )
            if attempt.sent_at is None:
                if attempt.state not in {"claimed", "abandoned_unsent"}:
                    raise ModelTaskUsageUnavailable("Task send outcome is unavailable")
                continue
            if attempt.state not in {"received", "sending", "unknown"}:
                raise ModelTaskUsageUnavailable("Task send state differs from its original send")
            receipts = tuple(
                await session.scalars(
                    select(ModelCallStoredReceipt)
                    .where(
                        ModelCallStoredReceipt.tenant_id == c.scope.tenant_id,
                        ModelCallStoredReceipt.call_id == call.id,
                        ModelCallStoredReceipt.attempt_number == attempt.number,
                    )
                    .order_by(ModelCallStoredReceipt.created_at, ModelCallStoredReceipt.id)
                    .limit(3)
                )
            )
            if not 1 <= len(receipts) <= 2:
                raise ModelTaskUsageUnavailable("Task actual usage needs bounded original receipts")
            digest = None
            first: ModelCallReceipt | None = None
            rejected = False
            for row in receipts:
                try:
                    receipt = ModelCallReceipt.model_validate(row.body)
                except ValueError:
                    raise ModelTaskUsageUnavailable(
                        "Task actual usage receipt is invalid"
                    ) from None
                if (
                    (row.tenant_id, row.call_id, row.attempt_number)
                    != (
                        c.scope.tenant_id,
                        call.id,
                        attempt.number,
                    )
                    or row.checksum != payload_checksum(receipt.model_dump(mode="json"))
                    or (
                        receipt.call_key,
                        receipt.request_hash,
                        receipt.attempt,
                    )
                    != (original.call_key, original.request_hash, attempt.number)
                ):
                    raise ModelTaskUsageUnavailable("Task actual usage receipt identity differs")
                verified, unaccepted = await self._observations.read_usage_observation(
                    session, original, receipt
                )
                if (verified.context.send.call_id, verified.context.send.attempt) != identity:
                    raise ModelTaskUsageUnavailable("Task actual usage observation differs")
                current = payload_checksum(
                    {
                        "body": hashlib.sha256(verified.body).hexdigest(),
                        "receipt": receipt.model_copy(update={"evidence_ids": ()}).model_dump(
                            mode="json"
                        ),
                    }
                )
                if digest is not None and digest != current:
                    raise ModelTaskUsageUnavailable("Task has contradictory actual usage receipts")
                digest, first, rejected = current, receipt, unaccepted
            assert first is not None
            usage = first.usage
            if first.outcome == "unknown":
                raise ModelTaskUsageUnavailable("Task contains an unknown model send")
            if attempt.state != "received":
                raise ModelTaskUsageUnavailable("Task model receipt has not resolved its send")
            if usage.input_tokens is None or usage.output_tokens is None:
                if rejected and usage.input_tokens is None and usage.output_tokens is None:
                    # A raw, classified nonacceptance may permit fallback. This is
                    # not a zero bill or a fabricated TokenUsage value.
                    continue
                raise ModelTaskUsageUnavailable("Task actual token totals are unavailable")
            if usage.input_tokens > min(original.max_input_tokens, policy.max_input_tokens) or (
                usage.output_tokens > min(original.max_output_tokens, policy.max_output_tokens)
            ):
                raise ModelTaskUsageExceeded("Task contains a model response above its token cap")
            # Cached/reasoning fields are subsets, already included in the two totals.
            total += usage.input_tokens + usage.output_tokens
        if not found_current or (expected_claim is not None and not found_claim):
            raise ModelTaskUsageUnavailable("Current Task model attempt is unavailable")
        if total > policy.max_case_tokens:
            raise ModelTaskUsageExceeded("Task actual token allowance is exceeded")
        return total
