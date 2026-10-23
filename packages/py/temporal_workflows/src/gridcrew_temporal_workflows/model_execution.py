"""Actual SDK Activity + native query/describe proof, without model I/O or lifecycle updates."""

import asyncio
from datetime import UTC, datetime, timedelta

from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.model_execution import (
    ModelActivityAdmission,
    ModelExecutionBinding,
    ModelExecutionProofRejected,
)
from gridcrew_contracts.task_agent_cognition import TaskAgentNativeAttempt
from gridcrew_domain.assembly import payload_checksum
from temporalio import activity
from temporalio.api.enums.v1 import PendingActivityState
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.common import QueryRejectCondition
from temporalio.exceptions import TemporalError
from temporalio.service import RPCError

COGNITIVE_ACTIVITY_NAME = "gridcrew.agent.cognitive.model_step.v1"
COGNITIVE_TASK_QUEUE = "gridcrew.execution.cognition.v1"
MODEL_ADMISSION_QUERY = "model_admission_v1"


def _require_activity(binding: ModelExecutionBinding, client: Client) -> activity.Info:
    if not activity.in_activity():
        raise ModelExecutionProofRejected("model.execution.activity_required")
    info = activity.info()
    if (
        info.is_local
        or not info.task_token
        or info.attempt not in {1, 2}
        or info.heartbeat_timeout is None
        or not timedelta(0) < info.heartbeat_timeout <= timedelta(seconds=10)
        or info.start_to_close_timeout is None
        or not timedelta(0) < info.start_to_close_timeout <= timedelta(seconds=90)
        or info.schedule_to_close_timeout is None
        or not timedelta(0) < info.schedule_to_close_timeout <= timedelta(seconds=180)
        or (info.retry_policy is not None and info.retry_policy.maximum_attempts not in {1, 2})
        or info.activity_type != COGNITIVE_ACTIVITY_NAME
        or info.task_queue != COGNITIVE_TASK_QUEUE
        or (
            info.namespace,
            info.workflow_namespace,
            client.namespace,
            info.workflow_id,
            info.workflow_run_id,
            info.workflow_type,
        )
        != (
            binding.namespace,
            binding.namespace,
            binding.namespace,
            binding.workflow_id,
            binding.run_id,
            binding.workflow_type,
        )
        or activity.is_cancelled()
        or activity.is_worker_shutdown()
    ):
        raise ModelExecutionProofRejected("model.execution.native_context_mismatch")
    return info


class TemporalModelExecutionVerifier:
    def __init__(self, client: Client) -> None:
        self._client = client

    async def verify(self, binding: ModelExecutionBinding, request: ModelCallRequest) -> None:
        await self._verify(binding, request)

    async def verify_inputs(self, binding: ModelExecutionBinding, inputs: ModelCallInputs) -> None:
        await self._verify(binding, inputs)

    async def native_attempt(
        self, binding: ModelExecutionBinding, request: ModelCallRequest
    ) -> TaskAgentNativeAttempt:
        # The same query/describe proof used by model admission must still hold
        # when the host captures its return. Metadata alone is never authority.
        await self._verify(binding, request)
        info = _require_activity(binding, self._client)
        return TaskAgentNativeAttempt(
            binding=binding,
            activity_id=info.activity_id,
            attempt=info.attempt,
            request_checksum=payload_checksum(request.model_dump(mode="json")),
        )

    async def _verify(
        self, binding: ModelExecutionBinding, request: ModelCallInputs | ModelCallRequest
    ) -> None:
        info = _require_activity(binding, self._client)
        if (
            request.context.run_generation != binding.run_generation
            or datetime.now(UTC) >= request.deadline
        ):
            raise ModelExecutionProofRejected("model.execution.generation_or_deadline")
        expected = ModelCallInputs.model_validate(
            request.model_dump(
                exclude={
                    "call_key",
                    "request_hash",
                    "budget_reservation_id",
                }
            )
        )
        handle = self._client.get_workflow_handle(binding.workflow_id, run_id=binding.run_id)
        try:
            # Query a fixed run; never follow the latest execution or accept closed-run state.
            async with asyncio.timeout(5):
                state = await handle.query(
                    MODEL_ADMISSION_QUERY,
                    result_type=ModelActivityAdmission,
                    reject_condition=QueryRejectCondition.NOT_OPEN,
                    rpc_timeout=timedelta(seconds=2),
                )
                state = ModelActivityAdmission.model_validate(state)
                if (
                    state.inputs != expected
                    or state.activity_id != info.activity_id
                    or state.workflow_build_id != binding.workflow_build_id
                    or state.cancel_requested
                ):
                    raise ModelExecutionProofRejected("model.execution.step_mismatch")
                # Describe after the query, checking that this attempt remains actually pending.
                description = await handle.describe(rpc_timeout=timedelta(seconds=2))
        except ModelExecutionProofRejected:
            raise
        except (RPCError, TemporalError, TimeoutError, ValueError, TypeError):
            raise ModelExecutionProofRejected("model.execution.native_unavailable") from None
        if (
            description.namespace,
            description.id,
            description.run_id,
            description.workflow_type,
            description.task_queue,
            description.status,
        ) != (
            binding.namespace,
            binding.workflow_id,
            binding.run_id,
            binding.workflow_type,
            binding.workflow_task_queue,
            WorkflowExecutionStatus.RUNNING,
        ):
            raise ModelExecutionProofRejected("model.execution.run_mismatch")
        pending = [
            v
            for v in description.raw_description.pending_activities
            if v.activity_id == info.activity_id
        ]
        if (
            len(pending) != 1
            or pending[0].activity_type.name != COGNITIVE_ACTIVITY_NAME
            or pending[0].attempt != info.attempt
            or pending[0].maximum_attempts not in {1, 2}
            or info.attempt > pending[0].maximum_attempts
            or pending[0].paused
            or pending[0].state != PendingActivityState.PENDING_ACTIVITY_STATE_STARTED
        ):
            raise ModelExecutionProofRejected("model.execution.attempt_not_pending")
        _require_activity(binding, self._client)
        if datetime.now(UTC) >= request.deadline:
            raise ModelExecutionProofRejected("model.execution.deadline_expired")
