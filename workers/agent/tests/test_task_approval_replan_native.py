"""Real Task/review/approval native loop; initial qualification/model/SQL/IAM/output are doubles."""

import asyncio
from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta
from typing import cast
from unittest.mock import AsyncMock

import pytest
from gridcrew_application import AuthorizationService, ExecutionFactService
from gridcrew_application.agent_review_feedback import SYNTHETIC_REVIEW_FEEDBACK
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_contracts import (
    ApprovalCommandMessage,
    CommandProcessingResult,
    InputRevisionOutcome,
    PrepareTaskActivityResult,
    TaskWorkflowInput,
)
from gridcrew_contracts.cognition import CognitiveStepResult
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.gateways import ModelCallInputs
from gridcrew_contracts.task_agent_approval_round import (
    HumanApprovalInput,
    TaskAgentApprovalWorkflowInput,
)
from gridcrew_contracts.task_agent_resume import TaskAgentResumeRequest
from gridcrew_contracts.task_agent_review import TaskAgentReviewDocument, TaskAgentReviewRequest
from gridcrew_persistence.models import InputRevision
from gridcrew_persistence.task_agent_preparation import SqlTaskAgentPreparer
from gridcrew_temporal_workflows import (
    DATA_CONVERTER,
    DigitalEmployeeTaskWorkflow,
    HumanApprovalWorkflow,
    task_agent,
)
from gridcrew_temporal_workflows.constants import (
    APPROVAL_BEGIN_ACTIVITY_NAME,
    TASK_ARTIFACT_TASK_QUEUE,
    TASK_CONTROL_TASK_QUEUE,
    TASK_PREPARE_ACTIVITY_NAME,
    TASK_TOOL_TASK_QUEUE,
    TASK_WORKFLOW_TASK_QUEUE,
)
from gridcrew_temporal_workflows.model_execution import (
    COGNITIVE_ACTIVITY_NAME,
    COGNITIVE_TASK_QUEUE,
)
from gridcrew_temporal_workflows.review_agent_execution import TemporalTaskAgentReviewVerifier
from gridcrew_temporal_workflows.task_agent_execution import TemporalTaskAgentResumeVerifier
from gridcrew_worker_tool.task_agent_review_inputs import TaskAgentReviewActivities
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from temporalio import activity
from temporalio.client import Client, WorkflowFailureError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from tests.fixtures.m3_approval_replan import ReviewFixture
from tests.fixtures.m3_approval_round import RoundAuthorization
from tests.fixtures.m3_evaluation_history import read_native_task_source
from workers.agent.tests.test_agent_approval_round_native import BUILD
from workers.agent.tests.test_task_approval_wait_native import TaskApprovalActions, strict_replay


class TaskReviewActions(TaskApprovalActions):
    f: ReviewFixture

    def __init__(self, client: Client, f: ReviewFixture, monkeypatch: pytest.MonkeyPatch) -> None:
        super().__init__(client, f)
        self.monkeypatch = monkeypatch
        self.cognitions: list[ModelCallInputs] = []
        self.resumptions: list[TaskAgentResumeRequest] = []
        self.opened_approvals: asyncio.Queue[TaskAgentApprovalWorkflowInput] = asyncio.Queue()
        self.allow_review = asyncio.Event()
        self.allow_review.set()
        f.review_inputs.native = TemporalTaskAgentReviewVerifier(client)
        self.reviews = TaskAgentReviewActivities(f.review_inputs)
        # Initial qualification is a declared boundary. The actual production revision
        # core below reads the real review facts and proves its current RESUME Activity.
        self.preparer = SqlTaskAgentPreparer(
            cast(async_sessionmaker[AsyncSession], f),
            cast(AuthorizationService, RoundAuthorization(f)),
            cast(ExecutionFactService, object()),
            cast(RuntimePolicyService, object()),
            f.d.checker._artifacts,
            native_resume=TemporalTaskAgentResumeVerifier(client),
            revisions=f.revision_reader,
        )

    @activity.defn(name=APPROVAL_BEGIN_ACTIVITY_NAME)
    async def begin(self, request: HumanApprovalInput) -> HumanApprovalInput:
        result = await super().begin(request)
        assert isinstance(result, TaskAgentApprovalWorkflowInput)
        self.opened_approvals.put_nowait(result)
        return result

    @activity.defn(name=TASK_PREPARE_ACTIVITY_NAME)
    async def prepare_task(self, request: TaskWorkflowInput) -> PrepareTaskActivityResult:
        result = await super().prepare_task(request)
        assert result.agent is not None
        self.f.bootstrap = result.agent
        self.f.persist_bootstrap(result.agent)
        return result

    @activity.defn(name=COGNITIVE_ACTIVITY_NAME)
    async def cognition(self, inputs: ModelCallInputs) -> CognitiveStepResult:
        if inputs.context.input_revision > 1:
            await self.f.model_replan(self.monkeypatch, inputs)
        self.cognitions.append(inputs)
        return self.f.decision_request.cognition

    @activity.defn(name=task_agent.REVIEW_INPUT)
    async def review_input(self, request: TaskAgentReviewRequest) -> InputRevisionOutcome:
        await self.allow_review.wait()
        return await self.reviews.review_input(request)

    @activity.defn(name=task_agent.RESUME_INPUT)
    async def resume(self, request: TaskAgentResumeRequest):  # type: ignore[no-untyped-def]
        f = self.f
        async with f.begin():
            result = await self.preparer._resume(
                cast(AsyncSession, f),
                request.request,
                request,
                f.task,
                f.release,
                f.d.subject,
                f.chain,
                f.run,
                datetime.now(UTC),
                original_references=(f.manifest.goal_input, *f.manifest.sources),
            )
        assert result.agent is not None
        self.resumptions.append(request)
        return result.agent


@pytest.mark.integration
@pytest.mark.parametrize(
    "mode", ["approved", "restart", "sensitive", "cancel_after_replan", "late_return"]
)
async def test_actual_Task_projects_return_replans_and_requires_fresh_approval(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    f = await ReviewFixture.create(
        monkeypatch, prepare_subject=False, automatic_seconds=75 if mode == "late_return" else 120
    )
    f.task.version = 1
    f.release.digital_employee_id = AssembledReleaseSnapshot.model_validate(
        f.release.snapshot
    ).employee_id
    original_begin = f.approval_store.begin

    async def observed_begin(*args, **kw):  # type: ignore[no-untyped-def]
        try:
            return await original_begin(*args, **kw)
        except Exception:
            activity.logger.exception("Synthetic native review approval begin diagnostic")
            raise

    monkeypatch.setattr(f.approval_store, "begin", observed_begin)
    monkeypatch.setattr(
        "gridcrew_persistence.task_agent_preparation._append_execution_event", AsyncMock()
    )
    monkeypatch.setattr(
        "gridcrew_persistence.task_agent_controls._append_execution_event", AsyncMock()
    )
    from scripts.prepare_m3_temporal_cli import prepare

    cli = await asyncio.to_thread(prepare, download=False)
    async with await WorkflowEnvironment.start_local(
        data_converter=DATA_CONVERTER, dev_server_existing_path=str(cli), ip="127.0.0.1", ui=False
    ) as env:
        actions = TaskReviewActions(env.client, f, monkeypatch)
        if mode == "restart":
            actions.allow_review.clear()
        async with (
            AsyncExitStack() as workflow_workers,
            Worker(
                env.client,
                task_queue=TASK_CONTROL_TASK_QUEUE,
                activities=[
                    actions.prepare_task,
                    actions.load_plan,
                    actions.prepare,
                    actions.begin,
                    actions.control.decide_approval,
                    actions.control.timeout_approval,
                    actions.record,
                    actions.compensate,
                    actions.control_activities.mark_pending,
                    actions.review_input,
                    actions.resume,
                ],
                max_heartbeat_throttle_interval=timedelta(milliseconds=20),
            ),
            Worker(env.client, task_queue=COGNITIVE_TASK_QUEUE, activities=[actions.cognition]),
            Worker(env.client, task_queue=TASK_TOOL_TASK_QUEUE, activities=[actions.execute]),
            Worker(env.client, task_queue=TASK_ARTIFACT_TASK_QUEUE, activities=[actions.deliver]),
        ):

            def workflow_worker() -> Worker:
                return Worker(
                    env.client,
                    task_queue=TASK_WORKFLOW_TASK_QUEUE,
                    workflows=[DigitalEmployeeTaskWorkflow, HumanApprovalWorkflow],
                    build_id="software-sdk-worker-distinct-v1",
                )

            await workflow_workers.enter_async_context(workflow_worker())
            handle = await env.client.start_workflow(
                DigitalEmployeeTaskWorkflow.run,
                TaskWorkflowInput(
                    tenant_id=f.task.tenant_id,
                    task_id=f.task.id,
                    correlation_id="actual-review",
                    trace_id="a" * 32,
                ),
                id="actual-review-" + f.task.id.hex,
                task_queue=TASK_WORKFLOW_TASK_QUEUE,
            )
            first_frame = await asyncio.wait_for(actions.opened_approvals.get(), 15)
            assert first_frame == f.frame
            first_child = env.client.get_workflow_handle(first_frame.child_workflow_id)
            assert not actions.steps and not actions.deliveries
            if mode == "late_return":
                await asyncio.sleep(
                    max(0, (actions.cognitions[0].deadline - datetime.now(UTC)).total_seconds())
                    + 0.1
                )
            command = f.command(
                "changes_requested",
                reason="unapproved customer comment"
                if mode == "sensitive"
                else SYNTHETIC_REVIEW_FEEDBACK[0],
            )
            reply = await first_child.execute_update(
                "decide",
                ApprovalCommandMessage(
                    tenant_id=f.task.tenant_id,
                    task_id=f.task.id,
                    approval_id=first_frame.approval_id,
                    command_id=command.command_id,
                    round=1,
                ),
                result_type=CommandProcessingResult,
            )
            assert reply.phase == "completed" and reply.result_code == "changes_requested"
            if mode == "restart":
                await workflow_workers.aclose()
                await workflow_workers.enter_async_context(workflow_worker())
                actions.allow_review.set()
            if mode == "sensitive":
                with pytest.raises(WorkflowFailureError):
                    await asyncio.wait_for(handle.result(), 15)
                assert len(actions.cognitions) == 1 and len(f.input_rows[InputRevision]) == 1
                assert not actions.steps and not actions.deliveries
                await strict_replay(
                    env.client, f, [await handle.fetch_history(), await first_child.fetch_history()]
                )
                return

            # Await actual successful begin, within the existing outer bound. A
            # six-second row poll could expire while a restarted Worker recovered.
            second_frame = await asyncio.wait_for(actions.opened_approvals.get(), 15)
            assert second_frame == f.frame and len(f.rounds) == 2
            second_child = env.client.get_workflow_handle(second_frame.child_workflow_id)
            assert second_frame.approval_id != first_frame.approval_id
            assert second_frame.subject_digest != first_frame.subject_digest
            assert second_frame.input_revision_id == f.input_rows[InputRevision][0].id
            assert len(actions.cognitions) == 2 and len(actions.resumptions) == 1
            assert (
                actions.cognitions[1].context.input_digest
                != actions.cognitions[0].context.input_digest
            )
            assert (
                actions.cognitions[1].context.owner_id
                == actions.cognitions[0].context.owner_id
                == f.task.id
            )
            assert not actions.steps and not actions.deliveries
            resume = actions.resumptions[0]
            assert resume.deadline == resume.resumed_at + timedelta(
                microseconds=resume.remaining_microseconds
            )
            assert resume.remaining_microseconds < f.bootstrap.max_automatic_seconds * 1_000_000
            if mode == "late_return":
                assert resume.resumed_at > actions.cognitions[0].deadline
            if mode == "cancel_after_replan":
                await handle.cancel()
                with pytest.raises(WorkflowFailureError):
                    await asyncio.wait_for(handle.result(), 10)
                assert (
                    not actions.steps
                    and f.rounds[first_frame.approval_id, 1].status_view == "changes_requested"
                )
                assert f.rounds[second_frame.approval_id, 1].status_view == "cancelled"
            else:
                command = f.command("approved")
                reply = await second_child.execute_update(
                    "decide",
                    ApprovalCommandMessage(
                        tenant_id=f.task.tenant_id,
                        task_id=f.task.id,
                        approval_id=second_frame.approval_id,
                        command_id=command.command_id,
                        round=1,
                    ),
                    result_type=CommandProcessingResult,
                )
                assert reply.phase == "completed" and reply.result_code == "approved"
                await asyncio.wait_for(handle.result(), 15)
                assert actions.steps and len(actions.deliveries) == 1
                assert all(
                    s.approval is not None and s.approval.approval_id == second_frame.approval_id
                    for s in actions.steps
                )
                assert (
                    f.decisions[0].decision == "changes_requested"
                    and f.decisions[1].decision == "approved"
                )
            fact = TaskAgentReviewDocument.model_validate(
                next(
                    op.external_receipt
                    for op in f.subject_operations.values()
                    if op.operation_type == "task_agent_review_input"
                )
            )
            assert fact.request.frame == first_frame
            before_read = len(actions.cognitions), len(actions.steps), len(actions.deliveries)
            observed = await read_native_task_source(
                env.client,
                handle.id,
                (await handle.describe()).run_id,
                actions.cognitions[0],
                BUILD,
            )
            assert observed.assessment == "not_scored"
            assert observed.timing is not None
            assert not observed.timing.unresolved_wait_events
            from gridcrew_temporal_workflows.evaluation_clock_events import NativeClocks

            wait = observed.timing.human_waits[0]
            assert NativeClocks.matches(wait.start, fact.request.paused_at)
            assert NativeClocks.matches(wait.end, fact.request.resumed_at)
            assert before_read == (
                len(actions.cognitions),
                len(actions.steps),
                len(actions.deliveries),
            )
            await strict_replay(
                env.client,
                f,
                [
                    await handle.fetch_history(),
                    await first_child.fetch_history(),
                    await second_child.fetch_history(),
                ],
            )
