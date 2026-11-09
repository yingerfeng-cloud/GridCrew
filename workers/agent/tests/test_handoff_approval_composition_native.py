"""Actual captured handoff/new-plan/approval sources and native Task composition.

Provider/token/funding, SQL/IAM/blob, initial qualification, outputs and projection
remain explicit doubles. This is not real model or PostgreSQL acceptance.
"""

import asyncio
from contextlib import AsyncExitStack
from dataclasses import replace
from datetime import timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from gridcrew_application.agent_handoff_context import SYNTHETIC_HANDOFF_CONTEXT
from gridcrew_application.agent_review_feedback import SYNTHETIC_REVIEW_FEEDBACK
from gridcrew_contracts import (
    ApprovalCommandMessage,
    CommandProcessingResult,
    InputCommandMessage,
    OpenInputRequestInput,
    TaskWorkflowInput,
)
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.task_agent_input_opening import TaskAgentInputOpenRequest
from gridcrew_domain import ActorType
from gridcrew_persistence.models import InputRequest, InputRevision
from gridcrew_temporal_workflows import (
    DATA_CONVERTER,
    DigitalEmployeeTaskWorkflow,
    HumanApprovalWorkflow,
    task_agent,
)
from gridcrew_temporal_workflows.constants import (
    TASK_ACCEPT_INPUT_ACTIVITY_NAME,
    TASK_ARTIFACT_TASK_QUEUE,
    TASK_CONTROL_TASK_QUEUE,
    TASK_TIMEOUT_INPUT_ACTIVITY_NAME,
    TASK_TOOL_TASK_QUEUE,
    TASK_WORKFLOW_TASK_QUEUE,
)
from gridcrew_temporal_workflows.model_execution import COGNITIVE_TASK_QUEUE
from gridcrew_temporal_workflows.task_agent_execution import TemporalTaskAgentInputOpenVerifier
from temporalio import activity
from temporalio.client import Client, WorkflowFailureError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from tests.fixtures.m3_handoff_approval import HandoffApprovalFixture
from workers.agent.tests.test_task_approval_replan_native import TaskReviewActions
from workers.agent.tests.test_task_approval_wait_native import strict_replay


class HandoffApprovalActions(TaskReviewActions):
    f: HandoffApprovalFixture

    def __init__(
        self, client: Client, f: HandoffApprovalFixture, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        super().__init__(client, f, monkeypatch)
        self.handoff_opened = asyncio.Event()
        self.openings: list[TaskAgentInputOpenRequest] = []
        f.opener._native = TemporalTaskAgentInputOpenVerifier(client)

    @activity.defn(name=task_agent.OPEN_INPUT)
    async def open_handoff(self, request: TaskAgentInputOpenRequest) -> OpenInputRequestInput:
        activity.heartbeat()
        result = await self.f.opener.open(request)
        self.openings.append(request)
        self.handoff_opened.set()
        return result

    @activity.defn(name=TASK_ACCEPT_INPUT_ACTIVITY_NAME)
    async def accept_input(self, request: InputCommandMessage) -> CommandProcessingResult:
        info = activity.info()
        assert info.workflow_id and info.workflow_run_id
        activity.heartbeat()
        return await self.f.acceptance.accept(
            request, workflow_id=info.workflow_id, run_id=info.workflow_run_id
        )

    @activity.defn(name=TASK_TIMEOUT_INPUT_ACTIVITY_NAME)
    async def timeout_input(self, request: OpenInputRequestInput) -> OpenInputRequestInput:
        info = activity.info()
        assert info.workflow_id and info.workflow_run_id
        return await self.f.acceptance.timeout(
            request, workflow_id=info.workflow_id, run_id=info.workflow_run_id
        )


@pytest.mark.integration
@pytest.mark.parametrize(
    "mode",
    [
        "approved",
        "conditions",
        "restart",
        "review_again",
        "cancel",
        "revoked_human",
        "changed_context",
    ],
)
async def test_actual_captured_handoff_new_plan_and_independent_approval_compose_without_bypass(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    f = await HandoffApprovalFixture.handoff(monkeypatch)
    f.task.version = 1
    f.release.digital_employee_id = AssembledReleaseSnapshot.model_validate(
        f.release.snapshot
    ).employee_id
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
        a = HandoffApprovalActions(env.client, f, monkeypatch)
        async with (
            AsyncExitStack() as workflow_workers,
            Worker(
                env.client,
                task_queue=TASK_CONTROL_TASK_QUEUE,
                activities=[
                    a.prepare_task,
                    a.load_plan,
                    a.prepare,
                    a.begin,
                    a.control.decide_approval,
                    a.control.timeout_approval,
                    a.open_handoff,
                    a.accept_input,
                    a.timeout_input,
                    a.resume,
                    a.review_input,
                    a.record,
                    a.compensate,
                    a.control_activities.mark_pending,
                ],
                max_heartbeat_throttle_interval=timedelta(milliseconds=20),
            ),
            Worker(env.client, task_queue=COGNITIVE_TASK_QUEUE, activities=[a.cognition]),
            Worker(env.client, task_queue=TASK_TOOL_TASK_QUEUE, activities=[a.execute]),
            Worker(env.client, task_queue=TASK_ARTIFACT_TASK_QUEUE, activities=[a.deliver]),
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
                    correlation_id="actual-handoff-approval",
                    trace_id="e" * 32,
                ),
                id="actual-handoff-approval-" + f.task.id.hex,
                task_queue=TASK_WORKFLOW_TASK_QUEUE,
            )
            await asyncio.wait_for(a.handoff_opened.wait(), 15)
            assert len(a.cognitions) == 1 and not f.rounds and not a.steps
            original = f.decision_request
            identity = uuid4()
            await f.commands_service.submit_input_revision(
                f.requester,
                task_id=f.task.id,
                round=1,
                command_id=identity,
                review_context=SYNTHETIC_HANDOFF_CONTEXT[0],
                reason="Synthetic controlled handoff context",
            )
            message = InputCommandMessage(
                tenant_id=f.task.tenant_id, task_id=f.task.id, command_id=identity, round=1
            )
            accepted = await handle.execute_update(
                "provide_input", message, id=str(identity), result_type=CommandProcessingResult
            )
            assert accepted.phase == "completed" and accepted.input_revision is not None
            assert (
                await handle.execute_update(
                    "provide_input", message, id=str(identity), result_type=CommandProcessingResult
                )
                == accepted
            )
            frame = await asyncio.wait_for(a.opened_approvals.get(), 15)
            assert len(a.cognitions) == 2 and len(a.resumptions) == 1 and not a.steps
            assert f.decision_request.cognition.decision != original.cognition.decision
            assert frame.input_digest == accepted.input_revision.input_digest
            assert frame.approver_principal_id != f.task.requester_principal_id
            assert f.decision_request.inputs.policy == original.inputs.policy
            assert SYNTHETIC_HANDOFF_CONTEXT[0].encode() in f.model_delegate.d.m.compose()  # type: ignore[union-attr]
            histories = [env.client.get_workflow_handle(frame.child_workflow_id)]
            if mode == "restart":
                await workflow_workers.aclose()
                await workflow_workers.enter_async_context(workflow_worker())
            if mode == "cancel":
                await handle.cancel()
                with pytest.raises(WorkflowFailureError):
                    await asyncio.wait_for(handle.result(), 15)
                assert f.rounds[frame.approval_id, frame.round].status_view == "cancelled"
                assert f.input_rows[InputRequest][0].close_reason == "provided" and not a.steps
            else:
                caller = replace(
                    f.requester,
                    principal_id=frame.approver_principal_id,
                    actor_type=ActorType.HUMAN,
                )
                decision = (
                    "changes_requested"
                    if mode == "review_again"
                    else ("conditionally_approved" if mode == "conditions" else "approved")
                )
                approval_id = uuid4()
                await f.commands_service.submit_approval_decision(
                    caller,
                    approval_id=frame.approval_id,
                    round=frame.round,
                    command_id=approval_id,
                    decision_kind=decision,
                    conditions={"max_output_bytes": 1000} if mode == "conditions" else None,
                    reason=SYNTHETIC_REVIEW_FEEDBACK[0]
                    if mode == "review_again"
                    else "Synthetic independent approval",
                    expected_subject_digest=frame.subject_digest,
                )
                if mode == "revoked_human":
                    f.principals[f.task.requester_principal_id].status = "disabled"
                elif mode == "changed_context":
                    f.input_rows[InputRevision][0].values = {
                        "review_context": SYNTHETIC_HANDOFF_CONTEXT[1]
                    }
                child = histories[-1]
                outcome = await child.execute_update(
                    "decide",
                    ApprovalCommandMessage(
                        tenant_id=f.task.tenant_id,
                        task_id=f.task.id,
                        approval_id=frame.approval_id,
                        round=frame.round,
                        command_id=approval_id,
                    ),
                    id=str(approval_id),
                    result_type=CommandProcessingResult,
                )
                if mode in {"revoked_human", "changed_context"}:
                    assert outcome.phase == "rejected" and not f.decisions and not a.steps
                    await handle.cancel()
                    with pytest.raises(WorkflowFailureError):
                        await asyncio.wait_for(handle.result(), 15)
                else:
                    assert outcome.phase == "completed" and outcome.result_code == decision
                    if mode == "review_again":
                        frame = await asyncio.wait_for(a.opened_approvals.get(), 15)
                        histories.append(env.client.get_workflow_handle(frame.child_workflow_id))
                        assert len(a.cognitions) == 3 and len(f.input_rows[InputRevision]) == 2
                        approval_id = uuid4()
                        await f.commands_service.submit_approval_decision(
                            caller,
                            approval_id=frame.approval_id,
                            round=frame.round,
                            command_id=approval_id,
                            decision_kind="approved",
                            conditions=None,
                            reason="Synthetic replan approved",
                            expected_subject_digest=frame.subject_digest,
                        )
                        await histories[-1].execute_update(
                            "decide",
                            ApprovalCommandMessage(
                                tenant_id=f.task.tenant_id,
                                task_id=f.task.id,
                                approval_id=frame.approval_id,
                                round=frame.round,
                                command_id=approval_id,
                            ),
                            id=str(approval_id),
                            result_type=CommandProcessingResult,
                        )
                    await asyncio.wait_for(handle.result(), 15)
                    assert a.steps and len(a.deliveries) == 1
                    assert all(
                        step.approval is not None and step.approval.approval_id == frame.approval_id
                        for step in a.steps
                    )
                    assert a.steps[0].decision.inputs.context.owner_id == f.task.id
                    assert a.steps[0].decision.inputs.context.input_revision == (
                        3 if mode == "review_again" else 2
                    )
                    if mode == "conditions":
                        assert (
                            a.steps[0].approval is not None
                            and a.steps[0].approval.max_output_bytes == 1000
                        )
            assert (
                a.resumptions[0].remaining_microseconds
                < f.bootstrap.max_automatic_seconds * 1_000_000
            )
            await strict_replay(
                env.client,
                f,
                [
                    await handle.fetch_history(),
                    *[await child.fetch_history() for child in histories],
                ],
            )
