"""Real SDK subject admission/Replay probe, not the formal Task approval lifecycle.

The production Query/verifier and subject writer run. SQL/IAM/blob and the checked
plan source are explicit doubles. No real model, PostgreSQL or human decision runs.
"""

import asyncio
from datetime import timedelta
from pathlib import Path
from typing import cast

import pytest
from gridcrew_application.model_execution import NativeTaskAgentPlanVerifier
from gridcrew_contracts.task_agent import TaskAgentDecisionRequest, TaskAgentPlanAdmission
from gridcrew_contracts.task_agent_approval import (
    TaskAgentApprovalOpenRequest,
    TaskAgentApprovalReference,
    task_agent_approval_open_checksum,
)
from gridcrew_temporal_workflows import DATA_CONVERTER, DigitalEmployeeTaskWorkflow
from gridcrew_temporal_workflows.activity_policy import activity_options
from gridcrew_temporal_workflows.constants import (
    TASK_CONTROL_TASK_QUEUE,
    TASK_WORKFLOW_NAME,
    TASK_WORKFLOW_TASK_QUEUE,
)
from gridcrew_temporal_workflows.task_agent import (
    APPROVAL_OPEN_ADMISSION_QUERY,
    PREPARE_APPROVAL,
    TaskAgentQueryState,
)
from gridcrew_temporal_workflows.task_agent_execution import TemporalTaskAgentApprovalOpenVerifier
from temporalio import activity, workflow
from temporalio.client import Client, WorkflowFailureError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

with workflow.unsafe.imports_passed_through():
    from gridcrew_persistence.task_agent_plans import SqlTaskAgentPlanReader
    from gridcrew_worker_tool.task_agent_approval_opening import TaskAgentApprovalOpenActivities

    from tests.fixtures.m3_approval_subject import ApprovalSubjectFixture

BUILD = "gridcrew-m2-file-verifier-v1"


@pytest.fixture
def subject_temporal_cache() -> str:
    return str(Path(".tools/temporal-test-server").absolute())


@workflow.defn(name=TASK_WORKFLOW_NAME)
class ApprovalSubjectProbe:
    def __init__(self) -> None:
        self._phase, self._closing = "initializing", False
        self._agent_query = TaskAgentQueryState()

    @workflow.run
    async def run(self, request: TaskAgentApprovalOpenRequest) -> TaskAgentApprovalReference:
        s = self._agent_query
        self._phase = "preparing_agent_approval"
        s.approval_open_checksum = task_agent_approval_open_checksum(request)
        s.approval_open_activity_id = "approval-subject-probe"
        s.approval_open_deadline = request.decision.inputs.deadline
        s.approval_open_generation = request.decision.inputs.context.run_generation
        try:
            result: TaskAgentApprovalReference = await workflow.execute_activity(
                PREPARE_APPROVAL,
                request,
                result_type=TaskAgentApprovalReference,
                activity_id=s.approval_open_activity_id,
                task_queue=TASK_CONTROL_TASK_QUEUE,
                **activity_options("verification", hardened=True, legacy_heartbeat=True),
                cancellation_type=workflow.ActivityCancellationType.WAIT_CANCELLATION_COMPLETED,
            )
            return result
        finally:
            s.approval_open_checksum, s.approval_open_activity_id = None, None
            s.approval_open_deadline, s.approval_open_generation = None, None
            self._phase = "complete"

    @workflow.query(name=APPROVAL_OPEN_ADMISSION_QUERY)
    def subject_admission(self) -> TaskAgentPlanAdmission:
        return DigitalEmployeeTaskWorkflow._agent_control_admission(
            cast(DigitalEmployeeTaskWorkflow, self), "approval_open", "preparing_agent_approval"
        )


class NativePlanPort:
    def __init__(
        self, f: ApprovalSubjectFixture, native: NativeTaskAgentPlanVerifier | None = None
    ) -> None:
        self.f, self.native = f, native

    def with_native(self, native: NativeTaskAgentPlanVerifier) -> "NativePlanPort":
        return NativePlanPort(self.f, native)

    async def read_checked(self, request: TaskAgentDecisionRequest):  # type: ignore[no-untyped-def]
        from gridcrew_contracts.model_execution import ModelExecutionBinding

        assert self.native is not None
        binding = ModelExecutionBinding(
            namespace=self.f.chain.namespace,
            workflow_id=self.f.chain.workflow_id,
            run_id=self.f.chain.current_run_id,
            run_generation=1,
            workflow_type=TASK_WORKFLOW_NAME,
            workflow_task_queue=TASK_WORKFLOW_TASK_QUEUE,
            workflow_build_id=BUILD,
        )
        await self.native.verify(binding, request)
        return self.f.probe_checked_plan


class SubjectActivity:
    def __init__(self, client: Client, f: ApprovalSubjectFixture, mode: str) -> None:
        self.client, self.f, self.mode = client, f, mode
        self.entered = asyncio.Event()
        self.calls = 0

    @activity.defn(name=PREPARE_APPROVAL)
    async def prepare(self, request: TaskAgentApprovalOpenRequest) -> TaskAgentApprovalReference:
        activity.heartbeat()
        info = activity.info()
        assert info.workflow_id and info.workflow_run_id
        self.f.chain.namespace, self.f.chain.workflow_id, self.f.chain.current_run_id = (
            info.namespace,
            info.workflow_id,
            info.workflow_run_id,
        )
        self.f.run.run_id = info.workflow_run_id
        self.f.subject_preparer.native = TemporalTaskAgentApprovalOpenVerifier(self.client)
        self.f.subject_preparer.plans = cast(SqlTaskAgentPlanReader, NativePlanPort(self.f))
        self.entered.set()
        if self.mode == "cancel":
            while True:
                activity.heartbeat()
                await asyncio.sleep(0.02)
        if self.mode == "tamper":
            request = request.model_copy(update={"plan_checksum": "f" * 64})
        result = await TaskAgentApprovalOpenActivities(self.f.subject_preparer).prepare_approval(
            request
        )
        self.calls += 1
        return result


@pytest.mark.parametrize("mode", ["exact", "tamper", "cancel"])
async def test_native_subject_preparation_gate_and_replay(
    mode: str, subject_temporal_cache: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = await ApprovalSubjectFixture.create(monkeypatch)
    f.probe_checked_plan = await f.plan_reader.read_checked(f.decision_request)
    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=DATA_CONVERTER, download_dest_dir=subject_temporal_cache
    ) as env:
        probe = SubjectActivity(env.client, f, mode)
        async with (
            Worker(
                env.client,
                task_queue=TASK_WORKFLOW_TASK_QUEUE,
                workflows=[ApprovalSubjectProbe],
                build_id="software-sdk-worker-distinct-v1",
            ),
            Worker(
                env.client,
                task_queue=TASK_CONTROL_TASK_QUEUE,
                activities=[probe.prepare],
                max_heartbeat_throttle_interval=timedelta(milliseconds=20),
            ),
        ):
            handle = await env.client.start_workflow(
                ApprovalSubjectProbe.run,
                f.request,
                id="approval-subject-" + f.task.id.hex,
                task_queue=TASK_WORKFLOW_TASK_QUEUE,
            )
            await asyncio.wait_for(probe.entered.wait(), timeout=8)
            if mode == "cancel":
                await handle.cancel()
            if mode == "exact":
                result = await asyncio.wait_for(handle.result(), timeout=10)
                assert result.operation_id in f.subject_operations and probe.calls == 1
            else:
                with pytest.raises(WorkflowFailureError):
                    await asyncio.wait_for(handle.result(), timeout=10)
                assert not f.subject_operations and probe.calls == 0
            history = await handle.fetch_history()
        before = len(f.subject_operations), len(f.usage_events), probe.calls
        await Replayer(
            workflows=[ApprovalSubjectProbe], data_converter=DATA_CONVERTER
        ).replay_workflow(history)
        assert before == (len(f.subject_operations), len(f.usage_events), probe.calls)
        assert (
            "parameters_json" not in history.to_json() and "arguments_json" not in history.to_json()
        )
