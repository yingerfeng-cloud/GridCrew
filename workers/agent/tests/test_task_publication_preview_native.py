"""Actual Task/Tool-native proof, HTTP preview, M1 and protected subject preparation.

Initial qualification/model/funding, SQL/identity/blob and compensation projection
are explicit ports. No human approval, write, real model or PostgreSQL is claimed.
"""

import asyncio
import hashlib
import json
from datetime import timedelta
from pathlib import Path

import pytest
from gridcrew_contracts import CompensateTaskResult, PrepareTaskActivityResult, TaskWorkflowInput
from gridcrew_contracts.cognition import CognitiveStepResult
from gridcrew_contracts.gateways import ModelCallInputs
from gridcrew_contracts.task_agent import (
    TaskAgentBootstrap,
    TaskAgentDecisionRequest,
    TaskAgentPlan,
)
from gridcrew_contracts.task_agent_approval import (
    TaskAgentApprovalDocument,
    TaskAgentApprovalOpenRequest,
    TaskAgentApprovalReference,
)
from gridcrew_contracts.task_agent_assignments import TaskAgentHumanAssignment
from gridcrew_contracts.task_publication_previews import (
    PREVIEW_EVIDENCE_KIND,
    TaskPublicationPreviewEvidence,
)
from gridcrew_temporal_workflows import DATA_CONVERTER, DigitalEmployeeTaskWorkflow, task_agent
from gridcrew_temporal_workflows.constants import (
    TASK_CONTROL_TASK_QUEUE,
    TASK_PREPARE_ACTIVITY_NAME,
    TASK_TOOL_TASK_QUEUE,
    TASK_WORKFLOW_TASK_QUEUE,
)
from gridcrew_temporal_workflows.model_execution import (
    COGNITIVE_ACTIVITY_NAME,
    COGNITIVE_TASK_QUEUE,
)
from gridcrew_temporal_workflows.publication_preview_execution import (
    TemporalTaskPublicationPreviewVerifier,
)
from gridcrew_temporal_workflows.task_agent_execution import (
    TemporalTaskAgentApprovalOpenVerifier,
    TemporalTaskAgentPlanVerifier,
)
from gridcrew_testing.m3_documents import DocumentStore, running_server
from gridcrew_testing.m3_publications import PublicationStore
from gridcrew_worker_tool.publication_preview_activities import TaskPublicationPreviewActivities
from gridcrew_worker_tool.task_agent_approval_opening import TaskAgentApprovalOpenActivities
from temporalio import activity
from temporalio.client import Client, WorkflowFailureError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

from tests.fixtures.m3_publication_previews import PreviewFixture
from tests.integration.test_m3_publication_protocol import OwnedService

BUILD = "gridcrew-m2-file-verifier-v1"
ROOT = Path(__file__).resolve().parents[3]


class PreviewTaskActions:
    def __init__(self, client: Client, f: PreviewFixture) -> None:
        self.client, self.f = client, f
        self.prepared = asyncio.Event()
        self.release_preparation = asyncio.Event()
        self.reference: TaskAgentApprovalReference | None = None
        self.compensations = 0
        f.checks.native = TemporalTaskPublicationPreviewVerifier(client)
        f.approvals.native = TemporalTaskAgentApprovalOpenVerifier(client)

    @activity.defn(name=TASK_PREPARE_ACTIVITY_NAME)
    async def prepare_task(self, _: TaskWorkflowInput) -> PrepareTaskActivityResult:
        info, f = activity.info(), self.f.base
        assert info.workflow_id is not None and info.workflow_run_id is not None
        f.chain.namespace, f.chain.workflow_id = info.namespace, info.workflow_id
        f.chain.current_run_id = f.run.run_id = info.workflow_run_id
        assert f.manifest.approver_principal_id is not None
        inputs = f.decision_request.inputs
        return PrepareTaskActivityResult(
            task_id=f.task.id,
            input_digest=f.task.input_digest,
            employee_release_checksum=f.release.checksum,
            input_count=len(inputs.input_references),
            requester_principal_id=f.task.requester_principal_id,
            approval_required=True,
            agent=TaskAgentBootstrap(
                inputs=inputs,
                capabilities=(f.d.skill, self.f.request.requirement.capability),
                require_approval=True,
                human_approval=TaskAgentHumanAssignment(
                    approver_principal_id=f.manifest.approver_principal_id,
                    escalation_principal_id=f.manifest.escalation_principal_id,
                ),
            ),
        )

    @activity.defn(name=COGNITIVE_ACTIVITY_NAME)
    async def cognition(self, _: ModelCallInputs) -> CognitiveStepResult:
        return self.f.base.decision_request.cognition

    @activity.defn(name=task_agent.LOAD_PLAN)
    async def plan(self, request: TaskAgentDecisionRequest) -> TaskAgentPlan:
        return await self.f.base.plan_reader.with_native(
            TemporalTaskAgentPlanVerifier(self.client)
        ).read(request)

    @activity.defn(name=task_agent.PREPARE_APPROVAL)
    async def approval(self, request: TaskAgentApprovalOpenRequest) -> TaskAgentApprovalReference:
        self.reference = await TaskAgentApprovalOpenActivities(self.f.approvals).prepare_approval(
            request
        )
        self.prepared.set()
        # The test inspects a real protected subject before a human child starts.
        # No fabricated human result is used to move this Task into writing.
        await self.release_preparation.wait()
        return self.reference

    @activity.defn(name=task_agent.COMPENSATE)
    async def compensate(self, request: TaskWorkflowInput) -> CompensateTaskResult:
        from uuid import uuid5

        self.compensations += 1
        return CompensateTaskResult(
            task_id=request.task_id,
            original_operation_id=uuid5(request.task_id, "synthetic-no-delivery"),
            compensation_operation_id=uuid5(request.task_id, "synthetic-no-write-cleanup"),
            outcome="no_delivery",
            output_artifact_id=None,
            evidence_id=None,
        )


@pytest.mark.integration
async def test_actual_Task_previews_on_Tool_queue_and_prepares_real_subject_before_cancel(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from scripts.prepare_m3_temporal_cli import prepare

    cli = await asyncio.to_thread(prepare, download=False)
    service_store = DocumentStore(tmp_path / "native-task-preview", create=True)
    with running_server(
        service_store, "fixture-only", publications=PublicationStore(service_store)
    ) as server:
        service = OwnedService(service_store, server)
        f = await PreviewFixture.create(monkeypatch, service.origin)
        async with await WorkflowEnvironment.start_local(
            data_converter=DATA_CONVERTER,
            dev_server_existing_path=str(cli),
            ip="127.0.0.1",
            ui=False,
        ) as env:
            actions = PreviewTaskActions(env.client, f)
            preview_activity = TaskPublicationPreviewActivities(f.executor)
            async with (
                Worker(
                    env.client,
                    task_queue=TASK_WORKFLOW_TASK_QUEUE,
                    workflows=[DigitalEmployeeTaskWorkflow],
                    build_id="software-sdk-worker-distinct-v1",
                ),
                Worker(
                    env.client,
                    task_queue=TASK_CONTROL_TASK_QUEUE,
                    activities=[
                        actions.prepare_task,
                        actions.plan,
                        actions.approval,
                        actions.compensate,
                    ],
                    max_heartbeat_throttle_interval=timedelta(milliseconds=20),
                ),
                Worker(env.client, task_queue=COGNITIVE_TASK_QUEUE, activities=[actions.cognition]),
                Worker(
                    env.client,
                    task_queue=TASK_TOOL_TASK_QUEUE,
                    activities=[preview_activity.preview],
                    max_heartbeat_throttle_interval=timedelta(milliseconds=20),
                ),
            ):
                handle = await env.client.start_workflow(
                    DigitalEmployeeTaskWorkflow.run,
                    TaskWorkflowInput(
                        tenant_id=f.base.task.tenant_id,
                        task_id=f.base.task.id,
                        correlation_id="actual-publication-preview",
                        trace_id="a" * 32,
                    ),
                    id="actual-publication-preview-" + f.base.task.id.hex,
                    task_queue=TASK_WORKFLOW_TASK_QUEUE,
                )
                try:
                    await asyncio.wait_for(actions.prepared.wait(), timeout=25)
                    assert actions.reference is not None
                    document = TaskAgentApprovalDocument.model_validate(
                        f.base.subject_operations[actions.reference.operation_id].external_receipt
                    )
                    actual = document.subject.steps[1].preview
                    assert actual is not None and actual.evidence_id in f.base.evidence
                    assert f.base.evidence[actual.evidence_id].source_kind == PREVIEW_EVIDENCE_KIND
                    assert len(f.metadata.uploads) == 3 and service.counts() == (0, 0)
                    assert [r["phase"] for r in service.journal()] == ["preview"]
                    captured = TaskPublicationPreviewEvidence.model_validate(
                        f.base.evidence[actual.evidence_id].verification_details
                    )
                    assert captured.dispatch.native.binding.run_id == handle.first_execution_run_id
                finally:
                    await handle.cancel()
                with pytest.raises(WorkflowFailureError):
                    await asyncio.wait_for(handle.result(), timeout=15)
                assert actions.compensations == 1 and service.counts() == (0, 0)
                history = await handle.fetch_history()
                scheduled = [
                    e.activity_task_scheduled_event_attributes
                    for e in history.events
                    if e.HasField("activity_task_scheduled_event_attributes")
                ]
                previews = [
                    e for e in scheduled if e.activity_type.name == task_agent.PUBLICATION_PREVIEW
                ]
                assert len(previews) == 1 and previews[0].task_queue.name == TASK_TOOL_TASK_QUEUE
                assert previews[0].retry_policy.maximum_attempts == 1
                assert not any(e.activity_type.name == task_agent.EXECUTE_STEP for e in scheduled)
                before = len(service.journal()), len(f.metadata.uploads), len(f.base.evidence)
                replay = await Replayer(
                    workflows=[DigitalEmployeeTaskWorkflow], data_converter=DATA_CONVERTER
                ).replay_workflow(history, raise_on_replay_failure=False)
                assert replay.replay_failure is None
                assert before == (
                    len(service.journal()),
                    len(f.metadata.uploads),
                    len(f.base.evidence),
                )
                # Preserve inspectable native identities and raw History from this
                # owned synthetic run; originals stay in the ignored local evidence area.
                evidence_dir = ROOT / ".tools/m3-publication-preview-20261018/native-captures"
                await asyncio.to_thread(evidence_dir.mkdir, parents=True, exist_ok=True)
                history_path = evidence_dir / (f.base.task.id.hex + ".history.json")
                history_raw = history.to_json().encode()
                await asyncio.to_thread(history_path.write_bytes, history_raw)
                witness = {
                    "profile": "gridcrew.test.actual-task-publication-preview.v1",
                    "task_id": str(f.base.task.id),
                    "workflow_id": handle.id,
                    "run_id": handle.first_execution_run_id,
                    "release": document.subject.release.model_dump(mode="json"),
                    "preview": actual.model_dump(mode="json"),
                    "preparation": actions.reference.model_dump(mode="json"),
                    "history_path": str(history_path.relative_to(ROOT)),
                    "history_bytes": len(history_raw),
                    "history_sha256": hashlib.sha256(history_raw).hexdigest(),
                    "strict_Replay": True,
                    "HTTP_journal_phases": [r["phase"] for r in service.journal()],
                    "actual_publications_and_receipts": list(service.counts()),
                    "explicit_boundaries": [
                        "synthetic_model_source_and_funding",
                        "SQL_identity_blob_ports",
                        "compensation_projection",
                        "no_human_decision_or_write",
                    ],
                }
                await asyncio.to_thread(
                    history_path.with_suffix(".witness.json").write_text,
                    json.dumps(witness, ensure_ascii=False, indent=2) + "\n",
                )
