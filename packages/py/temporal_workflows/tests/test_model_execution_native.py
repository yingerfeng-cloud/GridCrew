"""Actual SDK execution-proof probes; not GridCrew Task/PG/model/provider acceptance."""

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal
from uuid import uuid4

import pytest
from temporalio import activity, workflow
from temporalio.client import Client, WorkflowExecutionStatus, WorkflowFailureError
from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

with workflow.unsafe.imports_passed_through():
    from gridcrew_contracts.assembly import FrozenContract
    from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
    from gridcrew_contracts.model_execution import (
        ModelActivityAdmission,
        ModelExecutionBinding,
        ModelExecutionProofRejected,
    )
    from gridcrew_temporal_workflows import DATA_CONVERTER
    from gridcrew_temporal_workflows.model_execution import (
        COGNITIVE_ACTIVITY_NAME,
        COGNITIVE_TASK_QUEUE,
        MODEL_ADMISSION_QUERY,
        TemporalModelExecutionVerifier,
    )
    from gridcrew_worker_agent.model_admission_recovery import (
        RestartTolerantModelExecutionVerifier,
        RestartTolerantRemainingModelExecutionVerifier,
    )

    from tests.fixtures.m3_model_call_inputs import inputs

WORKFLOW_QUEUE = "gridcrew.software.model-execution-proof"
PROBE_BUILD = "gridcrew.software.model-proof-v1"


class ProbeRequest(FrozenContract):
    request: ModelCallRequest
    scenario: Literal[
        "current", "changed_input", "retry", "cancel", "send_window", "remaining_send_window"
    ]


@workflow.defn(name="GridCrewSoftwareModelExecutionProofWorkflow")
class NativeProofWorkflow:
    @workflow.run
    async def run(self, request: ProbeRequest) -> str:
        self._request = request
        result = await workflow.execute_activity(
            COGNITIVE_ACTIVITY_NAME,
            request,
            activity_id="cognitive-step",
            result_type=str,
            task_queue=COGNITIVE_TASK_QUEUE,
            start_to_close_timeout=timedelta(
                seconds=90 if request.scenario in {"send_window", "remaining_send_window"} else 30
            ),
            schedule_to_close_timeout=timedelta(
                seconds=180 if request.scenario in {"send_window", "remaining_send_window"} else 60
            ),
            heartbeat_timeout=timedelta(seconds=10),
            retry_policy=RetryPolicy(
                initial_interval=timedelta(milliseconds=1), maximum_attempts=2
            ),
            cancellation_type=workflow.ActivityCancellationType.WAIT_CANCELLATION_COMPLETED,
        )

        if not isinstance(result, str):
            raise TypeError("software probe returned an unexpected result")
        return result

    @workflow.query(name=MODEL_ADMISSION_QUERY)
    def admission(self) -> ModelActivityAdmission:
        data = self._request.request.model_dump(
            exclude={"call_key", "request_hash", "budget_reservation_id"}
        )
        if self._request.scenario == "changed_input":
            data["context"]["input_digest"] = "f" * 64
        return ModelActivityAdmission(
            phase="model_step",
            inputs=ModelCallInputs.model_validate(data),
            activity_id="cognitive-step",
            workflow_build_id=PROBE_BUILD,
            cancel_requested=False,
        )


@workflow.defn(name="GridCrewSoftwareNoModelAdmissionWorkflow")
class NoAdmissionWorkflow:
    @workflow.run
    async def run(self, request: ProbeRequest) -> str:
        result = await workflow.execute_activity(
            COGNITIVE_ACTIVITY_NAME,
            request,
            activity_id="cognitive-step",
            result_type=str,
            task_queue=COGNITIVE_TASK_QUEUE,
            start_to_close_timeout=timedelta(seconds=30),
            schedule_to_close_timeout=timedelta(seconds=60),
            heartbeat_timeout=timedelta(seconds=10),
            retry_policy=RetryPolicy(maximum_attempts=1),
        )
        if not isinstance(result, str):
            raise TypeError("software probe returned an unexpected result")
        return result


class NativeProofActivities:
    def __init__(self, client: Client) -> None:
        self.client = client
        self.events: list[str] = []
        self.retry_limits: list[int | None] = []
        self.started, self.finished = asyncio.Event(), asyncio.Event()

    @activity.defn(name=COGNITIVE_ACTIVITY_NAME)
    async def check(self, request: ProbeRequest) -> str:
        info = activity.info()
        self.retry_limits.append(info.retry_policy.maximum_attempts if info.retry_policy else None)
        assert info.workflow_id and info.workflow_run_id and info.workflow_type
        binding = ModelExecutionBinding(
            namespace=self.client.namespace,
            workflow_id=info.workflow_id,
            run_id=info.workflow_run_id,
            run_generation=1,
            workflow_type=info.workflow_type,
            workflow_task_queue=WORKFLOW_QUEUE,
            workflow_build_id=PROBE_BUILD,
        )
        if request.scenario == "cancel":
            self.started.set()
            try:
                while not activity.is_cancelled():
                    activity.heartbeat({"phase": "native-proof-cancel-probe"})
                    try:
                        await asyncio.wait_for(activity.wait_for_cancelled(), timeout=0.05)
                    except TimeoutError:
                        continue
            except asyncio.CancelledError:
                pass
        try:
            verifier = TemporalModelExecutionVerifier(self.client)
            if request.scenario in {"current", "retry"}:
                verifier = RestartTolerantModelExecutionVerifier(self.client)
            await verifier.verify(binding, request.request)
            if request.scenario == "remaining_send_window":
                # Actual SDK wall time and heartbeats, not a forged activity.Info.
                # No provider or HTTP transport is installed in this software probe.
                for _ in range(22):
                    activity.heartbeat({"phase": "software-input-preparation"})
                    await asyncio.sleep(1)
                with pytest.raises(
                    ModelExecutionProofRejected, match="insufficient_native_send_window"
                ):
                    await verifier.send_window(binding, request.request)
                verifier = RestartTolerantRemainingModelExecutionVerifier(self.client)
                window = await verifier.send_window(binding, request.request)
                assert window.profile == "gridcrew.model.native-send-window.v2"
                assert window.start_deadline == info.started_time + timedelta(seconds=90)
                assert window.schedule_deadline == info.scheduled_time + timedelta(seconds=180)
                assert (
                    0 < window.transport_seconds(request.request.deadline, datetime.now(UTC)) < 60
                )
            if request.scenario == "send_window":
                window = await verifier.send_window(binding, request.request)
                assert window.activity_id == info.activity_id and window.binding == binding
                assert window.scheduled_at == info.scheduled_time
                assert window.started_at == info.started_time
        except ModelExecutionProofRejected as error:
            self.events.append(str(error))
            self.finished.set()
            if activity.is_cancelled():
                raise asyncio.CancelledError from None
            return "rejected"
        self.events.append(f"verified.attempt.{info.attempt}")
        if request.scenario == "retry" and info.attempt == 1:
            raise ApplicationError(
                "software probe injects one failure before retry", type="NativeProbeRetry"
            )
        return "verified"


def request(
    scenario: Literal[
        "current", "changed_input", "retry", "cancel", "send_window", "remaining_send_window"
    ],
) -> ProbeRequest:
    data = inputs().model_copy(update={"deadline": datetime.now(UTC) + timedelta(minutes=5)})
    return ProbeRequest(
        request=ModelCallRequest(
            **data.model_dump(),
            call_key="software.call",
            request_hash="a" * 64,
            budget_reservation_id=uuid4(),
        ),
        scenario=scenario,
    )


@pytest.fixture
def temporal_test_server_cache() -> str:
    cache = Path(".tools/temporal-test-server").resolve()
    cache.mkdir(parents=True, exist_ok=True)
    return str(cache)


async def test_native_query_pending_attempt_input_change_retry_cancellation_and_replay(
    temporal_test_server_cache: str,
) -> None:
    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=DATA_CONVERTER, download_dest_dir=temporal_test_server_cache
    ) as environment:
        # This proof compares trusted server timestamps to wall time; keep the
        # test server clock locked instead of auto-skipping between workflows.
        with environment.auto_time_skipping_disabled():
            activities = NativeProofActivities(environment.client)
            async with (
                Worker(
                    environment.client,
                    task_queue=WORKFLOW_QUEUE,
                    workflows=[NativeProofWorkflow, NoAdmissionWorkflow],
                    build_id=PROBE_BUILD,
                ),
                Worker(
                    environment.client,
                    task_queue=COGNITIVE_TASK_QUEUE,
                    activities=[activities.check],
                    max_heartbeat_throttle_interval=timedelta(milliseconds=50),
                ),
            ):
                positive = await environment.client.start_workflow(
                    NativeProofWorkflow.run,
                    request("current"),
                    id="model-proof-" + uuid4().hex,
                    task_queue=WORKFLOW_QUEUE,
                )
                assert await positive.result() == "verified", (
                    activities.events,
                    activities.retry_limits,
                )
                assert activities.events == ["verified.attempt.1"]
                history = await positive.fetch_history()
                sending = await environment.client.start_workflow(
                    NativeProofWorkflow.run,
                    request("send_window"),
                    id="model-send-window-" + uuid4().hex,
                    task_queue=WORKFLOW_QUEUE,
                )
                assert await sending.result() == "verified", activities.events
                send_history = await sending.fetch_history()
                remaining = await environment.client.start_workflow(
                    NativeProofWorkflow.run,
                    request("remaining_send_window"),
                    id="model-remaining-window-" + uuid4().hex,
                    task_queue=WORKFLOW_QUEUE,
                )
                assert await remaining.result() == "verified", activities.events
                remaining_history = await remaining.fetch_history()
                changed = await environment.client.execute_workflow(
                    NativeProofWorkflow.run,
                    request("changed_input"),
                    id="model-proof-" + uuid4().hex,
                    task_queue=WORKFLOW_QUEUE,
                )
                assert (
                    changed == "rejected"
                    and activities.events[-1] == "model.execution.step_mismatch"
                )
                unavailable = await environment.client.execute_workflow(
                    NoAdmissionWorkflow.run,
                    request("current"),
                    id="model-proof-" + uuid4().hex,
                    task_queue=WORKFLOW_QUEUE,
                )
                assert unavailable == "rejected"
                assert activities.events[-1] == "model.execution.native_unavailable"
                retried = await environment.client.execute_workflow(
                    NativeProofWorkflow.run,
                    request("retry"),
                    id="model-proof-" + uuid4().hex,
                    task_queue=WORKFLOW_QUEUE,
                )
                assert retried == "verified" and activities.events[-2:] == [
                    "verified.attempt.1",
                    "verified.attempt.2",
                ]
                activities.finished.clear()
                cancelled = await environment.client.start_workflow(
                    NativeProofWorkflow.run,
                    request("cancel"),
                    id="model-proof-" + uuid4().hex,
                    task_queue=WORKFLOW_QUEUE,
                )
                await asyncio.wait_for(activities.started.wait(), timeout=5)
                await cancelled.cancel()
                await asyncio.wait_for(activities.finished.wait(), timeout=5)
                with pytest.raises(WorkflowFailureError):
                    await cancelled.result()
                assert (await cancelled.describe()).status == WorkflowExecutionStatus.CANCELED
                assert activities.events[-1] == "model.execution.native_context_mismatch"
            before = tuple(activities.events)
            await Replayer(
                workflows=[NativeProofWorkflow], data_converter=DATA_CONVERTER
            ).replay_workflow(history)
            await Replayer(
                workflows=[NativeProofWorkflow], data_converter=DATA_CONVERTER
            ).replay_workflow(send_history)
            await Replayer(
                workflows=[NativeProofWorkflow], data_converter=DATA_CONVERTER
            ).replay_workflow(remaining_history)
            assert tuple(activities.events) == before
