"""Actual default Tool/Artifact factories on original Task and human child, real HTTP.

Initial model/qualification/funding, SQL/IAM/blob/export and projection persistence
are explicit ports. No capability catalog, publication handler or native proof is replaced.
"""

import asyncio
import hashlib
import json
from datetime import timedelta
from pathlib import Path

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
)
from gridcrew_contracts.task_agent_approval import (
    TaskAgentApprovalOpenRequest,
    TaskAgentApprovalReference,
)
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
from gridcrew_testing.m3_documents import DocumentStore, running_server
from gridcrew_testing.m3_publications import PublicationStore
from temporalio import activity
from temporalio.client import Client, WorkflowExecutionStatus, WorkflowFailureError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker
from test_task_publication_preview_native import BUILD
from test_task_publication_result_native import ResultActions

from tests.fixtures.m3_publication_composition import default_publication_composition
from tests.fixtures.m3_publication_execution import PublicationExecutionFixture
from tests.integration.test_m3_publication_protocol import OwnedService

ROOT = Path(__file__).resolve().parents[3]


class ComposedActions(ResultActions):
    def __init__(
        self, client: Client, f: PublicationExecutionFixture, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        super().__init__(client, f, monkeypatch, cancel_after_write=False)
        self.graph, self.artifacts = default_publication_composition(f, monkeypatch, client)
        self.capabilities = self.graph.capabilities

    @activity.defn(name=task_agent.LOAD_PLAN)
    async def plan(self, request: TaskAgentDecisionRequest) -> TaskAgentPlan:
        self.execution.plan = await self.graph.plans.load_plan(request)
        return self.execution.plan

    @activity.defn(name=task_agent.PREPARE_APPROVAL)
    async def approval(self, request: TaskAgentApprovalOpenRequest) -> TaskAgentApprovalReference:
        assert self.graph.approval_opening is not None
        self.reference = await self.graph.approval_opening.prepare_approval(request)
        self.source.frame(self.reference)
        return self.reference

    @activity.defn(name=task_agent.DELIVER)
    async def deliver(self, request: TaskAgentDeliveryRequest) -> InspectTaskArtifactResult:
        self.execution.delivery_request = request
        result = await self.artifacts.deliver(request)
        self.execution.mirror_m1()
        return result


@pytest.mark.integration
@pytest.mark.parametrize("approved", [False, True])
async def test_default_factories_complete_or_refuse_original_Task_publication_and_Replay(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, approved: bool
) -> None:
    from scripts.prepare_m3_temporal_cli import prepare

    cli = await asyncio.to_thread(prepare, download=False)
    db = DocumentStore(tmp_path / "default-factory-publication", create=True)
    with running_server(db, "fixture-only", publications=PublicationStore(db)) as server:
        service = OwnedService(db, server)
        f = await PublicationExecutionFixture.create(monkeypatch, service.origin)
        async with await WorkflowEnvironment.start_local(
            data_converter=DATA_CONVERTER,
            dev_server_existing_path=str(cli),
            ip="127.0.0.1",
            ui=False,
        ) as env:
            actions = ComposedActions(env.client, f, monkeypatch)
            preview = actions.graph.publication_previews
            assert preview is not None
            controls = actions.task_controls
            async with (
                Worker(
                    env.client,
                    task_queue=TASK_WORKFLOW_TASK_QUEUE,
                    workflows=[DigitalEmployeeTaskWorkflow, HumanApprovalWorkflow],
                    build_id=BUILD,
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
                    activities=[preview.preview, actions.execute],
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
                        correlation_id="default-factory-publication",
                        trace_id="c" * 32,
                    ),
                    id="default-factory-publication-" + f.base.task.id.hex,
                    task_queue=TASK_WORKFLOW_TASK_QUEUE,
                )
                try:
                    await asyncio.wait_for(actions.begun.wait(), 25)
                    assert service.counts() == (0, 0)
                    assert [r["phase"] for r in service.journal()] == ["preview"]
                    command = f.base.command("approved" if approved else "rejected")
                    child = env.client.get_workflow_handle(f.base.frame.child_workflow_id)
                    decided = await child.execute_update(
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
                    assert decided.phase == "completed"
                    if approved:
                        result = await asyncio.wait_for(handle.result(), 40)
                        assert result.output_artifact_id is not None
                        assert service.counts() == (1, 1)
                        assert set(actions.actual_receipts) == {"verify", "publish"}
                        assert [e["state"] for e in f.control_events] == ["result_recorded"]
                    else:
                        with pytest.raises(WorkflowFailureError):
                            await asyncio.wait_for(handle.result(), 25)
                        assert service.counts() == (0, 0)
                        assert not actions.actual_receipts
                    status = (await handle.describe()).status
                    assert status is (
                        WorkflowExecutionStatus.COMPLETED
                        if approved
                        else WorkflowExecutionStatus.FAILED
                    )
                    histories = [await handle.fetch_history(), await child.fetch_history()]
                    before = len(service.journal()), len(f.p.metadata.uploads), len(f.base.evidence)
                    replay = Replayer(
                        workflows=[DigitalEmployeeTaskWorkflow, HumanApprovalWorkflow],
                        data_converter=DATA_CONVERTER,
                    )
                    for history in histories:
                        assert (
                            await replay.replay_workflow(history, raise_on_replay_failure=False)
                        ).replay_failure is None
                    assert before == (
                        len(service.journal()),
                        len(f.p.metadata.uploads),
                        len(f.base.evidence),
                    )
                    directory = ROOT / ".tools/m3-publication-composition-20261018/native-captures"
                    directory.mkdir(parents=True, exist_ok=True)
                    references = []
                    for label, history in zip(("Task", "approval"), histories, strict=True):
                        path = directory / (f.base.task.id.hex + f".{label}.history.json")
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
                        "task_id": str(f.base.task.id),
                        "workflow_id": handle.id,
                        "run_id": handle.first_execution_run_id,
                        "approved": approved,
                        "native_close": status.name,
                        "histories": references,
                        "strict_Replay": True,
                        "default_Tool_Artifact_factories": True,
                        "HTTP_journal_phases": [r["phase"] for r in service.journal()],
                        "external_publications_and_receipts": list(service.counts()),
                        "actual_receipts": {
                            k: v.model_dump(mode="json") for k, v in actions.actual_receipts.items()
                        },
                        "explicit_ports": [
                            "SQL_IAM_Blob_export",
                            "initial_model_qualification_funding",
                            "execution_projection_persistence",
                        ],
                        "no_claims": [
                            "PostgreSQL_or_real_model_or_whole_S4_passed",
                            "runtime_started_outside_owned_test",
                        ],
                    }
                    (directory / (f.base.task.id.hex + ".witness.json")).write_text(
                        json.dumps(witness, ensure_ascii=False, indent=2) + "\n"
                    )
                finally:
                    if (await handle.describe()).status is WorkflowExecutionStatus.RUNNING:
                        await handle.terminate(reason="Owned default factory probe cleanup")
