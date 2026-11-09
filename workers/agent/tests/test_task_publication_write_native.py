"""Actual original Task/human child/native Tool proof/HTTP and persisted write facts.

Qualification/model/funding, SQL/identity/Blob and predecessor Skill result proof
are explicit ports. The probe terminates before a write Task receipt or delivery;
it does not claim a production write executor, Task success or compensation.
"""

import asyncio
import hashlib
import json
from contextlib import suppress
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from uuid import uuid4

import pytest
from gridcrew_contracts import (
    ApprovalCommandMessage,
    CommandProcessingResult,
    TaskWorkflowInput,
)
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.task_agent import TaskAgentReceipt, TaskAgentStepRequest
from gridcrew_contracts.task_agent_approval import (
    TaskAgentApprovalOpenRequest,
    TaskAgentApprovalReference,
)
from gridcrew_contracts.task_agent_approval_round import HumanApprovalInput
from gridcrew_contracts.task_publication_dispatches import PUBLICATION_SEND_OPERATION
from gridcrew_persistence.capability_attempt_models import ToolCallAttempt
from gridcrew_persistence.task_agent_steps import SqlTaskAgentStepReader
from gridcrew_persistence.task_publication_dispatches import BoundPublicationWriteAuthority
from gridcrew_temporal_workflows import (
    DATA_CONVERTER,
    DigitalEmployeeTaskWorkflow,
    HumanApprovalWorkflow,
    task_agent,
)
from gridcrew_temporal_workflows.agent_approval_execution import (
    TemporalTaskAgentApprovalRoundVerifier,
)
from gridcrew_temporal_workflows.constants import (
    APPROVAL_BEGIN_ACTIVITY_NAME,
    TASK_CONTROL_TASK_QUEUE,
    TASK_TOOL_TASK_QUEUE,
    TASK_WORKFLOW_TASK_QUEUE,
)
from gridcrew_temporal_workflows.model_execution import COGNITIVE_TASK_QUEUE
from gridcrew_temporal_workflows.publication_write_execution import (
    TemporalTaskPublicationWriteVerifier,
)
from gridcrew_temporal_workflows.task_agent_execution import TemporalTaskAgentStepVerifier
from gridcrew_testing.m3_documents import DocumentStore, running_server
from gridcrew_testing.m3_publications import PublicationStore
from gridcrew_tool_gateway.document_publications import DocumentPublicationGateway
from gridcrew_worker_tool.approval_activities import ApprovalControlActivities
from gridcrew_worker_tool.publication_preview_activities import TaskPublicationPreviewActivities
from gridcrew_worker_tool.task_agent_approval_opening import TaskAgentApprovalOpenActivities
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from temporalio import activity
from temporalio.client import Client, WorkflowFailureError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

from tests.fixtures.m3_publication_writes import PublicationWriteFixture
from tests.integration.test_m3_publication_protocol import OwnedService
from workers.agent.tests.test_task_publication_preview_native import PreviewTaskActions

ROOT = Path(__file__).resolve().parents[3]


class PublicationTaskActions(PreviewTaskActions):
    def __init__(self, client: Client, source: PublicationWriteFixture) -> None:
        super().__init__(client, source.p)
        self.source = source
        source.base.round_reader.native = TemporalTaskAgentApprovalRoundVerifier(client)
        self.control = ApprovalControlActivities(source.base.approval_store)
        self.begun, self.written, self.stay_pending = (
            asyncio.Event(),
            asyncio.Event(),
            asyncio.Event(),
        )
        self.prior: TaskAgentReceipt | None = None
        self.write_request: TaskAgentStepRequest | None = None

    @activity.defn(name=task_agent.PREPARE_APPROVAL)
    async def approval(self, request: TaskAgentApprovalOpenRequest) -> TaskAgentApprovalReference:
        self.reference = await TaskAgentApprovalOpenActivities(self.f.approvals).prepare_approval(
            request
        )
        self.source.frame(self.reference)
        return self.reference

    @activity.defn(name=APPROVAL_BEGIN_ACTIVITY_NAME)
    async def begin(self, request: HumanApprovalInput) -> HumanApprovalInput:
        result = await self.control.begin_approval(request)
        self.begun.set()
        return result

    @activity.defn(name=task_agent.EXECUTE_STEP)
    async def execute(self, request: TaskAgentStepRequest) -> TaskAgentReceipt:
        f = self.source
        assert request.approval is not None

        async def heartbeat() -> None:
            while True:
                activity.heartbeat({"phase": "synthetic_publication_authority_probe"})
                await asyncio.sleep(2)

        pulse = asyncio.create_task(heartbeat())
        try:
            if request.step.step_key == "verify":
                source = SqlTaskAgentStepReader(
                    cast(async_sessionmaker[AsyncSession], f.p.database),
                    f.base.producer,
                    TemporalTaskAgentStepVerifier(self.client),
                    f.p.evidence,
                )
                await source.read(request)
                # Explicit predecessor result-provenance port. This is not a real
                # File Skill result/Artifact; the write consumer is tested separately.
                self.prior = TaskAgentReceipt(
                    execution_id=uuid4(),
                    step_key=request.step.step_key,
                    capability=request.step.capability,
                    output=PayloadReference(
                        artifact_id=uuid4(), artifact_version=1, checksum="e" * 64
                    ),
                    evidence_id=uuid4(),
                    evidence_checksum="f" * 64,
                    tool_operations=1,
                )
                c = request.decision.inputs.context
                f.p.database.rows[ToolCallAttempt] = [
                    SimpleNamespace(tenant_id=c.scope.tenant_id, task_id=c.owner_id)
                ]
                return self.prior
            assert request.step.step_key == "publish" and self.prior is not None
            f.bind(request, self.prior, TemporalTaskPublicationWriteVerifier(self.client))
            checked = await f.store.prepare(request)
            gateway = DocumentPublicationGateway(
                BoundPublicationWriteAuthority(f.store, request), f.p.artifacts, f.p.credentials
            )
            actual = await gateway.publish(checked.approved.subject, checked.intent)
            assert await f.store.captured(request) == actual
            self.write_request = request
            self.written.set()
            # No fabricated write Task receipt is returned to enter delivery.
            await self.stay_pending.wait()
            raise AssertionError("Publication authority probe must stop before result application")
        finally:
            pulse.cancel()
            with suppress(asyncio.CancelledError):
                await pulse


@pytest.mark.integration
async def test_actual_Task_completed_human_child_authorizes_real_Tool_write_and_strict_Replay(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from scripts.prepare_m3_temporal_cli import prepare

    cli = await asyncio.to_thread(prepare, download=False)
    database = DocumentStore(tmp_path / "native-approved-publication", create=True)
    with running_server(
        database, "fixture-only", publications=PublicationStore(database)
    ) as server:
        service = OwnedService(database, server)
        f = await PublicationWriteFixture.create(monkeypatch, service.origin)
        async with await WorkflowEnvironment.start_local(
            data_converter=DATA_CONVERTER,
            dev_server_existing_path=str(cli),
            ip="127.0.0.1",
            ui=False,
        ) as env:
            actions = PublicationTaskActions(env.client, f)
            previews = TaskPublicationPreviewActivities(f.p.executor)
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
            ):
                handle = await env.client.start_workflow(
                    DigitalEmployeeTaskWorkflow.run,
                    TaskWorkflowInput(
                        tenant_id=f.base.task.tenant_id,
                        task_id=f.base.task.id,
                        correlation_id="actual-publication-authority",
                        trace_id="a" * 32,
                    ),
                    id="actual-publication-authority-" + f.base.task.id.hex,
                    task_queue=TASK_WORKFLOW_TASK_QUEUE,
                )
                child = None
                try:
                    await asyncio.wait_for(actions.begun.wait(), timeout=25)
                    assert service.counts() == (0, 0) and not actions.written.is_set()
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
                    await asyncio.wait_for(actions.written.wait(), timeout=35)
                    assert service.counts() == (1, 1)
                    assert [r["phase"] for r in service.journal()] == ["preview", "lookup", "write"]
                    assert (
                        actions.write_request is not None
                        and actions.write_request.approval is not None
                    )
                    ref = actions.write_request.approval
                    assert ref.child_run_id == (await child.describe()).run_id
                    sends = [
                        r
                        for r in f.base.subject_operations.values()
                        if r.operation_type == PUBLICATION_SEND_OPERATION
                    ]
                    assert len(sends) == 2 and all(r.state == "applied" for r in sends)
                finally:
                    # Abruptly end this owned probe before a result/compensation path
                    # is implemented. Termination is not presented as compensation.
                    await handle.terminate(
                        reason="Owned authority probe; no delivery/compensation claim"
                    )
                with pytest.raises(WorkflowFailureError):
                    await handle.result()
                assert child is not None and actions.write_request is not None
                histories = [await handle.fetch_history(), await child.fetch_history()]
                before = len(service.journal()), len(f.p.metadata.uploads), len(f.base.evidence)
                replay = Replayer(
                    workflows=[DigitalEmployeeTaskWorkflow, HumanApprovalWorkflow],
                    data_converter=DATA_CONVERTER,
                )
                for history in histories:
                    result = await replay.replay_workflow(history, raise_on_replay_failure=False)
                    assert result.replay_failure is None
                assert before == (
                    len(service.journal()),
                    len(f.p.metadata.uploads),
                    len(f.base.evidence),
                )
                scheduled = [
                    e.activity_task_scheduled_event_attributes
                    for e in histories[0].events
                    if e.HasField("activity_task_scheduled_event_attributes")
                ]
                steps = [e for e in scheduled if e.activity_type.name == task_agent.EXECUTE_STEP]
                assert len(steps) == 2 and all(
                    e.task_queue.name == TASK_TOOL_TASK_QUEUE for e in steps
                )
                assert not any(
                    e.activity_type.name in {task_agent.DELIVER, task_agent.RECORD_RESULT}
                    for e in scheduled
                )
                evidence_dir = ROOT / ".tools/m3-publication-authorization-20261018/native-captures"
                await asyncio.to_thread(evidence_dir.mkdir, parents=True, exist_ok=True)
                references = []
                for kind, history in zip(("Task", "approval"), histories, strict=True):
                    path = evidence_dir / (f.base.task.id.hex + "." + kind + ".history.json")
                    raw = history.to_json().encode()
                    await asyncio.to_thread(path.write_bytes, raw)
                    references.append(
                        {
                            "path": str(path.relative_to(ROOT)),
                            "bytes": len(raw),
                            "sha256": hashlib.sha256(raw).hexdigest(),
                        }
                    )
                witness = {
                    "profile": "gridcrew.test.actual-task-publication-authority.v1",
                    "task_id": str(f.base.task.id),
                    "workflow_id": handle.id,
                    "run_id": handle.first_execution_run_id,
                    "release": actions.write_request.decision.inputs.context.release.model_dump(
                        mode="json"
                    ),
                    "approval_execution": actions.write_request.approval.model_dump(mode="json")
                    if actions.write_request.approval
                    else None,
                    "physical_sends": [r.external_receipt for r in sends],
                    "histories": references,
                    "strict_Replay": True,
                    "actual_publications_and_receipts": list(service.counts()),
                    "HTTP_journal_phases": [r["phase"] for r in service.journal()],
                    "explicit_ports": [
                        "synthetic_model_and_funding",
                        "SQL_IAM_identity_Blob",
                        "predecessor_Skill_result_verification",
                    ],
                    "no_claims": [
                        "production_write_executor_registered",
                        "write_Task_receipt_or_delivery",
                        "compensation_completed",
                        "PostgreSQL_or_real_model_acceptance",
                    ],
                }
                await asyncio.to_thread(
                    (evidence_dir / (f.base.task.id.hex + ".witness.json")).write_text,
                    json.dumps(witness, ensure_ascii=False, indent=2) + "\n",
                )
