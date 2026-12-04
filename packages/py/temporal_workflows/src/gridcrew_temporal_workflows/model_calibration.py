"""Bounded diagnostic Task orchestration in Temporal, without model I/O or decisions."""

import asyncio
from datetime import timedelta

from gridcrew_contracts.model_calibration import (
    CALIBRATION_ACTIVITY,
    CALIBRATION_PACK_QUERY,
    CALIBRATION_PROJECT,
    CALIBRATION_QUERY,
    CALIBRATION_QUEUE,
    CALIBRATION_TASK_WORKFLOW,
    CALIBRATION_WORKFLOW,
    CalibrationAdmission,
    CalibrationObservation,
    CalibrationPackAdmission,
    CalibrationPlan,
    CalibrationProbe,
    CalibrationProjection,
    CalibrationRunResult,
    CalibrationStop,
    CalibrationTaskRequest,
    CalibrationTaskResult,
    calibration_workflow_id,
)
from temporalio import workflow
from temporalio.common import RetryPolicy, WorkflowIDReusePolicy
from temporalio.exceptions import (
    ActivityError,
    ApplicationError,
    CancelledError,
    ChildWorkflowError,
    is_cancelled_exception,
)


@workflow.defn(name=CALIBRATION_WORKFLOW)
class ModelCalibrationWorkflow:
    def __init__(self) -> None:
        self._current: CalibrationPackAdmission | None = None

    @workflow.run
    async def run(self, plan: CalibrationPlan) -> CalibrationRunResult:
        if workflow.info().workflow_id != calibration_workflow_id(plan.tenant_id, plan.run_id):
            raise ApplicationError(
                "calibration.original_pack_workflow_required", non_retryable=True
            )
        results: list[CalibrationTaskResult] = []
        stopped: CalibrationStop | None = None
        for entry in plan.tasks:
            self._current = CalibrationPackAdmission(
                plan_checksum=plan.checksum, task_id=entry.task_id
            )
            request = CalibrationTaskRequest(plan=plan, task=entry)
            try:
                result = await workflow.execute_child_workflow(
                    ModelCalibrationTaskWorkflow.run,
                    args=[request, stopped],
                    id=f"{workflow.info().workflow_id}-{entry.task_id.hex}",
                    task_queue=CALIBRATION_QUEUE,
                    execution_timeout=timedelta(seconds=300),
                    id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
                    retry_policy=RetryPolicy(maximum_attempts=1),
                )
            except ChildWorkflowError as error:
                if workflow.cancellation_reason() is not None:
                    raise CancelledError("calibration.pack_cancelled") from error
                stopped = stopped or (
                    "cancelled" if is_cancelled_exception(error) else "unknown_send"
                )
                result = CalibrationTaskResult(task_id=entry.task_id, stop_reason=stopped)
            if result.task_id != entry.task_id:
                raise ApplicationError("calibration.child_identity_differs", non_retryable=True)
            results.append(result)
            if result.stop_reason != "none":
                stopped = result.stop_reason
        self._current = CalibrationPackAdmission(plan_checksum=plan.checksum, task_id=None)
        return CalibrationRunResult(run_id=plan.run_id, results=tuple(results))

    @workflow.query(name=CALIBRATION_PACK_QUERY)
    def admission(self) -> CalibrationPackAdmission | None:
        return self._current


@workflow.defn(name=CALIBRATION_TASK_WORKFLOW)
class ModelCalibrationTaskWorkflow:
    def __init__(self) -> None:
        self._current: CalibrationAdmission | None = None

    async def _project(self, request: CalibrationTaskRequest, state: str) -> None:
        await workflow.execute_activity(
            CALIBRATION_PROJECT,
            CalibrationProjection.model_validate({"request": request, "state": state}),
            result_type=type(None),
            task_queue=CALIBRATION_QUEUE,
            activity_id=f"project-{state}",
            start_to_close_timeout=timedelta(seconds=15),
            schedule_to_close_timeout=timedelta(seconds=30),
            retry_policy=RetryPolicy(maximum_attempts=3),
        )

    @workflow.run
    async def run(
        self,
        request: CalibrationTaskRequest,
        stop_before_probe: CalibrationStop | None = None,
    ) -> CalibrationTaskResult:
        self._current = CalibrationAdmission(request=request, phase="starting")
        observations: list[CalibrationObservation] = []
        reason: CalibrationStop = stop_before_probe or "none"
        deadline = min(request.plan.expires_at, workflow.now() + timedelta(seconds=300))
        try:
            await self._project(request, "started")
            if stop_before_probe is None:
                for number in range(1, 5):
                    if workflow.now() >= deadline:
                        reason = "expired"
                        break
                    probe = CalibrationProbe(
                        plan_checksum=request.plan.checksum,
                        run_id=request.plan.run_id,
                        tenant_id=request.plan.tenant_id,
                        task_id=request.task.task_id,
                        target_key=request.task.target.target_key,
                        number=number,
                        deadline=min(deadline, workflow.now() + timedelta(seconds=60)),
                    )
                    activity_id = f"probe-{number}"
                    self._current = CalibrationAdmission(
                        request=request, probe=probe, activity_id=activity_id, phase="probe"
                    )
                    observation = await workflow.execute_activity(
                        CALIBRATION_ACTIVITY,
                        probe,
                        result_type=CalibrationObservation,
                        task_queue=CALIBRATION_QUEUE,
                        activity_id=activity_id,
                        start_to_close_timeout=timedelta(seconds=70),
                        schedule_to_close_timeout=timedelta(seconds=70),
                        heartbeat_timeout=timedelta(seconds=10),
                        retry_policy=RetryPolicy(maximum_attempts=1),
                        cancellation_type=workflow.ActivityCancellationType.WAIT_CANCELLATION_COMPLETED,
                    )
                    if observation.probe != probe:
                        raise ApplicationError(
                            "calibration.observation_identity_differs", non_retryable=True
                        )
                    observations.append(observation)
                    reason = observation.stop_reason
                    if reason != "none":
                        break
        except (asyncio.CancelledError, CancelledError):
            self._current = CalibrationAdmission(request=request, phase="stopping")
            await asyncio.shield(self._project(request, "cancelled"))
            raise
        except ActivityError as error:
            if is_cancelled_exception(error):
                self._current = CalibrationAdmission(request=request, phase="stopping")
                await asyncio.shield(self._project(request, "cancelled"))
                raise
            reason = "unknown_send"
        self._current = CalibrationAdmission(request=request, phase="stopping")
        await self._project(request, "completed" if reason == "none" else "failed")
        self._current = CalibrationAdmission(request=request, phase="closed")
        return CalibrationTaskResult(
            task_id=request.task.task_id, observations=tuple(observations), stop_reason=reason
        )

    @workflow.query(name=CALIBRATION_QUERY)
    def admission(self) -> CalibrationAdmission | None:
        return self._current
