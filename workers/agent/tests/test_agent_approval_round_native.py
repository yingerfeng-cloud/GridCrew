"""Real SDK producer/typed human-child/Replay, with SQL, IAM, blob and model doubles.

The parent is an admission probe, not the production Task dispatch/resume branch.
Actual original-source readers, subject writer and M2 approval store all run.
"""

import asyncio
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from gridcrew_application.evaluation_privacy_operations import (
    NativeOperationOwner,
    TemporalOperationOwners,
)
from gridcrew_application.tasks import task_workflow_id
from gridcrew_contracts import (
    ApprovalCommandMessage,
    ApprovalWorkflowOutcome,
    CommandProcessingResult,
)
from gridcrew_contracts.evaluation_privacy_sources import EvaluationPrivacyPlan
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.task_agent import TaskAgentPlanAdmission
from gridcrew_contracts.task_agent_approval import (
    TaskAgentApprovalDocument,
    TaskAgentApprovalOpenRequest,
    TaskAgentApprovalReference,
    task_agent_approval_open_checksum,
)
from gridcrew_contracts.task_agent_approval_round import (
    ApprovalRoundPhase,
    HumanApprovalInput,
    TaskAgentApprovalRoundAdmission,
    TaskAgentApprovalWorkflowInput,
    agent_approval_child_input,
    agent_approval_workflow_input,
)
from gridcrew_temporal_workflows import (
    DATA_CONVERTER,
    DigitalEmployeeTaskWorkflow,
    HumanApprovalWorkflow,
)
from gridcrew_temporal_workflows.activity_policy import activity_options
from gridcrew_temporal_workflows.agent_approval_execution import (
    AGENT_APPROVAL_ROUND_QUERY,
    TemporalTaskAgentApprovalRoundVerifier,
    verified_approval_owner,
)
from gridcrew_temporal_workflows.constants import (
    APPROVAL_BEGIN_ACTIVITY_NAME,
    APPROVAL_WORKFLOW_NAME,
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
    from gridcrew_worker_tool.approval_activities import ApprovalControlActivities
    from gridcrew_worker_tool.task_agent_approval_opening import TaskAgentApprovalOpenActivities

    from tests.fixtures.m3_approval_round import ApprovalRoundFixture

BUILD = "gridcrew-m2-file-verifier-v1"


@pytest.fixture
def round_cache() -> str:
    return str(Path(".tools/temporal-test-server").absolute())


@workflow.defn(name=TASK_WORKFLOW_NAME)
class ApprovalRoundParentProbe:
    def __init__(self) -> None:
        self._phase, self._closing = "initializing", False
        self._agent_query = TaskAgentQueryState()

    @workflow.run
    async def run(self, request: TaskAgentApprovalOpenRequest) -> ApprovalWorkflowOutcome:
        s = self._agent_query
        self._phase = "preparing_agent_approval"
        s.approval_open_checksum = task_agent_approval_open_checksum(request)
        s.approval_open_activity_id = "prepare-agent-subject"
        s.approval_open_deadline = request.decision.inputs.deadline
        s.approval_open_generation = request.decision.inputs.context.run_generation
        reference = await workflow.execute_activity(
            PREPARE_APPROVAL,
            request,
            result_type=TaskAgentApprovalReference,
            task_queue=TASK_CONTROL_TASK_QUEUE,
            activity_id=s.approval_open_activity_id,
            **activity_options("verification", hardened=True, legacy_heartbeat=True),
        )
        s.approval_open_checksum, s.approval_open_activity_id = None, None
        s.approval_open_deadline, s.approval_open_generation = None, None
        info = workflow.info()
        frame = agent_approval_child_input(request, reference)
        assert (frame.parent.namespace, frame.parent.workflow_id, frame.parent.run_id) == (
            info.namespace,
            info.workflow_id,
            info.run_id,
        )
        self._phase, s.approval_round = "waiting_agent_approval", frame
        try:
            outcome: ApprovalWorkflowOutcome = await workflow.execute_child_workflow(
                APPROVAL_WORKFLOW_NAME,
                frame,
                id=frame.child_workflow_id,
                task_queue=TASK_WORKFLOW_TASK_QUEUE,
                result_type=ApprovalWorkflowOutcome,
                cancellation_type=workflow.ChildWorkflowCancellationType.WAIT_CANCELLATION_COMPLETED,
            )
            return outcome
        finally:
            self._closing = True

    @workflow.query(name=APPROVAL_OPEN_ADMISSION_QUERY)
    def subject_admission(self) -> TaskAgentPlanAdmission:
        return DigitalEmployeeTaskWorkflow._agent_control_admission(
            cast(DigitalEmployeeTaskWorkflow, self), "approval_open", "preparing_agent_approval"
        )

    @workflow.query(name=AGENT_APPROVAL_ROUND_QUERY)
    def round_admission(self) -> TaskAgentApprovalRoundAdmission:
        return DigitalEmployeeTaskWorkflow.agent_approval_round_admission(
            cast(DigitalEmployeeTaskWorkflow, self)
        )


class RoundActivities:
    def __init__(self, client: Client, f: ApprovalRoundFixture, mode: str) -> None:
        self.client, self.f, self.mode = client, f, mode
        self.control = ApprovalControlActivities(f.approval_store)
        self.begun = asyncio.Event()
        self.round_proof = RecordingRoundProof(client)

    @activity.defn(name=PREPARE_APPROVAL)
    async def prepare(self, request: TaskAgentApprovalOpenRequest) -> TaskAgentApprovalReference:
        info, f = activity.info(), self.f
        assert info.workflow_id and info.workflow_run_id
        f.chain.namespace, f.chain.workflow_id, f.chain.current_run_id = (
            info.namespace,
            info.workflow_id,
            info.workflow_run_id,
        )
        f.run.run_id = info.workflow_run_id
        f.subject_preparer.native = TemporalTaskAgentApprovalOpenVerifier(self.client)
        f.round_reader.native = self.round_proof
        reference = await TaskAgentApprovalOpenActivities(f.subject_preparer).prepare_approval(
            request
        )
        document = TaskAgentApprovalDocument.model_validate(
            f.subject_operations[reference.operation_id].external_receipt
        )
        f.frame = agent_approval_workflow_input(document, reference)
        if self.mode == "tamper":
            return reference.model_copy(update={"subject_checksum": "f" * 64})
        return reference

    @activity.defn(name=APPROVAL_BEGIN_ACTIVITY_NAME)
    async def begin(self, request: HumanApprovalInput) -> HumanApprovalInput:
        result = await self.control.begin_approval(request)
        self.begun.set()
        return result


class RecordingRoundProof(TemporalTaskAgentApprovalRoundVerifier):
    """Retain only the bounded native reason in this synthetic probe."""

    reason: str | None = None

    async def verify(
        self, request: TaskAgentApprovalWorkflowInput, phase: ApprovalRoundPhase
    ) -> None:
        try:
            await super().verify(request, phase)
        except ModelExecutionProofRejected as error:
            self.reason = str(error)
            raise


@pytest.mark.parametrize(
    "mode",
    [
        "approved",
        "changes_requested",
        "timeout",
        "cancel",
        "tamper",
        pytest.param("restart", marks=pytest.mark.integration),
    ],
)
async def test_original_human_child_consumes_real_subject_sources_and_strictly_replays(
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    round_cache: str,
) -> None:
    f = await ApprovalRoundFixture.create(monkeypatch, prepare_subject=False)
    plan = SimpleNamespace(
        scope=SimpleNamespace(tenant_id=f.task.tenant_id),
        assignments=[SimpleNamespace(task_id=f.task.id)],
    )
    owners = TemporalOperationOwners(
        cast(EvaluationPrivacyPlan, plan),
        activity_info=activity.info,
        approval_owner=verified_approval_owner,
    )
    read = f.blobs.get_bytes_bounded
    child_reads: list[bool] = []

    def record_read(key: str, max_bytes: int) -> bytes:
        if activity.in_activity() and activity.info().activity_type == APPROVAL_BEGIN_ACTIVITY_NAME:
            info = activity.info()
            assert info.workflow_id and info.workflow_run_id
            child_reads.append(
                owners.current()
                == NativeOperationOwner(
                    f.task.id,
                    info.workflow_id,
                    info.workflow_run_id,
                    info.activity_id,
                    info.attempt,
                    info.workflow_namespace,
                )
            )
        return read(key, max_bytes)

    monkeypatch.setattr(f.blobs, "get_bytes_bounded", record_read)
    # The time-skipping service returned a timer event 45 us before an unaligned
    # fixture deadline. Choose an exactly representable synthetic input before
    # preparing its immutable subject; production deadline checks stay strict.
    f.request = f.request.model_copy(
        update={"deadline_at": f.request.deadline_at.replace(microsecond=0)}
    )
    if mode == "restart":
        from scripts.prepare_m3_temporal_cli import prepare

        cli = await asyncio.to_thread(prepare, download=False)
        environment = await WorkflowEnvironment.start_local(
            data_converter=DATA_CONVERTER, dev_server_existing_path=str(cli), ui=False
        )
    else:
        environment = await WorkflowEnvironment.start_time_skipping(
            data_converter=DATA_CONVERTER, download_dest_dir=round_cache
        )
    async with environment as env:
        actions = RoundActivities(env.client, f, mode)
        async with Worker(
            env.client,
            task_queue=TASK_CONTROL_TASK_QUEUE,
            activities=[
                actions.prepare,
                actions.begin,
                actions.control.decide_approval,
                actions.control.timeout_approval,
            ],
            max_heartbeat_throttle_interval=timedelta(milliseconds=20),
        ):
            worker = Worker(
                env.client,
                task_queue=TASK_WORKFLOW_TASK_QUEUE,
                workflows=[ApprovalRoundParentProbe, HumanApprovalWorkflow],
                build_id="software-sdk-worker-distinct-v1",
            )
            await worker.__aenter__()
            try:
                handle = await env.client.start_workflow(
                    ApprovalRoundParentProbe.run,
                    f.request,
                    id=task_workflow_id(f.task.tenant_id, f.task.id),
                    task_queue=TASK_WORKFLOW_TASK_QUEUE,
                )
                if mode == "tamper":
                    with pytest.raises(WorkflowFailureError):
                        await asyncio.wait_for(handle.result(), timeout=12)
                    assert not f.rounds and not f.decisions
                    assert not child_reads
                else:
                    await asyncio.wait_for(actions.begun.wait(), timeout=12)
                    assert child_reads and all(child_reads)
                    if mode == "restart":
                        await worker.__aexit__(None, None, None)
                        worker = Worker(
                            env.client,
                            task_queue=TASK_WORKFLOW_TASK_QUEUE,
                            workflows=[ApprovalRoundParentProbe, HumanApprovalWorkflow],
                            build_id="software-sdk-worker-distinct-v1",
                        )
                        await worker.__aenter__()
                    if mode == "cancel":
                        await handle.cancel()
                        with pytest.raises(WorkflowFailureError):
                            await asyncio.wait_for(handle.result(), timeout=12)
                        assert not f.decisions
                    elif mode == "timeout":
                        outcome = await asyncio.wait_for(handle.result(), timeout=12)
                        assert outcome.decision == "timed_out" and len(f.decisions) == 1
                    else:
                        command = f.command(
                            "changes_requested" if mode == "changes_requested" else "approved"
                        )
                        child = env.client.get_workflow_handle(f.frame.child_workflow_id)
                        result = await child.execute_update(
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
                        assert result.phase == "completed", (result, actions.round_proof.reason)
                        outcome = await asyncio.wait_for(handle.result(), timeout=12)
                        assert outcome == result.approval_outcome and len(f.decisions) == 1
                histories = [await handle.fetch_history()]
                if mode != "tamper":
                    histories.append(
                        await env.client.get_workflow_handle(
                            f.frame.child_workflow_id
                        ).fetch_history()
                    )
                before = (
                    len(f.decisions),
                    len(f.usage_events),
                    len(f.command_receipts),
                    f.blobs.reads,
                    f.blobs.writes,
                )
                replayer = Replayer(
                    workflows=[ApprovalRoundParentProbe, HumanApprovalWorkflow],
                    data_converter=DATA_CONVERTER,
                    namespace=env.client.namespace,
                )
                for history in histories:
                    await replayer.replay_workflow(history)
                assert (
                    len(f.decisions),
                    len(f.usage_events),
                    len(f.command_receipts),
                    f.blobs.reads,
                    f.blobs.writes,
                ) == before
                assert len(f.receipts) == 1 and len(f.subject_operations) == 1
            finally:
                await worker.__aexit__(None, None, None)
