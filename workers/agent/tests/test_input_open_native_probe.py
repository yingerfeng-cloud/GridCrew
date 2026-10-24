"""Real SDK opening admission/Replay probe; not the formal Task human-wait workflow.

Only native control verification is real here. The opening store is an explicit
in-memory probe; model, database, human submission and continuation are not claimed.
"""

import asyncio
from datetime import timedelta
from pathlib import Path
from typing import cast

import pytest
from gridcrew_contracts import OpenInputRequestInput
from gridcrew_contracts.model_execution import ModelExecutionBinding, ModelExecutionProofRejected
from gridcrew_contracts.task_agent_input_opening import (
    TaskAgentInputOpenAdmission,
    TaskAgentInputOpenRequest,
    task_agent_input_open_checksum,
)
from gridcrew_temporal_workflows import DATA_CONVERTER, DigitalEmployeeTaskWorkflow
from gridcrew_temporal_workflows.activity_policy import activity_options
from gridcrew_temporal_workflows.constants import (
    TASK_CONTROL_TASK_QUEUE,
    TASK_WORKFLOW_BUILD,
    TASK_WORKFLOW_NAME,
    TASK_WORKFLOW_TASK_QUEUE,
)
from gridcrew_temporal_workflows.task_agent import (
    INPUT_OPEN_ADMISSION_QUERY,
    OPEN_INPUT,
    TaskAgentQueryState,
)
from gridcrew_temporal_workflows.task_agent_execution import TemporalTaskAgentInputOpenVerifier
from temporalio import activity, workflow
from temporalio.client import Client, WorkflowExecutionStatus, WorkflowFailureError
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

with workflow.unsafe.imports_passed_through():
    from tests.fixtures.m3_task_input_opening import InputOpeningFixture

BUILD = "software-input-open-probe"


@pytest.fixture
def opening_temporal_cache() -> str:
    return str(Path(".tools/temporal-test-server").absolute())


@workflow.defn(name=TASK_WORKFLOW_NAME)
class InputOpeningProbe:
    def __init__(self) -> None:
        self._phase, self._closing = "initializing", False
        self._agent_query = TaskAgentQueryState()

    @workflow.run
    async def run(self, request: TaskAgentInputOpenRequest) -> OpenInputRequestInput:
        state = self._agent_query
        self._phase = "opening_agent_input"
        state.input_open_checksum = task_agent_input_open_checksum(request)
        state.input_open_activity_id = "input-open-probe-r1"
        state.input_open_deadline = request.decision.inputs.deadline
        state.input_open_generation = request.decision.inputs.context.run_generation
        try:
            result: OpenInputRequestInput = await workflow.execute_activity(
                OPEN_INPUT,
                request,
                result_type=OpenInputRequestInput,
                task_queue=TASK_CONTROL_TASK_QUEUE,
                activity_id=state.input_open_activity_id,
                **activity_options("verification", hardened=True, legacy_heartbeat=True),
            )
            return result
        finally:
            state.input_open_checksum, state.input_open_activity_id = None, None
            state.input_open_deadline, state.input_open_generation = None, None
            self._phase = "complete"

    @workflow.query(name=INPUT_OPEN_ADMISSION_QUERY)
    def opening_admission(self) -> TaskAgentInputOpenAdmission:
        # Exercise the actual Task Query method, with a deliberately small probe state.
        return DigitalEmployeeTaskWorkflow.agent_input_open_admission(
            cast(DigitalEmployeeTaskWorkflow, self)
        )


class OpeningActivityProbe:
    def __init__(self, client: Client, tamper: bool) -> None:
        self.client, self.tamper = client, tamper
        self.accepted_frames = 0

    @activity.defn(name=OPEN_INPUT)
    async def open(self, request: TaskAgentInputOpenRequest) -> OpenInputRequestInput:
        activity.heartbeat()
        info = activity.info()
        assert info.workflow_id and info.workflow_run_id and info.workflow_type
        binding = ModelExecutionBinding(
            namespace=info.namespace,
            workflow_id=info.workflow_id,
            run_id=info.workflow_run_id,
            run_generation=request.decision.inputs.context.run_generation,
            workflow_type=info.workflow_type,
            workflow_task_queue=TASK_WORKFLOW_TASK_QUEUE,
            workflow_build_id=TASK_WORKFLOW_BUILD,
        )
        if self.tamper:
            request = request.model_copy(update={"plan_checksum": "f" * 64})
        try:
            await TemporalTaskAgentInputOpenVerifier(self.client).verify(binding, request)
        except ModelExecutionProofRejected:
            raise ApplicationError(
                "Opening probe rejected", type="GridCrewInvalidTaskFact", non_retryable=True
            ) from None
        self.accepted_frames += 1
        return request.opened_input()


@pytest.mark.parametrize("tamper", [False, True], ids=["exact_frame", "changed_frame"])
async def test_sdk_opening_query_pending_attempt_and_replay_without_repeating_probe(
    tamper: bool,
    opening_temporal_cache: str,
) -> None:
    f = await InputOpeningFixture().initialize("expected_size_bytes")
    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=DATA_CONVERTER,
        download_dest_dir=opening_temporal_cache,
    ) as env:
        probe = OpeningActivityProbe(env.client, tamper)
        async with (
            Worker(
                env.client,
                task_queue=TASK_WORKFLOW_TASK_QUEUE,
                workflows=[InputOpeningProbe],
                build_id=BUILD,
            ),
            Worker(
                env.client,
                task_queue=TASK_CONTROL_TASK_QUEUE,
                activities=[probe.open],
                max_heartbeat_throttle_interval=timedelta(milliseconds=20),
            ),
        ):
            handle = await env.client.start_workflow(
                InputOpeningProbe.run,
                f.open_request,
                id="input-opening-probe-" + f.task.id.hex,
                task_queue=TASK_WORKFLOW_TASK_QUEUE,
            )
            if tamper:
                with pytest.raises(WorkflowFailureError):
                    await asyncio.wait_for(handle.result(), timeout=10)
                assert probe.accepted_frames == 0
                assert (await handle.describe()).status == WorkflowExecutionStatus.FAILED
            else:
                assert (
                    await asyncio.wait_for(handle.result(), timeout=10)
                    == f.open_request.opened_input()
                )
                assert probe.accepted_frames == 1
            history = await handle.fetch_history()
            assert (
                "arguments_json" not in history.to_json()
                and "synthetic-private" not in history.to_json()
            )
        before = probe.accepted_frames
        await Replayer(
            workflows=[InputOpeningProbe], data_converter=DATA_CONVERTER
        ).replay_workflow(history)
        assert probe.accepted_frames == before
