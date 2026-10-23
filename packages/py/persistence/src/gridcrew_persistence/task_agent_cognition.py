"""Record the actual cognitive return, without reconstructing it from mutable call state."""

import json
from datetime import UTC, datetime
from typing import Protocol

from gridcrew_application import InvalidMutation, ResourceConflict, ResourceNotFound
from gridcrew_application.agent_decisions import decision_identity
from gridcrew_application.model_call_identity import (
    model_call_key,
    model_operation_id,
    model_request_hash,
)
from gridcrew_contracts.cognition import CognitiveStepResult
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.model_execution import ModelExecutionBinding
from gridcrew_contracts.task_agent_cognition import (
    COGNITION_OPERATION,
    TaskAgentCognition,
    TaskAgentNativeAttempt,
    cognition_operation_id,
)
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.model_call_authority import SqlModelCallAuthority
from gridcrew_persistence.model_call_models import ModelCall
from gridcrew_persistence.model_calls import _grant_matches, _request
from gridcrew_persistence.model_execution import _binding
from gridcrew_persistence.models import ActivityOperation, Task


class NativeCognitiveAttemptVerifier(Protocol):
    async def native_attempt(
        self, binding: ModelExecutionBinding, request: ModelCallRequest
    ) -> TaskAgentNativeAttempt: ...


def _validate_request(funded: ModelCallRequest, result: CognitiveStepResult) -> None:
    if (
        funded.call_key != model_call_key(funded)
        or funded.request_hash != model_request_hash(funded)
        or result.invocation.request_hash != funded.request_hash
        or any(
            reference is not None and reference.identity != decision_identity(funded)
            for reference in (result.decision, result.invocation.repair_source)
        )
    ):
        raise ResourceConflict("Original cognition differs from its fixed request identity")


def read_cognition_document(row: ActivityOperation, task: Task) -> TaskAgentCognition:
    try:
        if len(json.dumps(row.external_receipt, ensure_ascii=False).encode()) > 262144:
            raise ValueError("bound")
        doc = TaskAgentCognition.model_validate(row.external_receipt)
        _validate_request(doc.funded_request, doc.result)
    except (ValueError, TypeError):
        raise ResourceConflict("Original Task cognition is invalid") from None
    c = doc.request.context
    if (
        row.tenant_id,
        row.task_id,
        row.operation_id,
        row.operation_type,
        row.target_type,
        row.target_id,
        row.state,
        row.request_hash,
        row.result_digest,
        row.first_run_id,
        row.completed_run_id,
        row.attempt_count,
        row.outcome_verified_at,
        c.scope.tenant_id,
        c.scope.organization_id,
        c.scope.workspace_id,
        c.owner_id,
    ) != (
        task.tenant_id,
        task.id,
        doc.operation_id,
        COGNITION_OPERATION,
        "task",
        task.id,
        "applied",
        payload_checksum(doc.request.model_dump(mode="json")),
        payload_checksum(doc.model_dump(mode="json")),
        doc.binding.run_id,
        doc.binding.run_id,
        doc.activity_attempt,
        doc.observed_at,
        task.tenant_id,
        task.organization_id,
        task.workspace_id,
        task.id,
    ):
        raise ResourceConflict("Original Task cognition metadata differs")
    return doc


class SqlTaskAgentCognitionJournal:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        authority: SqlModelCallAuthority,
        native: NativeCognitiveAttemptVerifier,
    ) -> None:
        self._sessions, self._authority, self._native = sessions, authority, native

    async def _verify(
        self,
        session: AsyncSession,
        task: Task,
        funded: ModelCallRequest,
        result: CognitiveStepResult,
        activity_id: str,
        activity_attempt: int,
    ) -> ModelExecutionBinding:
        # Reuse the original IAM, source, revision and native checks, but never
        # target selection, a model claim, receipt reconstruction or a send.
        grant = await self._authority.authorize_cognition_return(session, funded)
        _grant_matches(funded, grant)
        call = await session.scalar(
            select(ModelCall)
            .where(
                ModelCall.tenant_id == task.tenant_id,
                ModelCall.id == result.invocation.call_id,
            )
            .execution_options(populate_existing=True)
        )
        if call is None or (call.tenant_id, call.id, call.operation_id, _request(call)) != (
            task.tenant_id,
            result.invocation.call_id,
            model_operation_id(funded),
            funded,
        ):
            raise ResourceConflict("Cognition has no exact original funded model call")
        binding = await _binding(session, task, funded, "reuse")
        actual = TaskAgentNativeAttempt.model_validate(
            (await self._native.native_attempt(binding, funded)).model_dump()
        )
        if (actual.binding, actual.activity_id, actual.attempt, actual.request_checksum) != (
            binding,
            activity_id,
            activity_attempt,
            payload_checksum(funded.model_dump(mode="json")),
        ):
            raise InvalidMutation("Cognition differs from its actual native attempt")
        return binding

    async def record(
        self,
        request: ModelCallInputs | ModelCallRequest,
        funded_request: ModelCallRequest,
        result: CognitiveStepResult,
        *,
        activity_id: str,
        activity_attempt: int,
    ) -> None:
        request = type(request).model_validate(request.model_dump())
        funded = ModelCallRequest.model_validate(funded_request.model_dump())
        result = CognitiveStepResult.model_validate(result.model_dump())
        _validate_request(funded, result)
        async with self._sessions() as session, session.begin():
            task = await session.scalar(
                select(Task)
                .where(
                    Task.tenant_id == funded.context.scope.tenant_id,
                    Task.id == funded.context.owner_id,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if task is None:
                raise ResourceNotFound("Cognition Task is unavailable")
            binding = await self._verify(
                session, task, funded, result, activity_id, activity_attempt
            )
            doc = TaskAgentCognition(
                operation_id=cognition_operation_id(
                    task.tenant_id, task.id, binding, activity_id, activity_attempt
                ),
                binding=binding,
                activity_id=activity_id,
                activity_attempt=activity_attempt,
                observed_at=datetime.now(UTC),
                request=request,
                funded_request=funded,
                result=result,
            )
            if len(json.dumps(doc.model_dump(mode="json"), ensure_ascii=False).encode()) > 262144:
                raise ResourceConflict("Original Task cognition exceeds its complete byte bound")
            row = await session.scalar(
                select(ActivityOperation)
                .where(
                    ActivityOperation.tenant_id == task.tenant_id,
                    ActivityOperation.operation_id == doc.operation_id,
                )
                .execution_options(populate_existing=True)
            )
            if row is not None:
                original = read_cognition_document(row, task)
                if original.model_dump(exclude={"observed_at"}) != doc.model_dump(
                    exclude={"observed_at"}
                ):
                    raise ResourceConflict("Cognition attempt reused a different original return")
            else:
                session.add(
                    ActivityOperation(
                        tenant_id=task.tenant_id,
                        task_id=task.id,
                        operation_id=doc.operation_id,
                        operation_type=COGNITION_OPERATION,
                        target_type="task",
                        target_id=task.id,
                        state="applied",
                        request_hash=payload_checksum(request.model_dump(mode="json")),
                        result_digest=payload_checksum(doc.model_dump(mode="json")),
                        external_receipt=doc.model_dump(mode="json"),
                        first_run_id=binding.run_id,
                        completed_run_id=binding.run_id,
                        attempt_count=activity_attempt,
                        outcome_verified_at=doc.observed_at,
                    )
                )
                await session.flush()
            if (
                await self._verify(session, task, funded, result, activity_id, activity_attempt)
                != binding
            ):
                raise InvalidMutation("Cognition authority changed during return capture")
