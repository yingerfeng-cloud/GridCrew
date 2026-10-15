"""SDK Activity host; no Workflow lifecycle, provider SDK, model text or blind retry."""

import asyncio
from contextlib import suppress
from datetime import timedelta

from gridcrew_agent_runtime.cognition import BoundedCognitiveRuntime
from gridcrew_application.model_call_identity import model_call_key, model_request_hash
from gridcrew_application.model_preparation import ModelCallPreparer
from gridcrew_application.platform import PlatformApplicationError
from gridcrew_contracts.cognition import CognitiveStepResult
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_temporal_workflows.model_execution import (
    COGNITIVE_ACTIVITY_NAME,
    COGNITIVE_TASK_QUEUE,
)
from temporalio import activity
from temporalio.exceptions import ApplicationError


class CognitiveActivities:
    def __init__(
        self, runtime: BoundedCognitiveRuntime, preparer: ModelCallPreparer | None = None
    ) -> None:
        self._runtime, self._preparer = runtime, preparer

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

        async def heartbeat() -> None:
            while True:
                activity.heartbeat({"phase": "bounded_cognition", "attempt": info.attempt})
                await asyncio.sleep(2)

        pulse = asyncio.create_task(heartbeat())
        try:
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
            return await self._runtime.run(request)
        except asyncio.CancelledError:
            raise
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
        except Exception:
            # One native retry may recover committed facts. The Gateway must inspect its
            # original call before any send; sending/unknown can never be reclaimed.
            raise ApplicationError(
                "Cognitive dependency did not complete; inspect persisted call facts",
                type="GridCrewCognitiveDependency",
            ) from None
        finally:
            pulse.cancel()
            with suppress(asyncio.CancelledError):
                await pulse
