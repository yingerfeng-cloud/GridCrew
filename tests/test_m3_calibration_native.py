"""Owned local Temporal software probes; no PostgreSQL, app preview or model request."""

import asyncio
import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from gridcrew_contracts.gateways import TokenUsage
from gridcrew_contracts.model_calibration import (
    CALIBRATION_ACTIVITY,
    CALIBRATION_BUILD,
    CALIBRATION_PROJECT,
    CALIBRATION_QUEUE,
    CalibrationObservation,
    CalibrationPlan,
    CalibrationProbe,
    CalibrationProjection,
    CalibrationTaskRequest,
    calibration_workflow_id,
)
from gridcrew_temporal_workflows import DATA_CONVERTER
from gridcrew_temporal_workflows.calibration_execution import TemporalCalibrationVerifier
from gridcrew_temporal_workflows.model_calibration import (
    ModelCalibrationTaskWorkflow,
    ModelCalibrationWorkflow,
)
from temporalio import activity
from temporalio.client import Client, WorkflowExecutionStatus, WorkflowFailureError
from temporalio.common import WorkflowIDReusePolicy
from temporalio.exceptions import ApplicationError, WorkflowAlreadyStartedError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

from tests.fixtures.m3_calibration import plan


class NativeActivities:
    def __init__(self, client: Client, p: CalibrationPlan, mode: str) -> None:
        self.client, self.plan, self.mode = client, p, mode
        self.events: list[tuple[str, str, int]] = []
        self.projections: list[tuple[str, str]] = []
        self.runtime_details: list[dict[str, object]] = []
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()

    @activity.defn(name=CALIBRATION_PROJECT)
    async def project(self, value: CalibrationProjection) -> None:
        info = activity.info()
        self.runtime_details.append(
            {
                "activity": info.activity_type,
                "attempt": info.attempt,
                "maximum_attempts": info.retry_policy.maximum_attempts
                if info.retry_policy
                else None,
                "start_to_close": str(info.start_to_close_timeout),
                "schedule_to_close": str(info.schedule_to_close_timeout),
                "workflow_type": info.workflow_type,
                "workflow_id": info.workflow_id,
                "expected_workflow_id": calibration_workflow_id(
                    value.request.plan.tenant_id, value.request.plan.run_id
                )
                + "-"
                + value.request.task.task_id.hex,
                "namespace": info.namespace,
                "workflow_namespace": info.workflow_namespace,
                "client_namespace": self.client.namespace,
                "queue": info.task_queue,
                "is_local": info.is_local,
                "is_worker_shutdown": activity.is_worker_shutdown(),
            }
        )
        await TemporalCalibrationVerifier(self.client).verify(value.request, None)
        self.projections.append((str(value.request.task.task_id), value.state))
        if value.state == "cancelled":
            self.cancelled.set()

    @activity.defn(name=CALIBRATION_ACTIVITY)
    async def probe(self, probe: CalibrationProbe) -> CalibrationObservation:
        request = CalibrationTaskRequest(
            plan=self.plan, task=next(t for t in self.plan.tasks if t.task_id == probe.task_id)
        )
        native = await TemporalCalibrationVerifier(self.client).verify(request, probe)
        self.events.append((native.workflow_id, str(probe.task_id), activity.info().attempt))
        activity.heartbeat("software-calibration-proof")
        if self.mode == "cancel":
            self.started.set()
            while True:
                activity.heartbeat("software-cancellation-proof")
                await asyncio.sleep(0.05)
        if self.mode == "fail":
            raise ApplicationError("software injected Activity failure", non_retryable=False)
        return CalibrationObservation(
            probe=probe,
            input_evidence_id=uuid4(),
            output_evidence_id=uuid4(),
            response_checksum=hashlib.sha256(b"software-observation-only").hexdigest(),
            observed_at=datetime.now(UTC),
            usage=TokenUsage(input_tokens=31, output_tokens=5),
            # The 'none' branch is an explicitly injected workflow scheduling fixture;
            # production observe_calibration never certifies framing with this counter.
            stop_reason="none" if self.mode == "all-software" else "framing_unverified",
        )


@pytest.fixture
def calibration_temporal_binary() -> str:
    path = Path(".tools/temporal-test-server/temporal-test-server-sdk-python-1.30.0").resolve()
    assert path.is_file(), "prepare the pinned owned Temporal software server first"
    return str(path)


@pytest.mark.parametrize("mode,expected_sends", [("all-software", 8), ("framing", 1), ("fail", 1)])
async def test_native_bounds_stop_no_activity_retry_and_replay(
    mode: str, expected_sends: int, calibration_temporal_binary: str
) -> None:
    p = plan()
    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=DATA_CONVERTER,
        test_server_existing_path=calibration_temporal_binary,
    ) as environment:
        activities = NativeActivities(environment.client, p, mode)
        async with Worker(
            environment.client,
            task_queue=CALIBRATION_QUEUE,
            workflows=[ModelCalibrationWorkflow, ModelCalibrationTaskWorkflow],
            activities=[activities.project, activities.probe],
            build_id=CALIBRATION_BUILD,
            max_heartbeat_throttle_interval=timedelta(milliseconds=50),
        ):
            handle = await environment.client.start_workflow(
                ModelCalibrationWorkflow.run,
                p,
                id=calibration_workflow_id(p.tenant_id, p.run_id),
                task_queue=CALIBRATION_QUEUE,
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
            )
            result = await asyncio.wait_for(handle.result(), timeout=60)
            if len(activities.events) != expected_sends:
                pytest.fail(json.dumps(activities.runtime_details[0], sort_keys=True))
            assert len(result.results) == len(p.tasks)
            assert all(attempt == 1 for _, _, attempt in activities.events)
            assert result.metering_status == "unverified"
            assert all((str(t.task_id), "started") in activities.projections for t in p.tasks)
            assert (await handle.describe()).status == WorkflowExecutionStatus.COMPLETED
            children = []
            for task in p.tasks:
                child = environment.client.get_workflow_handle(f"{handle.id}-{task.task_id.hex}")
                children.append(await child.fetch_history())
            parent = await handle.fetch_history()
            with pytest.raises(WorkflowAlreadyStartedError):
                await environment.client.start_workflow(
                    ModelCalibrationWorkflow.run,
                    p,
                    id=handle.id,
                    task_queue=CALIBRATION_QUEUE,
                    id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
                )
        before = tuple(activities.events)
        replayer = Replayer(
            workflows=[ModelCalibrationWorkflow, ModelCalibrationTaskWorkflow],
            data_converter=DATA_CONVERTER,
        )
        await replayer.replay_workflow(parent)
        for history in children:
            await replayer.replay_workflow(history)
        assert tuple(activities.events) == before


async def test_model_calibration_requires_native_activity_before_any_query() -> None:
    p = plan()
    with pytest.raises(ValueError, match="native_activity_required"):
        await TemporalCalibrationVerifier(None).verify(  # type: ignore[arg-type]
            CalibrationTaskRequest(plan=p, task=p.tasks[0]),
            None,
        )


@pytest.mark.parametrize("target", ["child", "parent"])
async def test_native_cancel_stops_later_probes_and_preserves_task_cleanup(
    target: str,
    calibration_temporal_binary: str,
) -> None:
    p = plan()
    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=DATA_CONVERTER,
        test_server_existing_path=calibration_temporal_binary,
    ) as environment:
        activities = NativeActivities(environment.client, p, "cancel")
        async with Worker(
            environment.client,
            task_queue=CALIBRATION_QUEUE,
            workflows=[ModelCalibrationWorkflow, ModelCalibrationTaskWorkflow],
            activities=[activities.project, activities.probe],
            build_id=CALIBRATION_BUILD,
            max_heartbeat_throttle_interval=timedelta(milliseconds=50),
        ):
            parent = await environment.client.start_workflow(
                ModelCalibrationWorkflow.run,
                p,
                id=calibration_workflow_id(p.tenant_id, p.run_id),
                task_queue=CALIBRATION_QUEUE,
            )
            await asyncio.wait_for(activities.started.wait(), timeout=10)
            child = environment.client.get_workflow_handle(f"{parent.id}-{p.tasks[0].task_id.hex}")
            await (child if target == "child" else parent).cancel()
            if target == "parent":
                with pytest.raises(WorkflowFailureError):
                    await asyncio.wait_for(parent.result(), timeout=10)
            else:
                result = await asyncio.wait_for(parent.result(), timeout=10)
                assert result.results[0].stop_reason == "cancelled"
            await asyncio.wait_for(activities.cancelled.wait(), timeout=5)
            assert (str(p.tasks[0].task_id), "cancelled") in activities.projections
            assert len(activities.events) == 1
            history = await child.fetch_history()
        await Replayer(
            workflows=[ModelCalibrationTaskWorkflow], data_converter=DATA_CONVERTER
        ).replay_workflow(history)
