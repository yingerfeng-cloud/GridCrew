"""Unregistered profile dispatch over immutable preparation facts, never runtime authority."""

from typing import Literal

from gridcrew_application import IdempotencyConflict, InvalidMutation
from gridcrew_application.model_call_identity import model_operation_id, model_request_hash
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.model_input_estimates import ModelPreparedInput
from gridcrew_contracts.model_preparation import (
    EstimatedModelPreparationDocument,
    read_model_preparation,
)
from gridcrew_contracts.model_sending import ModelAttemptClaim
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.model_calls import ModelRepairProof
from gridcrew_persistence.model_preparation import (
    SqlEstimatedModelCallPreparer,
    SqlModelCallPreparer,
)
from gridcrew_persistence.model_send_preparation import (
    SqlEstimatedModelSendPreparer,
    SqlModelSendPreparer,
)
from gridcrew_persistence.models import ActivityOperation


async def _profile(
    sessions: async_sessionmaker[AsyncSession],
    request: ModelCallInputs | ModelCallRequest,
    *,
    required: bool,
) -> Literal["counted", "estimated"] | None:
    c = request.context
    identity, digest = model_operation_id(request), model_request_hash(request)
    async with sessions() as session:
        operation = await session.scalar(
            select(ActivityOperation).where(
                ActivityOperation.tenant_id == c.scope.tenant_id,
                ActivityOperation.operation_id == identity,
            )
        )
        if operation is None:
            if required:
                raise InvalidMutation("Send requires its original model preparation")
            return None
        try:
            doc = read_model_preparation(operation.external_receipt, estimated_inputs_enabled=True)
        except ValueError:
            raise IdempotencyConflict("Original model preparation profile is invalid") from None
        if (
            (
                operation.tenant_id,
                operation.operation_id,
                operation.task_id,
                operation.operation_type,
                operation.target_type,
                operation.target_id,
                operation.request_hash,
                operation.result_digest,
            )
            != (
                c.scope.tenant_id,
                identity,
                c.owner_id,
                "model_call",
                "employee_release",
                c.release.object_id,
                digest,
                payload_checksum(doc.model_dump(mode="json")),
            )
            or (doc.tenant_id, doc.operation_id, doc.task_id, doc.request_hash)
            != (c.scope.tenant_id, identity, c.owner_id, digest)
            or (
                isinstance(request, ModelCallRequest)
                and (
                    request.request_hash != digest
                    or doc.reservation_id != request.budget_reservation_id
                )
            )
        ):
            raise IdempotencyConflict("Original model preparation identity or checksum differs")
        return "estimated" if isinstance(doc, EstimatedModelPreparationDocument) else "counted"


class SqlVersionedModelCallPreparer:
    def __init__(
        self,
        counted: SqlModelCallPreparer,
        estimated: SqlEstimatedModelCallPreparer,
        *,
        enabled: bool = False,
    ) -> None:
        if estimated._controlled is not counted:
            raise ValueError("Versioned preparation must share the original controlled preparer")
        self._counted, self._estimated, self._enabled = counted, estimated, enabled

    async def prepare(self, inputs: ModelCallInputs) -> ModelCallRequest:
        if self._enabled is not True:
            raise InvalidMutation("Versioned model preparation is disabled")
        inputs = ModelCallInputs.model_validate(inputs.model_dump())
        profile = await _profile(self._counted._sessions, inputs, required=False)
        # The chosen preparer performs full native/IAM/input checks and re-reads the
        # preparation under the original advisory lock. A selection race cannot rewrite it.
        if profile == "counted":
            return await self._counted.prepare(inputs)
        if profile == "estimated":
            return await self._estimated.prepare(inputs)
        # An old Task with no preparation remains governed by its original policy.
        # Resolve the qualified policy inside the original locked transaction.
        if self._estimated._enabled is not True:
            raise InvalidMutation("Estimated input preparation is disabled")
        return await self._counted._prepare(
            inputs,
            estimator=self._estimated._estimator,
            composer=self._estimated._composer,
            select_by_policy=True,
        )


class SqlVersionedModelSendPreparer:
    def __init__(
        self,
        counted: SqlModelSendPreparer,
        estimated: SqlEstimatedModelSendPreparer,
        *,
        enabled: bool = False,
    ) -> None:
        if estimated._controlled is not counted:
            raise ValueError("Versioned sending must share the original controlled preparer")
        self._counted, self._estimated, self._enabled = counted, estimated, enabled

    def configure_repairs(self, repairs: ModelRepairProof) -> None:
        self._counted.configure_repairs(repairs)

    async def prepare(
        self, request: ModelCallRequest, claim: ModelAttemptClaim
    ) -> ModelPreparedInput:
        if self._enabled is not True:
            raise InvalidMutation("Versioned model sending is disabled")
        request = ModelCallRequest.model_validate(request.model_dump())
        profile = await _profile(self._counted._sessions, request, required=True)
        if profile == "counted":
            return await self._counted.prepare(request, claim)
        return await self._estimated.prepare(request, claim)
