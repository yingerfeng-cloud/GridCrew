"""Real original Task wait/Update/restart/resume/Replay; business infrastructure is doubled.

Opening and input command/acceptance use actual stores over explicit SQL/IAM/blob
doubles. Revision preparation, cognition, capability and delivery are bounded ports;
this is not real PostgreSQL, provider or full product acceptance.
"""

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from gridcrew_contracts import (
    CommandProcessingResult,
    CompensateTaskResult,
    InputCommandMessage,
    InspectTaskArtifactResult,
    OpenInputRequestInput,
    PrepareTaskActivityResult,
    RecordTaskResultInput,
    TaskWorkflowInput,
)
from gridcrew_contracts.cognition import CognitiveStepResult
from gridcrew_contracts.gateways import ModelCallInputs
from gridcrew_contracts.model_execution import ModelExecutionBinding
from gridcrew_contracts.task_agent import (
    TaskAgentBootstrap,
    TaskAgentDecisionRequest,
    TaskAgentDeliveryRequest,
    TaskAgentPlan,
    TaskAgentReceipt,
    TaskAgentStepRequest,
)
from gridcrew_contracts.task_agent_input_opening import TaskAgentInputOpenRequest
from gridcrew_contracts.task_agent_resume import TaskAgentResumeRequest
from gridcrew_temporal_workflows import DATA_CONVERTER, DigitalEmployeeTaskWorkflow, task_agent
from gridcrew_temporal_workflows.constants import (
    TASK_ACCEPT_INPUT_ACTIVITY_NAME,
    TASK_ARTIFACT_TASK_QUEUE,
    TASK_CONTROL_TASK_QUEUE,
    TASK_PREPARE_ACTIVITY_NAME,
    TASK_TIMEOUT_INPUT_ACTIVITY_NAME,
    TASK_TOOL_TASK_QUEUE,
    TASK_WORKFLOW_TASK_QUEUE,
)
from gridcrew_temporal_workflows.model_execution import (
    COGNITIVE_ACTIVITY_NAME,
    COGNITIVE_TASK_QUEUE,
)
from gridcrew_temporal_workflows.task_agent_execution import (
    TemporalTaskAgentInputOpenVerifier,
    TemporalTaskAgentResumeVerifier,
)
from temporalio import activity, workflow
from temporalio.client import Client, WorkflowExecutionStatus, WorkflowFailureError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

with workflow.unsafe.imports_passed_through():
    from gridcrew_persistence.models import (
        InputRequest,
        WorkflowExecutionChain,
        WorkflowExecutionRun,
    )

    from tests.fixtures.m3_task_input_opening import InputOpeningFixture
    from tests.fixtures.m3_task_plan import plan_request

BUILD = "software-task-input-wait"


@pytest.fixture
def wait_temporal_cache() -> str:
    return str(Path(".tools/temporal-test-server").absolute())


class WaitPorts:
    def __init__(self, client: Client, source: InputOpeningFixture, early: bool) -> None:
        self.client, self.f, self.early = client, source, early
        self.opened, self.release_response = asyncio.Event(), asyncio.Event()
        self.inputs: list[ModelCallInputs] = []
        self.resume_frames: list[TaskAgentResumeRequest] = []
        self.steps = self.deliveries = self.records = self.cleanups = 0
        self.tamper = False

    @activity.defn(name=TASK_PREPARE_ACTIVITY_NAME)
    async def prepare(self, request: TaskWorkflowInput) -> PrepareTaskActivityResult:
        activity.heartbeat()
        info = activity.info()
        assert info.workflow_id and info.workflow_run_id
        f = self.f
        chain, run = f.rows[WorkflowExecutionChain][0], f.rows[WorkflowExecutionRun][0]
        chain.namespace, chain.workflow_id, chain.current_run_id = (
            info.namespace,
            info.workflow_id,
            info.workflow_run_id,
        )
        chain.worker_build_id = run.worker_build_id = BUILD
        run.run_id = info.workflow_run_id
        f.binding = ModelExecutionBinding(
            namespace=info.namespace,
            workflow_id=info.workflow_id,
            run_id=info.workflow_run_id,
            run_generation=1,
            workflow_type=info.workflow_type or "",
            workflow_task_queue=TASK_WORKFLOW_TASK_QUEUE,
            workflow_build_id=BUILD,
        )
        f.opener._native = TemporalTaskAgentInputOpenVerifier(self.client)
        bootstrap = TaskAgentBootstrap(
            inputs=f.decision.inputs,
            capabilities=tuple(
                n.descriptor.reference
                for n in f.d.m.release.dependency_manifest.nodes
                if n.descriptor.reference.kind in {"skill", "tool"}
            ),
        )
        return PrepareTaskActivityResult(
            task_id=f.task.id,
            input_digest=f.task.input_digest,
            employee_release_checksum=f.decision.inputs.context.release.checksum,
            input_count=2,
            requester_principal_id=f.subject.principal_id,
            agent=bootstrap,
        )

    @activity.defn(name=COGNITIVE_ACTIVITY_NAME)
    async def model(self, inputs: ModelCallInputs) -> CognitiveStepResult:
        activity.heartbeat()
        self.inputs.append(inputs)
        return (
            self.f.decision.cognition
            if inputs.context.input_revision == 1
            else plan_request(inputs).cognition
        )

    @activity.defn(name=task_agent.LOAD_PLAN)
    async def plan(self, request: TaskAgentDecisionRequest) -> TaskAgentPlan:
        activity.heartbeat()
        if request.inputs.context.input_revision == 1:
            return self.f.plan
        assert request.cognition.decision is not None
        return self.f.plan.model_copy(
            update={
                "decision": request.cognition.decision,
                "disposition": "execute",
                "input_requirements": None,
            }
        )

    @activity.defn(name=task_agent.OPEN_INPUT)
    async def open(self, request: TaskAgentInputOpenRequest) -> OpenInputRequestInput:
        activity.heartbeat()
        result = await self.f.opener.open(request)
        self.opened.set()
        if self.early:
            await asyncio.wait_for(self.release_response.wait(), timeout=4)
        return result

    @activity.defn(name=TASK_ACCEPT_INPUT_ACTIVITY_NAME)
    async def accept(self, request: InputCommandMessage) -> CommandProcessingResult:
        activity.heartbeat()
        return await self.f.acceptance.accept(
            request, workflow_id=self.f.binding.workflow_id, run_id=self.f.binding.run_id
        )

    @activity.defn(name=TASK_TIMEOUT_INPUT_ACTIVITY_NAME)
    async def timeout(self, request: OpenInputRequestInput) -> OpenInputRequestInput:
        activity.heartbeat()
        return await self.f.acceptance.timeout(
            request, workflow_id=self.f.binding.workflow_id, run_id=self.f.binding.run_id
        )

    @activity.defn(name=task_agent.RESUME_INPUT)
    async def resume(self, request: TaskAgentResumeRequest) -> TaskAgentBootstrap:
        activity.heartbeat()
        if self.tamper:
            request = request.model_copy(
                update={"request": request.request.model_copy(update={"trace_id": "b" * 32})}
            )
        await TemporalTaskAgentResumeVerifier(self.client).verify(self.f.binding, request)
        self.resume_frames.append(request)
        old, c = request.previous, request.previous.inputs.context
        inputs = ModelCallInputs.model_validate(
            {
                **old.inputs.model_dump(),
                "context": {
                    **c.model_dump(),
                    "input_revision": c.input_revision + 1,
                    "input_digest": request.revision.input_digest,
                    "logical_step": f"input-plan-{c.input_revision + 1}",
                },
                "deadline": request.deadline,
            }
        )
        result = old.model_copy(
            update={
                "inputs": inputs,
                "max_automatic_seconds": (request.remaining_microseconds + 999_999) // 1_000_000,
            }
        )
        request.validate_bootstrap(result)
        return result

    @activity.defn(name=task_agent.EXECUTE_STEP)
    async def step(self, request: TaskAgentStepRequest) -> TaskAgentReceipt:
        activity.heartbeat()
        assert request.decision.inputs.context.input_revision == 2
        self.steps += 1
        return TaskAgentReceipt(
            execution_id=uuid4(),
            step_key=request.step.step_key,
            capability=request.step.capability,
            output=self.f.artifact,
            evidence_id=uuid4(),
            evidence_checksum="e" * 64,
            tool_operations=request.step.tool_operations,
        )

    @activity.defn(name=task_agent.DELIVER)
    async def deliver(self, request: TaskAgentDeliveryRequest) -> InspectTaskArtifactResult:
        activity.heartbeat()
        self.deliveries += 1
        ref = self.f.artifact
        return InspectTaskArtifactResult(
            task_id=self.f.task.id,
            source_artifact_id=ref.artifact_id,
            source_artifact_version=ref.artifact_version,
            source_checksum=ref.checksum,
            output_artifact_id=uuid4(),
            output_artifact_version=1,
            output_checksum="f" * 64,
            evidence_id=uuid4(),
            byte_count=1,
            content_summary={"kind": "software-port-double"},
            operation_id=uuid4(),
        )

    @activity.defn(name=task_agent.RECORD_RESULT)
    async def record(self, request: RecordTaskResultInput) -> PrepareTaskActivityResult:
        activity.heartbeat()
        self.records += 1
        return PrepareTaskActivityResult(
            task_id=self.f.task.id,
            input_digest=self.inputs[-1].context.input_digest,
            employee_release_checksum=self.inputs[-1].context.release.checksum,
            input_count=2,
        )

    @activity.defn(name=task_agent.COMPENSATE)
    async def cleanup(self, request: TaskWorkflowInput) -> CompensateTaskResult:
        activity.heartbeat()
        self.cleanups += 1
        for row in self.f.rows.get(InputRequest, []):
            if row.close_reason is None:
                row.close_reason, row.closed_at = "cancelled", datetime.now(UTC)
        return CompensateTaskResult(
            task_id=request.task_id,
            original_operation_id=uuid4(),
            compensation_operation_id=uuid4(),
            outcome="no_delivery",
            output_artifact_id=None,
            evidence_id=None,
        )


@pytest.mark.parametrize("mode", ["early", "restart", "cancel", "timeout", "tampered_resume"])
async def test_original_Task_input_wait_update_resume_and_strict_replay(
    mode: str, wait_temporal_cache: str
) -> None:
    f = await InputOpeningFixture().initialize("expected_size_bytes")
    # Correct the structural fixture to the actual manifest purpose before scheduling.
    inputs = f.decision.inputs.model_copy(
        update={
            "operation": "plan",
            "context": f.decision.inputs.context.model_copy(
                update={"purpose": "evaluation", "logical_step": "initial-plan"}
            ),
        }
    )
    f.decision = plan_request(inputs)
    assert f.decision.cognition.decision is not None
    f.plan = f.plan.model_copy(update={"decision": f.decision.cognition.decision})
    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=DATA_CONVERTER, download_dest_dir=wait_temporal_cache
    ) as env:
        p = WaitPorts(env.client, f, mode == "early")
        p.tamper = mode == "tampered_resume"
        async with (
            Worker(
                env.client,
                task_queue=TASK_CONTROL_TASK_QUEUE,
                activities=[
                    p.prepare,
                    p.plan,
                    p.open,
                    p.accept,
                    p.timeout,
                    p.resume,
                    p.record,
                    p.cleanup,
                ],
                max_heartbeat_throttle_interval=timedelta(milliseconds=20),
            ),
            Worker(env.client, task_queue=COGNITIVE_TASK_QUEUE, activities=[p.model]),
            Worker(env.client, task_queue=TASK_TOOL_TASK_QUEUE, activities=[p.step]),
            Worker(env.client, task_queue=TASK_ARTIFACT_TASK_QUEUE, activities=[p.deliver]),
        ):
            worker = Worker(
                env.client,
                task_queue=TASK_WORKFLOW_TASK_QUEUE,
                workflows=[DigitalEmployeeTaskWorkflow],
                build_id=BUILD,
            )
            await worker.__aenter__()
            try:
                handle = await env.client.start_workflow(
                    DigitalEmployeeTaskWorkflow.run,
                    TaskWorkflowInput(
                        tenant_id=f.task.tenant_id,
                        task_id=f.task.id,
                        correlation_id=f.subject.correlation_id,
                        trace_id=f.subject.trace_id,
                    ),
                    id="input-wait-" + f.task.id.hex,
                    task_queue=TASK_WORKFLOW_TASK_QUEUE,
                )
                await asyncio.wait_for(p.opened.wait(), timeout=8)
                assert p.steps + p.deliveries == 0
                if mode == "restart":
                    await worker.__aexit__(None, None, None)
                    worker = Worker(
                        env.client,
                        task_queue=TASK_WORKFLOW_TASK_QUEUE,
                        workflows=[DigitalEmployeeTaskWorkflow],
                        build_id=BUILD,
                    )
                    await worker.__aenter__()
                    await env.sleep(timedelta(hours=1))
                if mode in {"early", "restart", "tampered_resume"}:
                    identity = uuid4()
                    await f.service.submit_input_revision(
                        f.subject,
                        task_id=f.task.id,
                        round=1,
                        command_id=identity,
                        agent_values=f.values(expected_size_bytes=f.d.m.sources[1].size_bytes),
                        reason="Synthetic native wait input",
                    )
                    result = await handle.execute_update(
                        "provide_input",
                        InputCommandMessage(
                            tenant_id=f.task.tenant_id,
                            task_id=f.task.id,
                            command_id=identity,
                            round=1,
                        ),
                        result_type=CommandProcessingResult,
                    )
                    assert result.phase == "completed" and result.input_revision is not None
                    p.release_response.set()
                    if mode == "tampered_resume":
                        with pytest.raises(WorkflowFailureError):
                            await asyncio.wait_for(handle.result(), timeout=12)
                        assert not p.resume_frames and not p.steps and not p.deliveries
                        assert [i.context.input_revision for i in p.inputs] == [1]
                    else:
                        value = await asyncio.wait_for(handle.result(), timeout=12)
                        assert value.task_id == f.task.id
                        assert [i.context.input_revision for i in p.inputs] == [1, 2]
                        assert (
                            p.inputs[-1].context.input_digest == result.input_revision.input_digest
                        )
                        assert p.steps == p.deliveries == p.records == 1
                        assert len(p.resume_frames) == 1
                        assert p.resume_frames[0].remaining_microseconds < 300_000_000
                        if mode == "restart":
                            assert p.resume_frames[0].resumed_at - p.resume_frames[
                                0
                            ].paused_at > timedelta(minutes=50)
                else:
                    if mode == "cancel":
                        await handle.cancel()
                    with pytest.raises(WorkflowFailureError):
                        await asyncio.wait_for(handle.result(), timeout=12)
                    assert not p.resume_frames and not p.steps and not p.deliveries
                    assert p.cleanups == 1
                    if mode == "timeout":
                        assert f.request.close_reason == "timed_out"
                    else:
                        assert (await handle.describe()).status == WorkflowExecutionStatus.CANCELED
                history = await handle.fetch_history()
            finally:
                await worker.__aexit__(None, None, None)
        before = len(p.inputs), p.steps, p.deliveries, p.records, p.cleanups
        await Replayer(
            workflows=[DigitalEmployeeTaskWorkflow], data_converter=DATA_CONVERTER
        ).replay_workflow(history)
        assert before == (len(p.inputs), p.steps, p.deliveries, p.records, p.cleanups)
        assert "value_json" not in history.to_json() and "arguments_json" not in history.to_json()
