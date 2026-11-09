"""Actual Task handoff/input/replan/cancel/Replay; model, qualification and outputs are ports."""

import asyncio
from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import uuid4

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.agent_handoff_context import SYNTHETIC_HANDOFF_CONTEXT
from gridcrew_contracts import (
    CommandProcessingResult,
    CompensateTaskResult,
    InputCommandMessage,
    TaskWorkflowInput,
)
from gridcrew_contracts.cognition import CognitiveStepResult
from gridcrew_contracts.gateways import ModelCallInputs
from gridcrew_contracts.task_agent import (
    TaskAgentBootstrap,
    TaskAgentDecisionRequest,
    TaskAgentPlan,
)
from gridcrew_contracts.task_agent_resume import TaskAgentResumeRequest
from gridcrew_persistence.models import InputRevision
from gridcrew_temporal_workflows import DATA_CONVERTER, DigitalEmployeeTaskWorkflow, task_agent
from gridcrew_temporal_workflows.constants import (
    TASK_ARTIFACT_TASK_QUEUE,
    TASK_CONTROL_TASK_QUEUE,
    TASK_TOOL_TASK_QUEUE,
    TASK_WORKFLOW_TASK_QUEUE,
)
from gridcrew_temporal_workflows.model_execution import (
    COGNITIVE_ACTIVITY_NAME,
    COGNITIVE_TASK_QUEUE,
)
from sqlalchemy.ext.asyncio import AsyncSession
from temporalio import activity
from temporalio.client import Client, WorkflowFailureError
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

from tests.fixtures.m3_agent_handoff import HandoffFixture
from tests.fixtures.m3_evaluation_history import read_native_task_source
from workers.agent.tests.test_task_input_wait_native import BUILD, WaitPorts


class HandoffPorts(WaitPorts):
    f: HandoffFixture

    def __init__(self, client: Client, source: HandoffFixture, early: bool, approval: bool) -> None:
        super().__init__(client, source, early)
        self.messages: list[bytes] = []
        self.approval = approval

    @activity.defn(name=COGNITIVE_ACTIVITY_NAME)
    async def model(self, inputs: ModelCallInputs) -> CognitiveStepResult:
        if inputs.context.input_revision > 1:
            await self.f.reader.read(cast(AsyncSession, self.f), self.f.execution_subject, inputs)
        return await super().model(inputs)

    @activity.defn(name=task_agent.LOAD_PLAN)
    async def plan(self, request: TaskAgentDecisionRequest) -> TaskAgentPlan:
        if request.inputs.context.input_revision == 1:
            return self.f.plan
        result = self.f.execution_plan.model_copy(
            update={
                "decision": request.cognition.decision,
                "disposition": "request_approval" if self.approval else "execute",
                "requires_approval": self.approval,
                "input_requirements": None,
            }
        )
        return TaskAgentPlan.model_validate(result.model_dump())

    @activity.defn(name=task_agent.RESUME_INPUT)
    async def resume(self, request: TaskAgentResumeRequest) -> TaskAgentBootstrap:
        try:
            bootstrap = await super().resume(request)
            self.f.inputs = bootstrap.inputs
            facts = await self.f.reader.read_for_preparation(
                cast(AsyncSession, self.f), self.f.execution_subject, bootstrap.inputs
            )
            self.messages.append(
                self.f.d.m.composer.compose(
                    bootstrap.inputs,
                    self.f.d.m.release,
                    self.f.d.m.prompt,
                    self.f.d.m.sources,
                    revisions=facts,
                )
            )
            return bootstrap
        except InvalidMutation:
            raise ApplicationError(
                "Handoff context is unavailable for new cognition",
                type="GridCrewInvalidTaskFact",
                non_retryable=True,
            ) from None

    @activity.defn(name=task_agent.COMPENSATE)
    async def cleanup(self, request: TaskWorkflowInput) -> CompensateTaskResult:
        activity.heartbeat()
        self.cleanups += 1
        await self.f.close_owned_inputs(request)
        return CompensateTaskResult(
            task_id=request.task_id,
            original_operation_id=uuid4(),
            compensation_operation_id=uuid4(),
            outcome="no_delivery",
            output_artifact_id=None,
            evidence_id=None,
        )


@pytest.mark.integration
@pytest.mark.parametrize(
    "mode", ["replan", "restart", "late", "cancel", "sensitive", "early", "requires_approval"]
)
async def test_actual_Task_waits_for_human_handoff_and_replans_without_a_permission_grant(
    mode: str,
) -> None:
    f = await HandoffFixture().initialize(automatic_seconds=6 if mode == "late" else 120)
    from scripts.prepare_m3_temporal_cli import prepare

    cli = await asyncio.to_thread(prepare, download=False)
    async with await WorkflowEnvironment.start_local(
        data_converter=DATA_CONVERTER, dev_server_existing_path=str(cli), ip="127.0.0.1", ui=False
    ) as env:
        ports = HandoffPorts(env.client, f, mode == "early", mode == "requires_approval")
        async with (
            AsyncExitStack() as workflow_workers,
            Worker(
                env.client,
                task_queue=TASK_CONTROL_TASK_QUEUE,
                activities=[
                    ports.prepare,
                    ports.plan,
                    ports.open,
                    ports.accept,
                    ports.timeout,
                    ports.resume,
                    ports.record,
                    ports.cleanup,
                ],
                max_heartbeat_throttle_interval=timedelta(milliseconds=20),
            ),
            Worker(env.client, task_queue=COGNITIVE_TASK_QUEUE, activities=[ports.model]),
            Worker(env.client, task_queue=TASK_TOOL_TASK_QUEUE, activities=[ports.step]),
            Worker(env.client, task_queue=TASK_ARTIFACT_TASK_QUEUE, activities=[ports.deliver]),
        ):

            def workflow_worker() -> Worker:
                return Worker(
                    env.client,
                    task_queue=TASK_WORKFLOW_TASK_QUEUE,
                    workflows=[DigitalEmployeeTaskWorkflow],
                    build_id="software-sdk-worker-distinct-v1",
                )

            await workflow_workers.enter_async_context(workflow_worker())
            handle = await env.client.start_workflow(
                DigitalEmployeeTaskWorkflow.run,
                TaskWorkflowInput(
                    tenant_id=f.task.tenant_id,
                    task_id=f.task.id,
                    correlation_id="native-handoff",
                    trace_id="c" * 32,
                ),
                id="actual-handoff-" + f.task.id.hex,
                task_queue=TASK_WORKFLOW_TASK_QUEUE,
            )
            await asyncio.wait_for(ports.opened.wait(), 15)
            assert (ports.steps, ports.deliveries, len(ports.inputs)) == (0, 0, 1)
            if mode != "early":

                async def waiting() -> None:
                    for _ in range(500):
                        if (await handle.query("state"))["phase"] == "waiting_agent_handoff":
                            return
                        await asyncio.sleep(0.03)
                    raise AssertionError("Task did not enter its actual handoff wait")

                await asyncio.wait_for(waiting(), 15)
            if mode == "restart":
                await workflow_workers.aclose()
                await workflow_workers.enter_async_context(workflow_worker())
            if mode == "cancel":
                await handle.cancel()
                with pytest.raises(WorkflowFailureError):
                    await asyncio.wait_for(handle.result(), 15)
                assert ports.cleanups == 1 and f.request.close_reason == "cancelled"
                assert not f.rows.get(InputRevision) and not ports.steps and not ports.deliveries
            else:
                if mode == "late":
                    await asyncio.sleep(
                        max(0, (ports.inputs[0].deadline - datetime.now(UTC)).total_seconds()) + 0.1
                    )
                identity = uuid4()
                await f.service.submit_input_revision(
                    f.subject,
                    task_id=f.task.id,
                    round=1,
                    command_id=identity,
                    review_context="unapproved customer context"
                    if mode == "sensitive"
                    else SYNTHETIC_HANDOFF_CONTEXT[0],
                    reason="Synthetic controlled human handoff",
                )
                message = InputCommandMessage(
                    tenant_id=f.task.tenant_id, task_id=f.task.id, command_id=identity, round=1
                )
                result = await handle.execute_update(
                    "provide_input", message, id=str(identity), result_type=CommandProcessingResult
                )
                assert result.phase == "completed" and result.input_revision is not None
                duplicate = await handle.execute_update(
                    "provide_input", message, id=str(identity), result_type=CommandProcessingResult
                )
                assert duplicate == result
                ports.release_response.set()
                if mode in {"sensitive", "requires_approval"}:
                    with pytest.raises(WorkflowFailureError):
                        await asyncio.wait_for(handle.result(), 15)
                    assert not ports.steps and not ports.deliveries
                    assert len(ports.inputs) == (1 if mode == "sensitive" else 2)
                else:
                    try:
                        await asyncio.wait_for(handle.result(), 15)
                    except WorkflowFailureError as error:
                        state = await handle.query("state")
                        raise AssertionError(
                            f"Synthetic handoff stage={state}; models={len(ports.inputs)}; "
                            f"resumes={len(ports.resume_frames)}; steps={ports.steps}; "
                            f"deliveries={ports.deliveries}"
                        ) from error
                    assert (
                        len(ports.inputs) == 2
                        and ports.steps == ports.deliveries == ports.records == 1
                    )
                    assert f.exports == [result.input_revision.revision_id]
                    assert (
                        len(ports.messages) == 1
                        and SYNTHETIC_HANDOFF_CONTEXT[0].encode() in ports.messages[0]
                    )
                assert len(f.rows[InputRevision]) == 1 and f.request.close_reason == "provided"
                resume = ports.resume_frames[0]
                assert resume.deadline == resume.resumed_at + timedelta(
                    microseconds=resume.remaining_microseconds
                )
                assert resume.remaining_microseconds == (
                    ports.inputs[0].deadline - resume.paused_at
                ) // timedelta(microseconds=1)
                assert ports.inputs[0].context.owner_id == f.task.id
                if mode == "late":
                    assert resume.resumed_at > ports.inputs[0].deadline
            history = await handle.fetch_history()
            before_read = (
                len(ports.inputs),
                ports.steps,
                ports.deliveries,
                ports.records,
                ports.cleanups,
            )
            observed = await read_native_task_source(
                env.client, handle.id, (await handle.describe()).run_id, ports.inputs[0], BUILD
            )
            assert observed.assessment == "not_scored"
            assert before_read == (
                len(ports.inputs),
                ports.steps,
                ports.deliveries,
                ports.records,
                ports.cleanups,
            )
        before = len(ports.inputs), ports.steps, ports.deliveries, ports.records, ports.cleanups
        await Replayer(
            workflows=[DigitalEmployeeTaskWorkflow], data_converter=DATA_CONVERTER
        ).replay_workflow(history)
        assert before == (
            len(ports.inputs),
            ports.steps,
            ports.deliveries,
            ports.records,
            ports.cleanups,
        )
        assert SYNTHETIC_HANDOFF_CONTEXT[0] not in history.to_json()
