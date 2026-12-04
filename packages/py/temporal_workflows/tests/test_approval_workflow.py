"""S3 child Workflow waits, decides, times out, and replays deterministically."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast
from uuid import uuid4

import pytest
from gridcrew_contracts import (
    ApprovalCommandMessage,
    ApprovalWorkflowInput,
    ApprovalWorkflowOutcome,
    CommandProcessingResult,
    approval_subject_digest,
)
from gridcrew_temporal_workflows import (
    APPROVAL_BEGIN_ACTIVITY_NAME,
    APPROVAL_DECIDE_ACTIVITY_NAME,
    APPROVAL_TIMEOUT_ACTIVITY_NAME,
    APPROVAL_WORKFLOW_NAME,
    DATA_CONVERTER,
    TASK_CONTROL_TASK_QUEUE,
    HumanApprovalWorkflow,
)
from temporalio import activity
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker


@pytest.fixture(scope="session")
def temporal_test_server_cache() -> str:
    directory = Path(".tools/temporal-test-server").resolve()
    directory.mkdir(parents=True, exist_ok=True)
    return str(directory)


@activity.defn(name=APPROVAL_BEGIN_ACTIVITY_NAME)
async def begin(request: ApprovalWorkflowInput) -> ApprovalWorkflowInput:
    return request


@activity.defn(name=APPROVAL_DECIDE_ACTIVITY_NAME)
async def decide(message: ApprovalCommandMessage) -> CommandProcessingResult:
    outcome = ApprovalWorkflowOutcome(
        approval_id=message.approval_id,
        round=message.round,
        subject_digest="a" * 64,
        decision="approved",
        command_id=message.command_id,
        decided_by=uuid4(),
        conditions=None,
        decided_at=datetime.now(UTC),
    )
    return CommandProcessingResult(
        command_id=message.command_id,
        phase="completed",
        result_code="approved",
        result_summary={"round": message.round},
        approval_outcome=outcome,
    )


@activity.defn(name=APPROVAL_TIMEOUT_ACTIVITY_NAME)
async def timeout(request: ApprovalWorkflowInput) -> ApprovalWorkflowOutcome:
    return ApprovalWorkflowOutcome(
        approval_id=request.approval_id,
        round=request.round,
        subject_digest=request.subject_digest,
        decision="timed_out",
        command_id=uuid4(),
        decided_by=request.approver_principal_id,
        conditions=None,
        decided_at=datetime.now(UTC),
    )


def _request(deadline: datetime) -> ApprovalWorkflowInput:
    tenant_id, task_id, approval_id = uuid4(), uuid4(), uuid4()
    return ApprovalWorkflowInput(
        tenant_id=tenant_id,
        task_id=task_id,
        approval_id=approval_id,
        round=1,
        subject_digest=approval_subject_digest(
            tenant_id=tenant_id,
            task_id=task_id,
            round=1,
            input_digest="b" * 64,
            input_revision_id=None,
            source_checksum="c" * 64,
            output_checksum="d" * 64,
            output_size_bytes=100,
        ),
        input_digest="b" * 64,
        input_revision_id=None,
        source_checksum="c" * 64,
        output_checksum="d" * 64,
        output_size_bytes=100,
        target_action="task:deliver_result",
        risk_level="low",
        approver_principal_id=uuid4(),
        escalation_principal_id=None,
        deadline_at=deadline,
        correlation_id="s3-approval-workflow",
        trace_id="a" * 32,
    )


async def test_child_decision_and_timeout_are_temporal_history_events(
    temporal_test_server_cache: str,
) -> None:
    async with await WorkflowEnvironment.start_time_skipping(
        download_dest_dir=temporal_test_server_cache, data_converter=DATA_CONVERTER
    ) as environment:
        async with Worker(
            environment.client,
            task_queue=TASK_CONTROL_TASK_QUEUE,
            workflows=[HumanApprovalWorkflow],
            activities=[begin, decide, timeout],
        ):
            request = _request(datetime.now(UTC) + timedelta(days=3))
            handle = await environment.client.start_workflow(
                APPROVAL_WORKFLOW_NAME,
                request,
                id=f"test-approval-{uuid4().hex}",
                task_queue=TASK_CONTROL_TASK_QUEUE,
                result_type=ApprovalWorkflowOutcome,
            )
            assert (await handle.query(HumanApprovalWorkflow.state))["status"] == "waiting"
            await handle.signal(HumanApprovalWorkflow.notice, str(uuid4()))
            state_after_signal = await handle.query(HumanApprovalWorkflow.state)
            assert state_after_signal["notice_count"] == 1
            assert state_after_signal["status"] == "waiting"
            assert state_after_signal["decision"] is None
            message = ApprovalCommandMessage(
                tenant_id=request.tenant_id,
                task_id=request.task_id,
                approval_id=request.approval_id,
                command_id=uuid4(),
                round=1,
            )
            receipt = cast(
                CommandProcessingResult,
                await handle.execute_update("decide", message, result_type=CommandProcessingResult),
            )
            assert receipt.phase == "completed"
            assert (await handle.result()).decision == "approved"
            await Replayer(
                workflows=[HumanApprovalWorkflow], data_converter=DATA_CONVERTER
            ).replay_workflow(await handle.fetch_history())

            timed_request = _request(datetime.now(UTC) + timedelta(hours=2))
            timed_handle = await environment.client.start_workflow(
                APPROVAL_WORKFLOW_NAME,
                timed_request,
                id=f"test-approval-timeout-{uuid4().hex}",
                task_queue=TASK_CONTROL_TASK_QUEUE,
                result_type=ApprovalWorkflowOutcome,
            )
            outcome = await timed_handle.result()
            assert outcome.decision == "timed_out"
            await Replayer(
                workflows=[HumanApprovalWorkflow], data_converter=DATA_CONVERTER
            ).replay_workflow(await timed_handle.fetch_history())
