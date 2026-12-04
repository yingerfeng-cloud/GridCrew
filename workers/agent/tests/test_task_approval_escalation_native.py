"""Real Task escalation with short human policy; SQL/model/IAM/output are explicit doubles."""

import asyncio
import hashlib
import json
import sys
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, cast
from unittest.mock import AsyncMock

import pytest
from gridcrew_application.agent_review_feedback import SYNTHETIC_REVIEW_FEEDBACK
from gridcrew_contracts import (
    ApprovalCommandMessage,
    CommandProcessingResult,
    InspectTaskArtifactResult,
    TaskWorkflowInput,
)
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.task_agent import (
    TaskAgentDeliveryRequest,
    TaskAgentReceipt,
    TaskAgentStepRequest,
)
from gridcrew_contracts.task_agent_approval import TaskAgentApprovalReference
from gridcrew_contracts.task_agent_approval_execution import TaskAgentApprovalExecution
from gridcrew_contracts.task_agent_approval_round import (
    HumanApprovalInput,
    TaskAgentApprovalWorkflowInput,
    agent_approval_workflow_input,
)
from gridcrew_contracts.task_agent_escalation import TaskAgentEscalationRequest
from gridcrew_persistence.task_agent_approval_documents import load_approval_document
from gridcrew_persistence.task_agent_approval_escalation import SqlTaskAgentApprovalEscalation
from gridcrew_temporal_workflows import (
    DATA_CONVERTER,
    HumanApprovalWorkflow,
    task_agent,
)
from gridcrew_temporal_workflows.approval_escalation import TemporalApprovalEscalationVerifier
from gridcrew_temporal_workflows.constants import (
    APPROVAL_BEGIN_ACTIVITY_NAME,
    TASK_ARTIFACT_TASK_QUEUE,
    TASK_CONTROL_TASK_QUEUE,
    TASK_TOOL_TASK_QUEUE,
    TASK_WORKFLOW_TASK_QUEUE,
)
from gridcrew_temporal_workflows.model_execution import COGNITIVE_TASK_QUEUE
from gridcrew_worker_tool.task_agent_approval_escalation import (
    TaskAgentApprovalEscalationActivities,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from temporalio import activity
from temporalio.client import Client, WorkflowFailureError, WorkflowHandle
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

from tests.fixtures.m3_approval_escalation import EscalationFixture
from tests.fixtures.m3_escalation_workflow import ShortHumanWindowTask
from workers.agent.tests.test_agent_approval_round_native import BUILD
from workers.agent.tests.test_task_approval_replan_native import TaskReviewActions


@dataclass(frozen=True)
class ApprovalActivityTiming:
    stage: Literal["step", "delivery"]
    activity_id: str
    attempt: int
    workflow_id: str
    run_id: str
    wall_started_at: datetime
    wall_finished_at: datetime
    approval: TaskAgentApprovalExecution
    failure_type: str | None

    def document(self) -> dict[str, object]:
        credit_deadline = self.approval.resumed_at + timedelta(
            microseconds=self.approval.remaining_microseconds
        )
        return {
            "stage": self.stage,
            "activity_id": self.activity_id,
            "attempt": self.attempt,
            "workflow_id": self.workflow_id,
            "run_id": self.run_id,
            "wall_started_at": self.wall_started_at.isoformat(),
            "wall_finished_at": self.wall_finished_at.isoformat(),
            "approval": self.approval.model_dump(mode="json"),
            "computed_credit_deadline": credit_deadline.isoformat(),
            "computed_deadline_limiter": (
                "human_authorization"
                if self.approval.approval_deadline < credit_deadline
                else "automatic_credit"
            ),
            "failure_type": self.failure_type,
        }


def _write_native_archive(path: Path, content: str) -> dict[str, object]:
    # Exclusive per-test originals cannot replace a previous failure or History.
    with path.open("x", encoding="utf-8") as stream:
        stream.write(content)
    path.chmod(0o600)
    return {
        "file": path.name,
        "bytes": len(content.encode()),
        "sha256": hashlib.sha256(content.encode()).hexdigest(),
    }


async def archive_escalation_history(
    directory: Path,
    client: Client,
    handle: WorkflowHandle[Any, Any],
    observations: list[ApprovalActivityTiming],
) -> list[dict[str, str]]:
    """Capture the actual fixed physical parent/children even when an assertion fails."""
    await asyncio.to_thread(directory.mkdir, mode=0o700)
    errors: list[dict[str, str]] = []
    references: list[dict[str, object]] = []
    try:
        if handle.first_execution_run_id is None:
            raise AssertionError("parent physical Run is unavailable")
        parent = client.get_workflow_handle(handle.id, run_id=handle.first_execution_run_id)
        async with asyncio.timeout(5):
            history = await parent.fetch_history(rpc_timeout=timedelta(seconds=2))
        references.append(
            {
                "kind": "parent",
                "workflow_id": parent.id,
                "run_id": handle.first_execution_run_id,
                **await asyncio.to_thread(
                    _write_native_archive, directory / "parent-history.json", history.to_json()
                ),
            }
        )
        children = sorted(
            {
                (
                    event.child_workflow_execution_started_event_attributes.workflow_execution.workflow_id,
                    event.child_workflow_execution_started_event_attributes.workflow_execution.run_id,
                )
                for event in history.events
                if event.HasField("child_workflow_execution_started_event_attributes")
            }
        )
        for index, (workflow_id, run_id) in enumerate(children, start=1):
            try:
                child = client.get_workflow_handle(workflow_id, run_id=run_id)
                async with asyncio.timeout(5):
                    child_history = await child.fetch_history(rpc_timeout=timedelta(seconds=2))
                references.append(
                    {
                        "kind": "child",
                        "workflow_id": workflow_id,
                        "run_id": run_id,
                        **await asyncio.to_thread(
                            _write_native_archive,
                            directory / f"child-{index:02}-history.json",
                            child_history.to_json(),
                        ),
                    }
                )
            except Exception as error:
                errors.append(
                    {
                        "kind": "child",
                        "workflow_id": workflow_id,
                        "run_id": run_id,
                        "error_type": type(error).__name__,
                    }
                )
    except Exception as error:
        errors.append({"kind": "parent", "error_type": type(error).__name__})
    timings = [observation.document() for observation in observations]
    timing_ref = await asyncio.to_thread(
        _write_native_archive,
        directory / "activity-timings.json",
        json.dumps(timings, indent=2) + "\n",
    )
    await asyncio.to_thread(
        _write_native_archive,
        directory / "manifest.json",
        json.dumps(
            {
                "profile": "software.native-escalation-history-archive.v1",
                "scope": (
                    "actual SDK History plus typed Activity timing; "
                    "model/SQL/IAM remain declared doubles"
                ),
                "references": references,
                "timing_reference": timing_ref,
                "errors": errors,
            },
            indent=2,
        )
        + "\n",
    )
    return errors


class EscalationActions(TaskReviewActions):
    f: EscalationFixture

    def __init__(
        self, client: Client, f: EscalationFixture, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        super().__init__(client, f, monkeypatch)
        self.opened: asyncio.Queue[TaskAgentApprovalWorkflowInput] = asyncio.Queue()
        self.escalation_requests: list[TaskAgentEscalationRequest] = []
        self.approval_timings: list[ApprovalActivityTiming] = []
        self.escalation = TaskAgentApprovalEscalationActivities(
            SqlTaskAgentApprovalEscalation(
                cast(async_sessionmaker[AsyncSession], f),
                f.round_reader,
                TemporalApprovalEscalationVerifier(client),
            )
        )

    @asynccontextmanager
    async def observe_approval(
        self, stage: Literal["step", "delivery"], approval: TaskAgentApprovalExecution | None
    ) -> AsyncIterator[None]:
        info, started = activity.info(), datetime.now(UTC)
        failure: str | None = None
        try:
            yield
        except BaseException as error:
            failure = type(error).__name__
            raise
        finally:
            if approval is not None:
                assert info.workflow_id is not None and info.workflow_run_id is not None
                self.approval_timings.append(
                    ApprovalActivityTiming(
                        stage,
                        info.activity_id,
                        info.attempt,
                        info.workflow_id,
                        info.workflow_run_id,
                        started,
                        datetime.now(UTC),
                        approval,
                        failure,
                    )
                )

    @activity.defn(name=task_agent.EXECUTE_STEP)
    async def execute(self, request: TaskAgentStepRequest) -> TaskAgentReceipt:
        async with self.observe_approval("step", request.approval):
            return await super().execute(request)

    @activity.defn(name=task_agent.DELIVER)
    async def deliver(self, request: TaskAgentDeliveryRequest) -> InspectTaskArtifactResult:
        async with self.observe_approval("delivery", request.approval):
            return await super().deliver(request)

    @activity.defn(name=task_agent.ESCALATE_APPROVAL)
    async def prepare_escalation(
        self, request: TaskAgentEscalationRequest
    ) -> TaskAgentApprovalReference:
        self.escalation_requests.append(request)
        result = await self.escalation.prepare_escalation(request)
        document, ref = await load_approval_document(
            cast(AsyncSession, self.f), self.f.task, result.operation_id
        )
        self.f.frame = agent_approval_workflow_input(document, ref)
        return result

    @activity.defn(name=APPROVAL_BEGIN_ACTIVITY_NAME)
    async def begin(self, request: HumanApprovalInput) -> HumanApprovalInput:
        result = await super().begin(request)
        assert isinstance(result, TaskAgentApprovalWorkflowInput)
        self.opened.put_nowait(result)
        return result


@pytest.mark.integration
@pytest.mark.parametrize(
    "mode",
    [
        "approved",
        "conditions",
        "primary_revoked",
        "restart",
        "cancel",
        "late",
        "changes",
        "no_escalation",
        "expired",
        "revoked",
    ],
)
async def test_actual_Task_timeout_selects_only_preassigned_escalation_without_new_model_or_credit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mode: str
) -> None:
    f = await EscalationFixture.create(
        monkeypatch,
        prepare_subject=False,
        automatic_seconds=75 if mode == "late" else 120,
        with_escalation=mode != "no_escalation",
    )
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
    original_model_and_funds = (
        f.call.id,
        f.call.request_hash,
        f.call.attempt_count,
        len(f.receipts),
        f.reservation.id,
        f.reservation.operation_id,
        f.reservation.amount,
        f.reservation.state,
        f.reservation.sent_at,
        tuple((a.id, a.held_amount, a.settled_amount) for a in f.accounts),
    )
    from scripts.prepare_m3_temporal_cli import prepare

    cli = await asyncio.to_thread(prepare, download=False)
    async with await WorkflowEnvironment.start_local(
        data_converter=DATA_CONVERTER, dev_server_existing_path=str(cli), ip="127.0.0.1", ui=False
    ) as env:
        actions = EscalationActions(env.client, f, monkeypatch)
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
                    actions.prepare_escalation,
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
                    workflows=[ShortHumanWindowTask, HumanApprovalWorkflow],
                    build_id="software-sdk-worker-distinct-v1",
                )

            await workflow_workers.enter_async_context(workflow_worker())
            handle = await env.client.start_workflow(
                ShortHumanWindowTask.run,
                TaskWorkflowInput(
                    tenant_id=f.task.tenant_id,
                    task_id=f.task.id,
                    correlation_id=(
                        "late-escalation"
                        if mode == "late"
                        else "restart-escalation"
                        if mode == "restart"
                        else "short-escalation"
                    ),
                    trace_id="a" * 32,
                ),
                id="actual-escalation-" + f.task.id.hex,
                task_queue=TASK_WORKFLOW_TASK_QUEUE,
            )
            children: list[WorkflowHandle[Any, Any]] = []
            try:
                first = await asyncio.wait_for(actions.opened.get(), 15)
                first_child = env.client.get_workflow_handle(first.child_workflow_id)
                if mode == "primary_revoked":
                    f.principals[first.approver_principal_id].status = "disabled"
                if mode == "revoked":
                    assert first.escalation_principal_id is not None
                    f.principals[first.escalation_principal_id].status = "disabled"
                children.append(first_child)
                if mode in {"no_escalation", "revoked"}:
                    target = (
                        "blocked_no_escalation"
                        if mode == "no_escalation"
                        else "blocked_escalation_unavailable"
                    )

                    async def blocked() -> None:
                        for _ in range(150):
                            if (await handle.query("state"))["phase"] == target:
                                return
                            await asyncio.sleep(0.05)
                        raise AssertionError(
                            "Original Task did not preserve the governed blocked state"
                        )

                    await asyncio.wait_for(blocked(), 12)
                    assert len(actions.cognitions) == 1 and not actions.steps and len(f.rounds) == 1
                    assert f.decisions[0].decision == "timed_out"
                    assert not any(
                        op.operation_type == "task_agent_approval_escalate"
                        for op in f.subject_operations.values()
                    )
                    await handle.cancel()
                    with pytest.raises(WorkflowFailureError):
                        await asyncio.wait_for(handle.result(), 10)
                else:
                    # The late probe uses a legal 75s initial model budget and waits
                    # through its 80s human window on the real local server clock.
                    second = await asyncio.wait_for(
                        actions.opened.get(), 95 if mode == "late" else 15
                    )
                    second_child = env.client.get_workflow_handle(second.child_workflow_id)
                    children.append(second_child)
                    assert second.round == 2 and second.approval_id == first.approval_id
                    assert (
                        second.approver_principal_id == first.escalation_principal_id
                        and second.escalation_principal_id is None
                    )
                    assert (
                        len(actions.cognitions) == 1 and not actions.steps and len(f.decisions) == 1
                    )
                    assert (
                        f.decisions[0].decision == "timed_out"
                        and f.decisions[0].authorization_result["allowed"] is False
                    )
                    if mode == "restart":
                        await workflow_workers.aclose()
                        await workflow_workers.enter_async_context(workflow_worker())
                    if mode in {"cancel", "expired"}:
                        if mode == "expired":

                            async def expired() -> None:
                                for _ in range(150):
                                    if (await handle.query("state"))[
                                        "phase"
                                    ] == "blocked_escalation_expired":
                                        return
                                    await asyncio.sleep(0.05)
                                raise AssertionError(
                                    "Second human timeout did not block the original Task"
                                )

                            await asyncio.wait_for(expired(), 12)
                            assert len(actions.escalation_requests) == 1 and len(f.decisions) == 2
                        await handle.cancel()
                        with pytest.raises(WorkflowFailureError):
                            await asyncio.wait_for(handle.result(), 10)
                        assert (
                            not actions.steps
                            and f.rounds[first.approval_id, 1].status_view == "timed_out"
                        )
                    else:
                        command = f.command(
                            "changes_requested"
                            if mode == "changes"
                            else "conditionally_approved"
                            if mode == "conditions"
                            else "approved",
                            reason=SYNTHETIC_REVIEW_FEEDBACK[0]
                            if mode == "changes"
                            else "Synthetic protected subject review",
                        )
                        reply = await second_child.execute_update(
                            "decide",
                            ApprovalCommandMessage(
                                tenant_id=f.task.tenant_id,
                                task_id=f.task.id,
                                approval_id=second.approval_id,
                                round=2,
                                command_id=command.command_id,
                            ),
                            result_type=CommandProcessingResult,
                        )
                        assert reply.phase == "completed"
                        if mode == "changes":
                            third = await asyncio.wait_for(actions.opened.get(), 15)
                            third_child = env.client.get_workflow_handle(third.child_workflow_id)
                            children.append(third_child)
                            assert (
                                third.round == 1
                                and third.approval_id != first.approval_id
                                and len(actions.cognitions) == 2
                            )
                            command = f.command("approved")
                            reply = await third_child.execute_update(
                                "decide",
                                ApprovalCommandMessage(
                                    tenant_id=f.task.tenant_id,
                                    task_id=f.task.id,
                                    approval_id=third.approval_id,
                                    round=1,
                                    command_id=command.command_id,
                                ),
                                result_type=CommandProcessingResult,
                            )
                            assert reply.phase == "completed"
                        await asyncio.wait_for(handle.result(), 15)
                        assert actions.steps and len(actions.deliveries) == 1
                        if mode != "changes":
                            ref = actions.steps[0].approval
                            assert (
                                ref is not None
                                and ref.escalation_origin == second.preparation.escalation_origin
                            )
                            assert ref.original_deadline == actions.cognitions[0].deadline
                            assert ref.remaining_microseconds == (
                                ref.original_deadline - ref.paused_at
                            ) // timedelta(microseconds=1)
                            assert ref.paused_at == actions.escalation_requests[0].paused_at
                            if mode == "restart":
                                assert ref.approval_deadline == second.deadline_at
                                assert ref.deadline == ref.resumed_at + timedelta(
                                    microseconds=ref.remaining_microseconds
                                )
                                assert ref.deadline < ref.approval_deadline
                                assert 0 < ref.remaining_microseconds <= 120_000_000
                                assert len(actions.cognitions) == 1
                                assert original_model_and_funds == (
                                    f.call.id,
                                    f.call.request_hash,
                                    f.call.attempt_count,
                                    len(f.receipts),
                                    f.reservation.id,
                                    f.reservation.operation_id,
                                    f.reservation.amount,
                                    f.reservation.state,
                                    f.reservation.sent_at,
                                    tuple(
                                        (a.id, a.held_amount, a.settled_amount) for a in f.accounts
                                    ),
                                )
                            if mode == "late":
                                assert ref.resumed_at > ref.original_deadline
                snapshots = (
                    len(f.decisions),
                    len(f.command_receipts),
                    len(f.subject_operations),
                    len(f.usage_events),
                    f.blobs.reads,
                    f.blobs.writes,
                    len(actions.cognitions),
                )
                from tests.fixtures.m3_evaluation_history import read_native_task_source

                observed = await read_native_task_source(
                    env.client,
                    handle.id,
                    (await handle.describe()).run_id,
                    actions.cognitions[0],
                    BUILD,
                )
                assert observed.timing is not None
                assert not observed.timing.unresolved_wait_events
                assert observed.timing.human_waits
                if mode not in {"no_escalation", "revoked"}:
                    assert len(observed.timing.human_waits[0].covered_opening_events) == 2
                replayer = Replayer(
                    workflows=[ShortHumanWindowTask, HumanApprovalWorkflow],
                    data_converter=DATA_CONVERTER,
                    namespace=env.client.namespace,
                )
                for workflow_handle in [handle, *children]:
                    await replayer.replay_workflow(await workflow_handle.fetch_history())
                assert snapshots == (
                    len(f.decisions),
                    len(f.command_receipts),
                    len(f.subject_operations),
                    len(f.usage_events),
                    f.blobs.reads,
                    f.blobs.writes,
                    len(actions.cognitions),
                )
            finally:
                failing = sys.exc_info()[0] is not None
                errors = await archive_escalation_history(
                    tmp_path / "native-escalation", env.client, handle, actions.approval_timings
                )
                if not failing:
                    assert errors == [], "Actual native History archive is incomplete"
