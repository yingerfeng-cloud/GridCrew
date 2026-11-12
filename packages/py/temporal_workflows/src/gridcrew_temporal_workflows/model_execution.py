"""Actual SDK Activity + native query/describe proof, without model I/O or lifecycle updates."""

import asyncio
from datetime import UTC, datetime, timedelta

from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.model_execution import (
    MODEL_ARCHIVE_RESERVE_SECONDS,
    MODEL_EXCHANGE_SECONDS,
    ModelActivityAdmission,
    ModelExecutionBinding,
    ModelExecutionProofRejected,
    ModelNativeRepairDeferred,
    ModelNativeSendWindow,
)
from gridcrew_contracts.task_agent_cognition import TaskAgentNativeAttempt
from gridcrew_domain.assembly import payload_checksum
from temporalio import activity
from temporalio.api.enums.v1 import PendingActivityState
from temporalio.client import Client, WorkflowExecutionDescription, WorkflowExecutionStatus
from temporalio.common import QueryRejectCondition
from temporalio.exceptions import TemporalError
from temporalio.service import RPCError, RPCStatusCode

COGNITIVE_ACTIVITY_NAME = "gridcrew.agent.cognitive.model_step.v1"
COGNITIVE_TASK_QUEUE = "gridcrew.execution.cognition.v1"
MODEL_ADMISSION_QUERY = "model_admission_v1"
NATIVE_READ_ATTEMPTS = 3
NATIVE_READ_TIMEOUT_SECONDS = 8.0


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

    async def send_window(
        self, binding: ModelExecutionBinding, request: ModelCallRequest
    ) -> ModelNativeSendWindow:
        await self._verify(binding, request)
        info = _require_activity(binding, self._client)
        window = self._window(binding, request, info)
        window.require_sending(request.deadline, datetime.now(UTC))
        return window

    async def repair_window(
        self, binding: ModelExecutionBinding, request: ModelCallRequest
    ) -> ModelNativeSendWindow:
        # Only the concrete store's exact received/invalid structural source can
        # reach this check, before creating the repair claim or intent.
        await self._verify(binding, request)
        info = _require_activity(binding, self._client)
        window = self._window(binding, request, info)
        now = datetime.now(UTC)
        try:
            window.require_sending(request.deadline, now)
        except ModelExecutionProofRejected:
            # A retry refreshes StartToClose, never the original schedule or the
            # request deadline. It is still subject to the same 60+10-second gate.
            assert info.start_to_close_timeout is not None
            retry_capacity = min(
                (window.schedule_deadline - now).total_seconds() - MODEL_ARCHIVE_RESERVE_SECONDS,
                info.start_to_close_timeout.total_seconds() - MODEL_ARCHIVE_RESERVE_SECONDS,
                (request.deadline - now).total_seconds(),
            )
            if (
                info.attempt == 1
                and window.started_at <= now
                and retry_capacity >= MODEL_EXCHANGE_SECONDS
            ):
                raise ModelNativeRepairDeferred("model.execution.defer_unclaimed_repair") from None
            raise
        return window

    @staticmethod
    def _window(
        binding: ModelExecutionBinding, request: ModelCallRequest, info: activity.Info
    ) -> ModelNativeSendWindow:
        assert info.schedule_to_close_timeout is not None
        assert info.start_to_close_timeout is not None
        return ModelNativeSendWindow(
            tenant_id=request.context.scope.tenant_id,
            task_id=request.context.owner_id,
            binding=binding,
            activity_id=info.activity_id,
            attempt=info.attempt,
            scheduled_at=info.scheduled_time,
            started_at=info.started_time,
            schedule_deadline=info.scheduled_time + info.schedule_to_close_timeout,
            start_deadline=info.started_time + info.start_to_close_timeout,
        )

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
        state: ModelActivityAdmission | None = None
        description: WorkflowExecutionDescription | None = None
        try:
            # Query a fixed run; never follow the latest execution or accept closed-run state.
            # A replacement Worker may receive the Activity before a stale sticky
            # query route has cleared. Repeat only transient, read-only observations;
            # this does not retry the Activity, claim a model call or grant a send.
            async with asyncio.timeout(NATIVE_READ_TIMEOUT_SECONDS):
                for observation in range(NATIVE_READ_ATTEMPTS):
                    if observation:
                        info = _require_activity(binding, self._client)
                        if datetime.now(UTC) >= request.deadline:
                            raise ModelExecutionProofRejected("model.execution.deadline_expired")
                    try:
                        state = ModelActivityAdmission.model_validate(
                            await handle.query(
                                MODEL_ADMISSION_QUERY,
                                result_type=ModelActivityAdmission,
                                reject_condition=QueryRejectCondition.NOT_OPEN,
                                rpc_timeout=timedelta(seconds=2),
                            )
                        )
                        if (
                            state.inputs != expected
                            or state.activity_id != info.activity_id
                            or state.workflow_build_id != binding.workflow_build_id
                            or state.cancel_requested
                        ):
                            raise ModelExecutionProofRejected("model.execution.step_mismatch")
                        # Re-read both halves after an outage, never combine snapshots.
                        description = await handle.describe(rpc_timeout=timedelta(seconds=2))
                        break
                    except RPCError as error:
                        if (
                            error.status
                            not in {
                                RPCStatusCode.UNAVAILABLE,
                                RPCStatusCode.DEADLINE_EXCEEDED,
                                RPCStatusCode.RESOURCE_EXHAUSTED,
                            }
                            or observation + 1 == NATIVE_READ_ATTEMPTS
                        ):
                            raise
                    except TimeoutError:
                        if observation + 1 == NATIVE_READ_ATTEMPTS:
                            raise
                    await asyncio.sleep(0.1 * (observation + 1))
        except ModelExecutionProofRejected:
            raise
        except (RPCError, TemporalError, TimeoutError, ValueError, TypeError):
            raise ModelExecutionProofRejected("model.execution.native_unavailable") from None
        if state is None or description is None:
            raise ModelExecutionProofRejected("model.execution.native_unavailable")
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
