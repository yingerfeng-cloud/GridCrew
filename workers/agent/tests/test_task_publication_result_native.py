"""Original Task/human child, actual preceding Skill, HTTP, result and delivery.

Model/funding qualification, SQL/IAM identities/blob persistence and execution
projection persistence are explicit ports. The original lifecycle, all native
proofs, gateways, M1 algorithms, protected results and controls are actual code.
"""

import asyncio
import hashlib
import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from gridcrew_contracts import (
    ApprovalCommandMessage,
    CommandProcessingResult,
    InspectTaskArtifactResult,
    TaskWorkflowInput,
)
from gridcrew_contracts.task_agent import (
    TaskAgentDecisionRequest,
    TaskAgentDeliveryRequest,
    TaskAgentPlan,
    TaskAgentReceipt,
    TaskAgentStepRequest,
)
from gridcrew_contracts.task_publication_results import TaskPublicationResultDocument
from gridcrew_temporal_workflows import (
    DATA_CONVERTER,
    DigitalEmployeeTaskWorkflow,
    HumanApprovalWorkflow,
    task_agent,
)
from gridcrew_temporal_workflows.constants import (
    TASK_ARTIFACT_TASK_QUEUE,
    TASK_CONTROL_TASK_QUEUE,
    TASK_TOOL_TASK_QUEUE,
    TASK_WORKFLOW_TASK_QUEUE,
)
from gridcrew_temporal_workflows.model_execution import COGNITIVE_TASK_QUEUE
from gridcrew_temporal_workflows.publication_write_execution import (
    TemporalTaskPublicationWriteVerifier,
)
from gridcrew_temporal_workflows.task_agent_execution import (
    TemporalTaskAgentDeliveryVerifier,
    TemporalTaskAgentStepVerifier,
)
from gridcrew_testing.m3_documents import DocumentStore, running_server
from gridcrew_testing.m3_publications import PublicationStore
from gridcrew_worker_artifact.task_delivery import TaskAgentDeliveryActivities
from gridcrew_worker_tool.capability_activities import TaskCapabilityActivities
from gridcrew_worker_tool.publication_preview_activities import TaskPublicationPreviewActivities
from gridcrew_worker_tool.task_agent_controls import TaskAgentControlActivities
from temporalio import activity
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

from tests.fixtures.m3_evaluation_history import read_native_task_source
from tests.fixtures.m3_publication_execution import PublicationExecutionFixture
from tests.integration.test_m3_publication_protocol import OwnedService
from workers.agent.tests.test_task_publication_preview_native import BUILD
from workers.agent.tests.test_task_publication_write_native import PublicationTaskActions

ROOT = Path(__file__).resolve().parents[3]


class ResultActions(PublicationTaskActions):
    def __init__(
        self,
        client: Client,
        execution: PublicationExecutionFixture,
        monkeypatch: pytest.MonkeyPatch,
        *,
        cancel_after_write: bool,
    ) -> None:
        super().__init__(client, execution.f)
        self.execution, self.cancel_after_write = execution, cancel_after_write
        execution.compose(
            TemporalTaskAgentStepVerifier(client), TemporalTaskPublicationWriteVerifier(client)
        )
        self.capabilities = TaskCapabilityActivities(execution.executor)
        self.task_controls = TaskAgentControlActivities(execution.controls(monkeypatch))
        self.actual_receipts: dict[str, TaskAgentReceipt] = {}

    @activity.defn(name=task_agent.LOAD_PLAN)
    async def plan(self, request: TaskAgentDecisionRequest) -> TaskAgentPlan:
        self.execution.plan = await super().plan(request)
        return self.execution.plan

    @activity.defn(name=task_agent.EXECUTE_STEP)
    async def execute(self, request: TaskAgentStepRequest) -> TaskAgentReceipt:
        receipt = await self.capabilities.execute_step(request)
        self.actual_receipts[request.step.step_key] = receipt
        if request.step.step_key == "publish":
            self.execution.request, self.write_request = request, request
            self.written.set()
            if self.cancel_after_write:
                # The actual external/M1 result exists, but no Task step receipt
                # has been returned. Cancellation must retain manual handling.
                while True:
                    activity.heartbeat({"phase": "actual_publication_result_captured"})
                    await asyncio.sleep(0.1)
        return receipt

    @activity.defn(name=task_agent.DELIVER)
    async def deliver(self, request: TaskAgentDeliveryRequest) -> InspectTaskArtifactResult:
        publisher = self.execution.delivery(
            self.actual_receipts["publish"], TemporalTaskAgentDeliveryVerifier(self.client)
        )
        assert request == self.execution.delivery_request
        result = await TaskAgentDeliveryActivities(publisher).deliver(request)
        self.execution.mirror_m1()
        return result


async def phase(handle: Any, expected: str) -> dict[str, Any]:
    async def poll() -> dict[str, Any]:
        while True:
            current: dict[str, Any] = await handle.query("state")
            if current["phase"] == expected:
                return current
            await asyncio.sleep(0.05)

    return await asyncio.wait_for(poll(), 25)


@pytest.mark.integration
@pytest.mark.parametrize("cancel_after_write", [False, True])
async def test_original_Task_publication_result_delivery_or_pending_and_Replay(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, cancel_after_write: bool
) -> None:
    from scripts.prepare_m3_temporal_cli import prepare

    cli = await asyncio.to_thread(prepare, download=False)
    database = DocumentStore(tmp_path / "publication-result-native", create=True)
    with running_server(
        database, "fixture-only", publications=PublicationStore(database)
    ) as server:
        service = OwnedService(database, server)
        f = await PublicationExecutionFixture.create(monkeypatch, service.origin)
        async with await WorkflowEnvironment.start_local(
            data_converter=DATA_CONVERTER,
            dev_server_existing_path=str(cli),
            ip="127.0.0.1",
            ui=False,
        ) as env:
            actions = ResultActions(
                env.client, f, monkeypatch, cancel_after_write=cancel_after_write
            )
            previews = TaskPublicationPreviewActivities(f.p.executor)
            controls = actions.task_controls
            async with (
                Worker(
                    env.client,
                    task_queue=TASK_WORKFLOW_TASK_QUEUE,
                    workflows=[DigitalEmployeeTaskWorkflow, HumanApprovalWorkflow],
                    build_id="software-sdk-worker-distinct-v1",
                ),
                Worker(
                    env.client,
                    task_queue=TASK_CONTROL_TASK_QUEUE,
                    activities=[
                        actions.prepare_task,
                        actions.plan,
                        actions.approval,
                        actions.begin,
                        actions.control.decide_approval,
                        actions.control.timeout_approval,
                        controls.record_result,
                        controls.compensate_result,
                        controls.mark_pending,
                    ],
                    max_heartbeat_throttle_interval=timedelta(milliseconds=20),
                ),
                Worker(env.client, task_queue=COGNITIVE_TASK_QUEUE, activities=[actions.cognition]),
                Worker(
                    env.client,
                    task_queue=TASK_TOOL_TASK_QUEUE,
                    activities=[previews.preview, actions.execute],
                    max_heartbeat_throttle_interval=timedelta(milliseconds=20),
                ),
                Worker(
                    env.client,
                    task_queue=TASK_ARTIFACT_TASK_QUEUE,
                    activities=[actions.deliver],
                    max_heartbeat_throttle_interval=timedelta(milliseconds=20),
                ),
            ):
                handle = await env.client.start_workflow(
                    DigitalEmployeeTaskWorkflow.run,
                    TaskWorkflowInput(
                        tenant_id=f.base.task.tenant_id,
                        task_id=f.base.task.id,
                        correlation_id="actual-publication-result",
                        trace_id="a" * 32,
                    ),
                    id="actual-publication-result-" + f.base.task.id.hex,
                    task_queue=TASK_WORKFLOW_TASK_QUEUE,
                )
                try:
                    await asyncio.wait_for(actions.begun.wait(), 25)
                    command = f.base.command("approved")
                    child = env.client.get_workflow_handle(f.base.frame.child_workflow_id)
                    accepted = await child.execute_update(
                        "decide",
                        ApprovalCommandMessage(
                            tenant_id=f.base.task.tenant_id,
                            task_id=f.base.task.id,
                            approval_id=f.base.frame.approval_id,
                            command_id=command.command_id,
                            round=1,
                        ),
                        result_type=CommandProcessingResult,
                    )
                    assert accepted.phase == "completed" and accepted.result_code == "approved"
                    await asyncio.wait_for(actions.written.wait(), 40)
                    assert service.counts() == (1, 1)
                    assert [r["phase"] for r in service.journal()] == ["preview", "lookup", "write"]
                    pending = None
                    if cancel_after_write:
                        await handle.cancel()
                        pending = await phase(handle, "compensation_pending")
                        assert [e["state"] for e in f.control_events] == ["compensation_pending"]
                        assert (await handle.describe()).status is WorkflowExecutionStatus.RUNNING
                    else:
                        result = await asyncio.wait_for(handle.result(), 30)
                        assert result.output_artifact_id is not None
                        assert [e["state"] for e in f.control_events] == ["result_recorded"]
                    native_approval = None
                    original = None
                    if not cancel_after_write:
                        from gridcrew_temporal_workflows.evaluation_approvals import (
                            TemporalHistoricalApprovalReader,
                        )

                        assert actions.write_request is not None
                        assert handle.first_execution_run_id is not None
                        original = await read_native_task_source(
                            env.client,
                            handle.id,
                            handle.first_execution_run_id,
                            actions.write_request.decision.inputs,
                            BUILD,
                        )
                        native_approval = await TemporalHistoricalApprovalReader(
                            env.client
                        ).read_approval(original, actions.write_request, f.base.frame)
                        assert native_approval.outcome == accepted.approval_outcome
                    receipt = actions.actual_receipts["publish"]
                    document = TaskPublicationResultDocument.model_validate(
                        f.base.evidence[receipt.evidence_id].verification_details
                    )
                    assert document.task_receipt() == receipt
                    histories = [await handle.fetch_history(), await child.fetch_history()]
                    before = (
                        len(service.journal()),
                        len(f.p.metadata.uploads),
                        len(f.base.evidence),
                        len(f.control_events),
                    )
                    replayer = Replayer(
                        workflows=[DigitalEmployeeTaskWorkflow, HumanApprovalWorkflow],
                        data_converter=DATA_CONVERTER,
                    )
                    for history in histories:
                        replay = await replayer.replay_workflow(
                            history, raise_on_replay_failure=False
                        )
                        assert replay.replay_failure is None
                    assert before == (
                        len(service.journal()),
                        len(f.p.metadata.uploads),
                        len(f.base.evidence),
                        len(f.control_events),
                    )
                    scheduled = [
                        e.activity_task_scheduled_event_attributes
                        for e in histories[0].events
                        if e.HasField("activity_task_scheduled_event_attributes")
                    ]
                    assert (
                        len(
                            [
                                e
                                for e in scheduled
                                if e.activity_type.name == task_agent.EXECUTE_STEP
                                and e.task_queue.name == TASK_TOOL_TASK_QUEUE
                            ]
                        )
                        == 2
                    )
                    assert len(
                        [
                            e
                            for e in scheduled
                            if e.activity_type.name == task_agent.DELIVER
                            and e.task_queue.name == TASK_ARTIFACT_TASK_QUEUE
                        ]
                    ) == (0 if cancel_after_write else 1)
                    evidence_dir = ROOT / ".tools/m3-publication-results-20261018/native-captures"
                    evidence_dir.mkdir(parents=True, exist_ok=True)
                    references = []
                    for kind, history in zip(("Task", "approval"), histories, strict=True):
                        path = evidence_dir / (f.base.task.id.hex + f".{kind}.history.json")
                        raw = history.to_json().encode()
                        path.write_bytes(raw)
                        references.append(
                            {
                                "path": str(path.relative_to(ROOT)),
                                "bytes": len(raw),
                                "sha256": hashlib.sha256(raw).hexdigest(),
                            }
                        )
                    witness = {
                        "profile": "gridcrew.test.actual-task-publication-result.v1",
                        "task_id": str(f.base.task.id),
                        "workflow_id": handle.id,
                        "run_id": handle.first_execution_run_id,
                        "actual_receipts": {
                            k: v.model_dump(mode="json") for k, v in actions.actual_receipts.items()
                        },
                        "publication_result": document.model_dump(mode="json"),
                        "native_approval_source": native_approval.model_dump(mode="json")
                        if native_approval is not None
                        else None,
                        "native_case_source": original.model_dump(mode="json")
                        if original is not None
                        else None,
                        "control_events": f.control_events,
                        "pending_state": pending,
                        "histories": references,
                        "strict_Replay": True,
                        "HTTP_journal_phases": [r["phase"] for r in service.journal()],
                        "explicit_ports": [
                            "synthetic_model_and_funding",
                            "SQL_IAM_identity_Blob",
                            "execution_projection_persistence",
                        ],
                        "no_claims": [
                            "default_publication_Tool_enabled",
                            "external_write_rollback_or_manual_reconciliation_completed",
                            "PostgreSQL_or_real_model_acceptance",
                        ],
                    }
                    (evidence_dir / (f.base.task.id.hex + ".witness.json")).write_text(
                        json.dumps(witness, ensure_ascii=False, indent=2, default=str) + "\n"
                    )
                finally:
                    if (await handle.describe()).status is WorkflowExecutionStatus.RUNNING:
                        await handle.terminate(
                            reason="Owned probe cleanup after evidence; does not claim compensation"
                        )
