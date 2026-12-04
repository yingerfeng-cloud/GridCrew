"""SDK Activity host; no Workflow lifecycle, provider SDK, model text or blind retry."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

from gridcrew_agent_runtime.cognition import BoundedCognitiveRuntime
from gridcrew_application.cognitive_returns import CognitiveReturnJournal
from gridcrew_application.model_call_identity import model_call_key, model_request_hash
from gridcrew_application.model_cost_collection import ClosedTaskCostCollector
from gridcrew_application.model_invocation import ModelFallbackDeferred, ModelRepairDeferred
from gridcrew_application.model_preparation import ModelCallPreparer
from gridcrew_application.platform import PlatformApplicationError
from gridcrew_contracts.cognition import CognitiveStepResult
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_temporal_workflows.model_execution import (
    COGNITIVE_ACTIVITY_NAME,
    COGNITIVE_TASK_QUEUE,
)
from temporalio import activity
from temporalio.exceptions import ApplicationError, CancelledError

from gridcrew_worker_agent.activity_boundary import (
    activity_heartbeats,
    unconfirmed_activity_failure,
)


class CognitiveActivities:
    def __init__(
        self,
        runtime: BoundedCognitiveRuntime,
        preparer: ModelCallPreparer | None = None,
        *,
        journal: CognitiveReturnJournal,
        closed_task_costs: ClosedTaskCostCollector | None = None,
        close_transport: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self._runtime, self._preparer = runtime, preparer
        self._journal = journal
        self.closed_task_costs = closed_task_costs
        self._close_transport = close_transport

    async def aclose(self) -> None:
        closer, self._close_transport = self._close_transport, None
        if closer is not None:
            await closer()

    @activity.defn(name=COGNITIVE_ACTIVITY_NAME)
    async def step(self, request: ModelCallInputs | ModelCallRequest) -> CognitiveStepResult:
        if not activity.in_activity():
            raise ApplicationError(
                "Cognitive execution requires its native Activity",
                type="GridCrewCognitiveContext",
                non_retryable=True,
            )
        info = activity.info()
        if (
            info.is_local
            or info.attempt not in {1, 2}
            or info.activity_type != COGNITIVE_ACTIVITY_NAME
            or info.task_queue != COGNITIVE_TASK_QUEUE
            or (info.retry_policy is not None and info.retry_policy.maximum_attempts not in {1, 2})
            or info.heartbeat_timeout is None
            or not timedelta(0) < info.heartbeat_timeout <= timedelta(seconds=10)
            or info.start_to_close_timeout is None
            or not timedelta(0) < info.start_to_close_timeout <= timedelta(seconds=90)
            or info.schedule_to_close_timeout is None
            or not timedelta(0) < info.schedule_to_close_timeout <= timedelta(seconds=180)
        ):
            raise ApplicationError(
                "Cognitive execution requires a bounded remote Activity",
                type="GridCrewCognitiveContext",
                non_retryable=True,
            )

        try:
            async with activity_heartbeats("cognition"):
                original_request = request
                if isinstance(request, ModelCallInputs):
                    if self._preparer is None:
                        raise ValueError("Controlled model preparation is unavailable")
                    original = request
                    request = ModelCallRequest.model_validate(
                        (await self._preparer.prepare(original)).model_dump()
                    )
                    semantic = ModelCallInputs.model_validate(
                        request.model_dump(
                            exclude={"call_key", "request_hash", "budget_reservation_id"}
                        )
                    )
                    if (
                        semantic != original
                        or request.request_hash != model_request_hash(original)
                        or request.call_key != model_call_key(original)
                    ):
                        raise ValueError("Prepared model semantic inputs differ")
                result = await self._runtime.run(request)
                # Capture this actual composite return, including busy/unknown
                # and repair outcomes. Re-querying a mutable ModelCall here
                # would describe a different moment and could lose the return.
                await self._journal.record(
                    original_request,
                    request,
                    result,
                    activity_id=info.activity_id,
                    activity_attempt=info.attempt,
                )
                return result
        except (asyncio.CancelledError, CancelledError):
            raise
        except ModelRepairDeferred:
            # A verified, received structural failure was deferred before claim.
            # Retry only the existing native Activity, never its original POST.
            raise ApplicationError(
                "The unclaimed structural repair requires the remaining native attempt",
                type="GridCrewCognitiveRepairDeferred",
                non_retryable=info.attempt != 1,
            ) from None
        except ModelFallbackDeferred as error:
            # Only the existing native Activity retry owns this bounded timer.
            # No fallback claim or second POST exists before this wait.
            raise ApplicationError(
                "The unclaimed fallback requires the original provider wait",
                type="GridCrewCognitiveFallbackDeferred",
                non_retryable=info.attempt != 1,
                next_retry_delay=max(
                    timedelta(milliseconds=1), error.not_before - datetime.now(UTC)
                ),
            ) from None
        except (ValueError, TimeoutError):
            raise ApplicationError(
                "Cognitive context, limits or deadline rejected the step",
                type="GridCrewCognitiveRejected",
                non_retryable=True,
            ) from None
        except PlatformApplicationError as error:
            raise ApplicationError(
                "Cognitive authorization, input or dependency rejected the step",
                type="GridCrewCognitiveDependency",
                non_retryable=400 <= error.status_code < 500,
            ) from None
        except Exception as error:
            # One native retry may recover committed facts. The Gateway must inspect its
            # original call before any send; sending/unknown can never be reclaimed.
            raise unconfirmed_activity_failure(error, "cognition") from None
