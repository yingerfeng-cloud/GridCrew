"""Actual Task/approval/source orchestration; prepare, cognition, output/SQL/IAM are doubles."""

import asyncio
from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import uuid4

import pytest
from gridcrew_application import Action, ArtifactService, AuthorizationService
from gridcrew_contracts import (
    ApprovalCommandMessage,
    AuthorizeTaskLifecycleCommandInput,
    CommandProcessingResult,
    CompensateTaskResult,
    CompleteTaskRecoveryCommandInput,
    InspectTaskArtifactResult,
    PrepareTaskActivityResult,
    RecordTaskResultInput,
    TaskLifecycleCommandMessage,
    TaskWorkflowInput,
)
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.cognition import CognitiveStepResult
from gridcrew_contracts.gateways import ModelCallInputs
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.task_agent import (
    TaskAgentBootstrap,
    TaskAgentDecisionRequest,
    TaskAgentDeliveryRequest,
    TaskAgentPlan,
    TaskAgentReceipt,
    TaskAgentStepRequest,
)
from gridcrew_contracts.task_agent_assignments import TaskAgentHumanAssignment
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.task_agent_controls import SqlTaskAgentControlStore
from gridcrew_persistence.task_agent_delivery import SqlTaskAgentDeliveryReader
from gridcrew_persistence.task_agent_steps import SqlTaskAgentStepReader
from gridcrew_temporal_workflows import (
    DATA_CONVERTER,
    DigitalEmployeeTaskWorkflow,
    HumanApprovalWorkflow,
    task_agent,
)
from gridcrew_temporal_workflows.approval_cancellation import TemporalApprovalCancellationVerifier
from gridcrew_temporal_workflows.constants import (
    TASK_ARTIFACT_TASK_QUEUE,
    TASK_CONTROL_TASK_QUEUE,
    TASK_PREPARE_ACTIVITY_NAME,
    TASK_RECOVERY_ACCEPT_ACTIVITY_NAME,
    TASK_RECOVERY_COMPLETE_ACTIVITY_NAME,
    TASK_TOOL_TASK_QUEUE,
    TASK_WORKFLOW_TASK_QUEUE,
)
from gridcrew_temporal_workflows.model_execution import (
    COGNITIVE_ACTIVITY_NAME,
    COGNITIVE_TASK_QUEUE,
)
from gridcrew_temporal_workflows.task_agent_execution import (
    TemporalTaskAgentDeliveryVerifier,
    TemporalTaskAgentPlanVerifier,
    TemporalTaskAgentStepVerifier,
)
from gridcrew_worker_tool.task_agent_controls import TaskAgentControlActivities
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from temporalio import activity
from temporalio.client import Client, WorkflowFailureError, WorkflowHistory
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

from tests.fixtures.m3_approval_cancellation import CancellationFixture
from tests.fixtures.m3_approval_round import ApprovalRoundFixture, RoundAuthorization
from workers.agent.tests.test_agent_approval_round_native import RoundActivities


class TaskApprovalActions(RoundActivities):
    def __init__(self, client: Client, f: ApprovalRoundFixture) -> None:
        super().__init__(client, f, "approved")
        self.steps: list[TaskAgentStepRequest] = []
        self.deliveries: list[TaskAgentDeliveryRequest] = []
        self.compensations = 0
        self.allow_step = asyncio.Event()
        self.allow_step.set()
        self.task_controls = SqlTaskAgentControlStore(
            cast(async_sessionmaker[AsyncSession], f),
            cast(AuthorizationService, RoundAuthorization(f)),
            cast(ArtifactService, f.d.artifacts),
            approval_cancellation=TemporalApprovalCancellationVerifier(client),
        )
        self.control_activities = TaskAgentControlActivities(self.task_controls)

    @activity.defn(name=TASK_PREPARE_ACTIVITY_NAME)
    async def prepare_task(self, request: TaskWorkflowInput) -> PrepareTaskActivityResult:
        info, f = activity.info(), self.f
        assert info.workflow_id and info.workflow_run_id
        assert f.manifest.approver_principal_id is not None
        f.chain.namespace, f.chain.workflow_id = info.namespace, info.workflow_id
        f.chain.current_run_id = f.run.run_id = info.workflow_run_id
        assert f.run.run_id is not None
        f.producer._authorization = cast(AuthorizationService, RoundAuthorization(f))
        bootstrap = TaskAgentBootstrap(
            inputs=f.decision_request.inputs,
            capabilities=(f.d.skill, f.d.tool),
            require_approval=True,
            human_approval=TaskAgentHumanAssignment(
                approver_principal_id=f.manifest.approver_principal_id,
                escalation_principal_id=f.manifest.escalation_principal_id,
            ),
        )
        return PrepareTaskActivityResult(
            task_id=f.task.id,
            input_digest=f.task.input_digest,
            employee_release_checksum=f.release.checksum,
            input_count=len(bootstrap.inputs.input_references),
            requester_principal_id=f.task.requester_principal_id,
            approval_required=True,
            agent=bootstrap,
        )

    @activity.defn(name=COGNITIVE_ACTIVITY_NAME)
    async def cognition(self, _: ModelCallInputs) -> CognitiveStepResult:
        return self.f.decision_request.cognition

    @activity.defn(name=task_agent.LOAD_PLAN)
    async def load_plan(self, request: TaskAgentDecisionRequest) -> TaskAgentPlan:
        self.f.plan_reader._native = TemporalTaskAgentPlanVerifier(self.client)
        return await self.f.plan_reader.read(request)

    @activity.defn(name=task_agent.EXECUTE_STEP)
    async def execute(self, request: TaskAgentStepRequest) -> TaskAgentReceipt:
        await self.allow_step.wait()
        assert request.approval is not None
        reader = SqlTaskAgentStepReader(
            cast(async_sessionmaker[AsyncSession], self.f),
            self.f.producer,
            TemporalTaskAgentStepVerifier(self.client),
        )
        checked = await reader.read(request)
        assert checked.request == request
        self.steps.append(request)
        return TaskAgentReceipt(
            execution_id=uuid4(),
            step_key=request.step.step_key,
            capability=request.step.capability,
            output=PayloadReference(artifact_id=uuid4(), artifact_version=1, checksum="e" * 64),
            evidence_id=uuid4(),
            evidence_checksum="f" * 64,
            tool_operations=request.step.tool_operations,
        )

    @activity.defn(name=task_agent.DELIVER)
    async def deliver(self, request: TaskAgentDeliveryRequest) -> InspectTaskArtifactResult:
        reader = SqlTaskAgentDeliveryReader(
            cast(async_sessionmaker[AsyncSession], self.f),
            self.f.producer,
            TemporalTaskAgentDeliveryVerifier(self.client),
        )
        plan, _, _ = await reader.read_execution(request)
        assert plan == request.plan
        self.deliveries.append(request)
        source = request.decision.inputs.input_references[0]
        return InspectTaskArtifactResult(
            task_id=request.decision.task_id,
            source_artifact_id=source.artifact_id,
            source_artifact_version=source.artifact_version,
            source_checksum=source.checksum,
            output_artifact_id=uuid4(),
            output_artifact_version=1,
            output_checksum="f" * 64,
            evidence_id=uuid4(),
            byte_count=1,
            content_summary={"synthetic_output": True},
            operation_id=uuid4(),
        )

    @activity.defn(name=task_agent.RECORD_RESULT)
    async def record(self, payload: RecordTaskResultInput) -> PrepareTaskActivityResult:
        # Explicit store port: the immutable Task keeps its initial digest, while
        # registration must acknowledge the actual delivered revision.
        assert self.deliveries and self.deliveries[-1].decision.task_id == payload.request.task_id
        return PrepareTaskActivityResult(
            task_id=payload.request.task_id,
            input_digest=self.deliveries[-1].decision.inputs.context.input_digest,
            employee_release_checksum=self.f.release.checksum,
            input_count=1,
        )

    @activity.defn(name=task_agent.COMPENSATE)
    async def compensate(self, request: TaskWorkflowInput) -> CompensateTaskResult:
        self.compensations += 1
        return await self.control_activities.compensate_result(request)

    @activity.defn(name=TASK_RECOVERY_ACCEPT_ACTIVITY_NAME)
    async def accept_recovery(
        self, request: AuthorizeTaskLifecycleCommandInput
    ) -> CommandProcessingResult:
        # Recovery persistence/IAM is an explicit boundary in this native test.
        assert request.compensation_pending
        return CommandProcessingResult(
            command_id=request.message.command_id,
            phase="accepted",
            result_code="recovery_accepted",
            result_summary={"synthetic_recovery_boundary": True},
        )

    @activity.defn(name=TASK_RECOVERY_COMPLETE_ACTIVITY_NAME)
    async def finish_recovery(
        self, request: CompleteTaskRecoveryCommandInput
    ) -> CommandProcessingResult:
        assert request.outcome == "compensated"
        return CommandProcessingResult(
            command_id=request.message.command_id,
            phase="completed",
            result_code="compensated",
            result_summary={},
        )


async def strict_replay(
    client: Client, f: ApprovalRoundFixture, histories: list[WorkflowHistory]
) -> None:
    before = (
        len(f.decisions),
        len(f.command_receipts),
        f.blobs.reads,
        f.blobs.writes,
        len(f.subject_operations),
        len(f.usage_events),
        len(getattr(f, "cleanup_receipts", {})),
    )
    replay = Replayer(
        workflows=[DigitalEmployeeTaskWorkflow, HumanApprovalWorkflow],
        data_converter=DATA_CONVERTER,
        namespace=client.namespace,
    )
    for history in histories:
        await replay.replay_workflow(history)
    assert before == (
        len(f.decisions),
        len(f.command_receipts),
        f.blobs.reads,
        f.blobs.writes,
        len(f.subject_operations),
        len(f.usage_events),
        len(getattr(f, "cleanup_receipts", {})),
    )


@pytest.mark.integration
@pytest.mark.parametrize(
    "mode",
    [
        "approved",
        "late_approval",
        "conditions",
        "rejected",
        "revoked",
        "cancel",
        "restart",
        "cancel_pending",
    ],
)
async def test_actual_Task_waits_for_original_human_child_and_consumes_approved_sources(
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    f = await CancellationFixture.create(
        monkeypatch,
        dependency_risk="high" if mode == "approved" else None,
        prepare_subject=False,
        automatic_seconds=75 if mode == "late_approval" else None,
    )
    from unittest.mock import AsyncMock

    from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot

    f.release.digital_employee_id = AssembledReleaseSnapshot.model_validate(
        f.release.snapshot
    ).employee_id
    f.task.version = 1
    monkeypatch.setattr(
        "gridcrew_persistence.task_agent_controls._append_execution_event", AsyncMock()
    )
    from scripts.prepare_m3_temporal_cli import prepare

    cli = await asyncio.to_thread(prepare, download=False)
    async with await WorkflowEnvironment.start_local(
        data_converter=DATA_CONVERTER,
        dev_server_existing_path=str(cli),
        ip="127.0.0.1",
        ui=False,
    ) as env:
        actions = TaskApprovalActions(env.client, f)
        if mode == "cancel_pending":
            prove = actions.task_controls._approval_cancellation.native
            assert prove is not None
            original_verify = prove.verify_task
            calls = 0

            async def unavailable_once(*args, **kwargs):  # type: ignore[no-untyped-def]
                nonlocal calls
                calls += 1
                if calls == 1:
                    raise ModelExecutionProofRejected("synthetic.first_cleanup_proof_unavailable")
                await original_verify(*args, **kwargs)

            monkeypatch.setattr(prove, "verify_task", unavailable_once)
        if mode == "revoked":
            actions.allow_step.clear()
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
                    actions.accept_recovery,
                    actions.finish_recovery,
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
            request = TaskWorkflowInput(
                tenant_id=f.task.tenant_id,
                task_id=f.task.id,
                correlation_id="actual-task-approval",
                trace_id="a" * 32,
            )
            handle = await env.client.start_workflow(
                DigitalEmployeeTaskWorkflow.run,
                request,
                id="actual-task-approval-" + f.task.id.hex,
                task_queue=TASK_WORKFLOW_TASK_QUEUE,
            )
            await asyncio.wait_for(actions.begun.wait(), timeout=15)
            assert not actions.steps and not actions.deliveries
            child = env.client.get_workflow_handle(f.frame.child_workflow_id)
            if mode == "restart":
                await workflow_workers.aclose()
                await workflow_workers.enter_async_context(workflow_worker())
            if mode in {"cancel", "cancel_pending"}:
                await handle.cancel()
                if mode == "cancel_pending":

                    async def pending() -> None:
                        # Observe the remote Workflow with a bounded query budget.
                        for _ in range(80):
                            if (await handle.query("state"))["phase"] == "compensation_pending":
                                return
                            await asyncio.sleep(0.05)
                        raise AssertionError("Actual Task did not enter compensation_pending")

                    await asyncio.wait_for(pending(), timeout=8)
                    assert f.rounds[f.frame.approval_id, 1].status_view == "pending"
                    assert not getattr(f, "cleanup_receipts", {})
                    assert not any(
                        o.operation_type == "task_agent_approval_cancel"
                        for o in f.subject_operations.values()
                    )
                    recovery = await handle.execute_update(
                        "resume_compensation",
                        TaskLifecycleCommandMessage(
                            tenant_id=f.task.tenant_id,
                            task_id=f.task.id,
                            command_id=uuid4(),
                            command_type="resume_compensation",
                        ),
                        result_type=CommandProcessingResult,
                    )
                    assert recovery.phase == "completed" and recovery.result_code == "compensated"
                with pytest.raises(WorkflowFailureError):
                    await asyncio.wait_for(handle.result(), timeout=10)
                assert not actions.steps and not actions.deliveries
                assert not f.decisions and actions.compensations == (
                    2 if mode == "cancel_pending" else 1
                )
                assert f.rounds[f.frame.approval_id, 1].status_view == "cancelled"
                assert any(
                    o.operation_type == "task_agent_approval_cancel"
                    for o in f.subject_operations.values()
                )
                await strict_replay(
                    env.client, f, [await handle.fetch_history(), await child.fetch_history()]
                )
                return
            if mode == "late_approval":
                remaining = (f.decision_request.inputs.deadline - datetime.now(UTC)).total_seconds()
                await asyncio.sleep(max(0, remaining) + 0.1)
            command = f.command(
                "conditionally_approved"
                if mode == "conditions"
                else "rejected"
                if mode == "rejected"
                else "approved",
                conditions={
                    "require_source_checksum": f.decision_request.inputs.input_references[
                        0
                    ].checksum,
                    "max_output_bytes": 8192,
                }
                if mode == "conditions"
                else None,
            )
            accepted = await child.execute_update(
                "decide",
                ApprovalCommandMessage(
                    tenant_id=f.task.tenant_id,
                    task_id=f.task.id,
                    approval_id=f.frame.approval_id,
                    command_id=command.command_id,
                    round=1,
                ),
                result_type=CommandProcessingResult,
            )
            assert accepted.phase == "completed", accepted
            if mode == "revoked":
                f.control_authorization.denied_action = Action.EXECUTION_OPERATE.value
                actions.allow_step.set()
            if mode in {"rejected", "revoked"}:
                with pytest.raises(WorkflowFailureError):
                    await asyncio.wait_for(handle.result(), timeout=10)
                assert not actions.steps and not actions.deliveries
                assert len(f.decisions) == 1
                await strict_replay(
                    env.client, f, [await handle.fetch_history(), await child.fetch_history()]
                )
                return
            try:
                result = await asyncio.wait_for(handle.result(), timeout=20)
            except Exception:
                history = await handle.fetch_history()
                for event in history.events:
                    kind = event.WhichOneof("attributes")
                    attributes = getattr(event, kind) if kind else None
                    print(
                        {
                            "id": event.event_id,
                            "kind": kind,
                            "time": str(event.event_time),
                            "workflow_task_completed": getattr(
                                attributes, "workflow_task_completed_event_id", None
                            ),
                            "started": getattr(attributes, "started_event_id", None),
                        }
                    )
                raise
            assert (
                result.task_id == f.task.id and len(actions.steps) == len(actions.deliveries) == 1
            )
            ref = actions.steps[0].approval
            assert ref is not None and ref.original_deadline == f.decision_request.inputs.deadline
            if mode == "late_approval":
                assert ref.resumed_at > ref.original_deadline
                assert ref.deadline > ref.original_deadline
                assert ref.deadline - ref.resumed_at == ref.original_deadline - ref.paused_at
            if mode == "conditions":
                assert ref.max_output_bytes == 8192
            if mode == "approved":
                assert actions.deliveries[0].plan.disposition == "request_approval"
                assert actions.deliveries[0].plan.requires_approval
            assert ref.plan_checksum == payload_checksum(
                actions.deliveries[0].plan.model_dump(mode="json")
            )
            histories = [await handle.fetch_history(), await child.fetch_history()]
            await strict_replay(env.client, f, histories)
