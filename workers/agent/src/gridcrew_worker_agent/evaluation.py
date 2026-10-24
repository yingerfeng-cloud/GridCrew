"""Default evaluation Activities: persisted intent, native provenance and current IAM."""

from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import TypeVar

from gridcrew_application import AuthorizationDenied, InvalidMutation, ResourceNotFound
from gridcrew_application.evaluation_input_rechecks import HistoricalChatCounters
from gridcrew_application.evaluation_workflow import (
    EvaluationWorkflowAuthority,
    EvaluationWorkflowIntent,
    EvaluationWorkflowIntents,
    EvaluationWorkflowService,
)
from gridcrew_application.model_cost_collection import ClosedTaskCostCollector
from gridcrew_config import Settings
from gridcrew_contracts.evaluation_workflow import (
    EVALUATION_CLOSE,
    EVALUATION_OBSERVE,
    EVALUATION_QUEUE,
    EVALUATION_SAVE,
    EVALUATION_WORKFLOW,
    EvaluationWorkflowClosing,
    EvaluationWorkflowProgress,
    EvaluationWorkflowReference,
    EvaluationWorkflowResult,
    evaluation_workflow_id,
)
from gridcrew_persistence.evaluation_workflow import SqlEvaluationWorkflowIntents
from gridcrew_temporal_workflows.evaluation_execution import TemporalEvaluationWorkflowVerifier
from sqlalchemy.ext.asyncio import AsyncEngine
from temporalio import activity
from temporalio.client import Client
from temporalio.exceptions import ApplicationError, CancelledError

from gridcrew_worker_agent.activity_boundary import (
    activity_heartbeats,
    unconfirmed_activity_failure,
)
from gridcrew_worker_agent.evaluation_journal_closings import _evaluation_journal_closings
from gridcrew_worker_agent.evaluation_results import _evaluation_results

T = TypeVar("T")


class EvaluationActivities:
    def __init__(
        self,
        intents: EvaluationWorkflowIntents,
        verifier: TemporalEvaluationWorkflowVerifier,
        service: EvaluationWorkflowService,
    ) -> None:
        self.intents, self.verifier, self.service = intents, verifier, service

    async def _execute(
        self,
        reference: EvaluationWorkflowReference,
        name: str,
        invoke: Callable[[EvaluationWorkflowIntent], Awaitable[T]],
        closing: EvaluationWorkflowClosing | None = None,
    ) -> T:
        if not activity.in_activity():
            raise ApplicationError("Evaluation requires native remote Activity", non_retryable=True)
        info = activity.info()
        limits = {
            EVALUATION_OBSERVE: (720, 2400),
            EVALUATION_CLOSE: (1560, 4800),
            EVALUATION_SAVE: (5400, 16400),
        }
        short, total = limits[name]
        if (
            info.is_local
            or not info.task_token
            or info.activity_type != name
            or info.task_queue != EVALUATION_QUEUE
            or info.namespace != self.verifier.client.namespace
            or (
                info.workflow_namespace is not None
                and info.workflow_namespace != self.verifier.client.namespace
            )
            or info.workflow_type != EVALUATION_WORKFLOW
            or info.workflow_id != evaluation_workflow_id(reference.tenant_id, reference.run_id)
            or not info.workflow_run_id
            or not 1 <= info.attempt <= 3
            or (info.retry_policy is not None and info.retry_policy.maximum_attempts != 3)
            or info.heartbeat_timeout != timedelta(seconds=30)
            or info.start_to_close_timeout != timedelta(seconds=short)
            or info.schedule_to_close_timeout != timedelta(seconds=total)
        ):
            raise ApplicationError("Evaluation Activity context is invalid", non_retryable=True)

        try:
            async with activity_heartbeats("evaluation"):
                intent = await self.intents.load(reference)
                await self.verifier.verify(
                    reference,
                    run_id=info.workflow_run_id,
                    first_run_id=intent.acknowledged_run_id,
                    activity_id=info.activity_id,
                    activity_type=name,
                    closing=closing,
                )
                result = await invoke(intent)
                current = await self.intents.load(reference)
                if (current.reference, current.subject, current.expires_at) != (
                    intent.reference,
                    intent.subject,
                    intent.expires_at,
                ):
                    raise InvalidMutation(
                        "Original evaluation command changed during source access"
                    )
                await self.verifier.verify(
                    reference,
                    run_id=info.workflow_run_id,
                    first_run_id=current.acknowledged_run_id,
                    activity_id=info.activity_id,
                    activity_type=name,
                    closing=closing,
                )
                return result
        except (AuthorizationDenied, InvalidMutation, ResourceNotFound, ValueError):
            raise ApplicationError(
                "Evaluation current authorization or original source rejected",
                type="EvaluationSourceRejected",
                non_retryable=True,
            ) from None
        except CancelledError:
            raise
        except Exception as error:
            raise unconfirmed_activity_failure(error, "evaluation") from None

    @activity.defn(name=EVALUATION_OBSERVE)
    async def observe(self, reference: EvaluationWorkflowReference) -> EvaluationWorkflowProgress:
        return await self._execute(reference, EVALUATION_OBSERVE, self.service.observe)

    @activity.defn(name=EVALUATION_CLOSE)
    async def close(self, reference: EvaluationWorkflowReference) -> EvaluationWorkflowClosing:
        return await self._execute(reference, EVALUATION_CLOSE, self.service.close)

    @activity.defn(name=EVALUATION_SAVE)
    async def save(self, request: EvaluationWorkflowClosing) -> EvaluationWorkflowResult:
        return await self._execute(
            request.reference,
            EVALUATION_SAVE,
            lambda intent: self.service.save(intent, request),
            request,
        )


def evaluation_activities(
    settings: Settings,
    engine: AsyncEngine,
    client: Client,
    *,
    counters: HistoricalChatCounters | None = None,
) -> EvaluationActivities:
    return _evaluation_activities(settings, engine, client, counters=counters)


def _evaluation_activities(
    settings: Settings,
    engine: AsyncEngine,
    client: Client,
    *,
    counters: HistoricalChatCounters | None = None,
    usage_based: bool = False,
    closed_task_costs: ClosedTaskCostCollector | None = None,
) -> EvaluationActivities:
    if usage_based and closed_task_costs is None:
        raise ValueError("Prepared evaluation requires its original ledger cost collector")
    results = _evaluation_results(
        settings, engine, client, counters=counters, usage_based=usage_based
    )
    service = EvaluationWorkflowService(
        EvaluationWorkflowAuthority(
            results._access, results._adjudications._current_rules, environment=settings.env.value
        ),
        results._adjudications._native,
        _evaluation_journal_closings(
            settings, engine, client, counters=counters, usage_based=usage_based
        ),
        results,
        closed_task_costs=closed_task_costs,
    )
    return EvaluationActivities(
        SqlEvaluationWorkflowIntents.from_engine(engine),
        TemporalEvaluationWorkflowVerifier(client),
        service,
    )
