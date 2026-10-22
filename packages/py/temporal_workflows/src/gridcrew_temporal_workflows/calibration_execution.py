"""Native activity, open exact Task/parent and pending attempt proof for calibration only."""

import asyncio
from datetime import UTC, datetime, timedelta

from gridcrew_contracts.model_calibration import (
    CALIBRATION_ACTIVITY,
    CALIBRATION_PACK_QUERY,
    CALIBRATION_PROJECT,
    CALIBRATION_QUERY,
    CALIBRATION_QUEUE,
    CALIBRATION_TASK_WORKFLOW,
    CALIBRATION_WORKFLOW,
    CalibrationAdmission,
    CalibrationNativeContext,
    CalibrationPackAdmission,
    CalibrationProbe,
    CalibrationTaskRequest,
    calibration_workflow_id,
)
from temporalio import activity
from temporalio.api.enums.v1 import PendingActivityState
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.common import QueryRejectCondition


class TemporalCalibrationVerifier:
    def __init__(self, client: Client) -> None:
        self.client = client

    async def verify(
        self,
        request: CalibrationTaskRequest,
        probe: CalibrationProbe | None,
    ) -> CalibrationNativeContext:
        if not activity.in_activity():
            raise ValueError("calibration.native_activity_required")
        info = activity.info()
        plan = request.plan
        parent_id = calibration_workflow_id(plan.tenant_id, plan.run_id)
        task_workflow_id = f"{parent_id}-{request.task.task_id.hex}"
        expected_activity = CALIBRATION_ACTIVITY if probe is not None else CALIBRATION_PROJECT
        if (
            info.is_local
            or not info.task_token
            or info.activity_type != expected_activity
            or info.task_queue != CALIBRATION_QUEUE
            or info.workflow_type != CALIBRATION_TASK_WORKFLOW
            or info.workflow_id != task_workflow_id
            or info.workflow_namespace != self.client.namespace
            or info.namespace != self.client.namespace
            or activity.is_worker_shutdown()
            or (
                probe is not None
                and (
                    info.attempt != 1
                    or (info.retry_policy is not None and info.retry_policy.maximum_attempts != 1)
                    or activity.is_cancelled()
                    or datetime.now(UTC) >= probe.deadline
                    or info.activity_id != f"probe-{probe.number}"
                    or info.start_to_close_timeout != timedelta(seconds=70)
                    or info.schedule_to_close_timeout != timedelta(seconds=70)
                    or info.heartbeat_timeout != timedelta(seconds=10)
                )
            )
            or (
                probe is None
                and (
                    not 1 <= info.attempt <= 3
                    or (info.retry_policy is not None and info.retry_policy.maximum_attempts != 3)
                    or info.start_to_close_timeout != timedelta(seconds=15)
                    or info.schedule_to_close_timeout != timedelta(seconds=30)
                )
            )
        ):
            raise ValueError("calibration.native_activity_differs")
        handle = self.client.get_workflow_handle(task_workflow_id, run_id=info.workflow_run_id)
        async with asyncio.timeout(6):
            state = await handle.query(
                CALIBRATION_QUERY,
                result_type=CalibrationAdmission,
                reject_condition=QueryRejectCondition.NOT_OPEN,
                rpc_timeout=timedelta(seconds=2),
            )
            description = await handle.describe(rpc_timeout=timedelta(seconds=2))
            if (
                state.request != request
                or state.probe != probe
                or (
                    probe is not None
                    and (state.activity_id != info.activity_id or state.phase != "probe")
                )
                or (
                    probe is None
                    and (
                        state.phase not in {"starting", "stopping"}
                        or info.activity_id
                        not in {
                            "project-started",
                            "project-completed",
                            "project-failed",
                            "project-cancelled",
                        }
                    )
                )
                or description.id != task_workflow_id
                or description.run_id != info.workflow_run_id
                or description.namespace != self.client.namespace
                or description.workflow_type != CALIBRATION_TASK_WORKFLOW
                or description.task_queue != CALIBRATION_QUEUE
                or description.status != WorkflowExecutionStatus.RUNNING
                or description.parent_id != parent_id
                or not description.parent_run_id
            ):
                raise ValueError("calibration.native_task_permission_differs")
            parent = self.client.get_workflow_handle(parent_id, run_id=description.parent_run_id)
            pack = await parent.query(
                CALIBRATION_PACK_QUERY,
                result_type=CalibrationPackAdmission,
                reject_condition=QueryRejectCondition.NOT_OPEN,
                rpc_timeout=timedelta(seconds=2),
            )
            root = await parent.describe(rpc_timeout=timedelta(seconds=2))
            if (
                pack.plan_checksum,
                pack.task_id,
                root.status,
                root.workflow_type,
                root.task_queue,
                root.parent_id,
            ) != (
                plan.checksum,
                request.task.task_id,
                WorkflowExecutionStatus.RUNNING,
                CALIBRATION_WORKFLOW,
                CALIBRATION_QUEUE,
                None,
            ):
                raise ValueError("calibration.native_pack_permission_differs")
            pending = [
                p
                for p in description.raw_description.pending_activities
                if p.activity_id == info.activity_id
            ]
            # SDK Info may omit retry_policy. The exact native pending attempt below
            # must still report the required maximum; absence never supplies a default.
            if len(pending) != 1 or (
                pending[0].activity_type.name,
                pending[0].attempt,
                pending[0].maximum_attempts,
                pending[0].paused,
                pending[0].state,
            ) != (
                expected_activity,
                info.attempt,
                1 if probe is not None else 3,
                False,
                PendingActivityState.PENDING_ACTIVITY_STATE_STARTED,
            ):
                raise ValueError("calibration.native_attempt_not_pending")
        if probe is not None and (activity.is_cancelled() or datetime.now(UTC) >= probe.deadline):
            raise ValueError("calibration.native_send_permission_expired")
        return CalibrationNativeContext(
            self.client.namespace, task_workflow_id, info.workflow_run_id, parent_id
        )
