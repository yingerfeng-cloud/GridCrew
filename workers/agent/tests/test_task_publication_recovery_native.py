"""Original Task, real HTTP and original human recovery Update; SQL/IAM/blob/model are ports."""

import asyncio
import hashlib
import json
import socket
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from gridcrew_contracts import ApprovalCommandMessage, CommandProcessingResult, TaskWorkflowInput
from gridcrew_contracts.task_agent import TaskAgentReceipt, TaskAgentStepRequest
from gridcrew_dispatcher.main import TemporalCommandClient
from gridcrew_temporal_workflows import (
    DATA_CONVERTER,
    DigitalEmployeeTaskWorkflow,
    HumanApprovalWorkflow,
    task_agent,
)
from gridcrew_temporal_workflows.constants import (
    TASK_CONTROL_TASK_QUEUE,
    TASK_TOOL_TASK_QUEUE,
    TASK_WORKFLOW_TASK_QUEUE,
)
from gridcrew_temporal_workflows.model_execution import COGNITIVE_TASK_QUEUE
from gridcrew_testing.m3_documents import DocumentStore, running_server
from gridcrew_testing.m3_publications import PublicationStore
from gridcrew_worker_tool.publication_preview_activities import TaskPublicationPreviewActivities
from gridcrew_worker_tool.task_lifecycle import TaskLifecycleActivities
from temporalio import activity
from temporalio.client import Client, WorkflowExecutionStatus, WorkflowFailureError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker
from test_task_publication_preview_native import BUILD
from test_task_publication_result_native import ResultActions, phase

from tests.fixtures.m3_publication_execution import PublicationExecutionFixture
from tests.fixtures.m3_publication_recovery import PublicationRecoveryFixture
from tests.integration.test_m3_publication_protocol import OwnedService

ROOT = Path(__file__).resolve().parents[3]


class RecoveryActions(ResultActions):
    def __init__(
        self,
        client: Client,
        execution: PublicationExecutionFixture,
        monkeypatch: pytest.MonkeyPatch,
        unknown: bool,
    ) -> None:
        super().__init__(client, execution, monkeypatch, cancel_after_write=not unknown)
        self.unknown = unknown
        self.human = PublicationRecoveryFixture(execution, monkeypatch)
        self.lifecycle = TaskLifecycleActivities(self.human.lifecycle, client)

    @activity.defn(name=task_agent.EXECUTE_STEP)
    async def execute(self, request: TaskAgentStepRequest) -> TaskAgentReceipt:
        if request.step.step_key == "publish" and self.unknown:
            self.execution.request, self.write_request = request, request
            # The actual lost wire reply becomes an unresolved result. The original
            # Task, rather than a fake command result, must enter controlled recovery.
            return await self.capabilities.execute_step(request)
        return await super().execute(request)


@pytest.mark.integration
@pytest.mark.parametrize("unknown", [False, True])
async def test_original_Task_manual_publication_recovery_and_strict_Replay(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, unknown: bool
) -> None:
    from scripts.prepare_m3_temporal_cli import prepare

    cli = await asyncio.to_thread(prepare, download=False)
    store = DocumentStore(tmp_path / "manual-publication-native", create=True)
    with running_server(store, "fixture-only", publications=PublicationStore(store)) as server:
        service = OwnedService(store, server)
        if unknown:
            original: Any = server.RequestHandlerClass

            def drop(self: Any, status: int, body: dict[str, Any]) -> None:
                if self.command == "PUT" and body.get("effect") == "write":
                    self.close_connection = True
                    self.connection.shutdown(socket.SHUT_RDWR)
                    return
                original.reply(self, status, body)

            server.RequestHandlerClass = type("OwnedRecoveryDrop", (original,), {"reply": drop})
        f = await PublicationExecutionFixture.create(monkeypatch, service.origin)
        async with await WorkflowEnvironment.start_local(
            data_converter=DATA_CONVERTER,
            dev_server_existing_path=str(cli),
            ip="127.0.0.1",
            ui=False,
        ) as env:
            actions = RecoveryActions(env.client, f, monkeypatch, unknown)
            controls, lifecycle = actions.task_controls, actions.lifecycle
            preview = TaskPublicationPreviewActivities(f.p.executor)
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
                        lifecycle.accept_recovery,
                        lifecycle.complete_recovery,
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
            ):
                handle = await env.client.start_workflow(
                    DigitalEmployeeTaskWorkflow.run,
                    TaskWorkflowInput(
                        tenant_id=f.base.task.tenant_id,
                        task_id=f.base.task.id,
                        correlation_id="actual-manual-publication",
                        trace_id="a" * 32,
                    ),
                    id="actual-manual-publication-" + f.base.task.id.hex,
                    task_queue=TASK_WORKFLOW_TASK_QUEUE,
                )
                try:
                    await asyncio.wait_for(actions.begun.wait(), 25)
                    human_command = f.base.command("approved")
                    child = env.client.get_workflow_handle(f.base.frame.child_workflow_id)
                    approved = await child.execute_update(
                        "decide",
                        ApprovalCommandMessage(
                            tenant_id=f.base.task.tenant_id,
                            task_id=f.base.task.id,
                            approval_id=f.base.frame.approval_id,
                            command_id=human_command.command_id,
                            round=1,
                        ),
                        result_type=CommandProcessingResult,
                    )
                    assert approved.result_code == "approved" and approved.phase == "completed"
                    if not unknown:
                        await asyncio.wait_for(actions.written.wait(), 40)
                        await handle.cancel()
                    pending = await phase(handle, "compensation_pending")
                    assert service.counts() == (1, 1)
                    f.mirror_m1()
                    actions.human.projection(int(pending["projection_sequence"]))
                    view = await actions.human.commands.get_publication_recovery(
                        actions.human.operator, f.base.task.id
                    )
                    assert view.effect == ("unknown" if unknown else "recorded")
                    message = await actions.human.command()
                    actual = await handle.execute_update(
                        "resume_compensation",
                        message,
                        id=str(message.command_id),
                        result_type=CommandProcessingResult,
                    )
                    assert (
                        actual.phase == "completed"
                        and actual.result_code == "publication_manually_handled"
                    )
                    assert actual.result_summary["external_effect_reversed"] is False
                    assert actual.result_summary["disposition"] == (
                        "accept_unknown_effect" if unknown else "retain_recorded_effect"
                    )
                    with pytest.raises(WorkflowFailureError):
                        await asyncio.wait_for(handle.result(), 25)
                    status = await handle.describe()
                    assert status.status is not None
                    assert status.status.name == ("FAILED" if unknown else "CANCELED")
                    repaired = await TemporalCommandClient(
                        env.client, actions.human.lifecycle
                    )._repair_recovery(actions.human.dispatch(message), message)
                    assert repaired == actual
                    assert [r["phase"] for r in service.journal()] == ["preview", "lookup", "write"]
                    assert [e["state"] for e in f.control_events] == [
                        "compensation_pending",
                        "manual_handled",
                    ]
                    histories = [await handle.fetch_history(), await child.fetch_history()]
                    before = (
                        len(service.journal()),
                        len(f.p.metadata.uploads),
                        len(f.base.evidence),
                        len(f.control_events),
                    )
                    replay = Replayer(
                        workflows=[DigitalEmployeeTaskWorkflow, HumanApprovalWorkflow],
                        data_converter=DATA_CONVERTER,
                    )
                    for history in histories:
                        result = await replay.replay_workflow(
                            history, raise_on_replay_failure=False
                        )
                        assert result.replay_failure is None
                    assert before == (
                        len(service.journal()),
                        len(f.p.metadata.uploads),
                        len(f.base.evidence),
                        len(f.control_events),
                    )
                    directory = ROOT / ".tools/m3-publication-recovery-20261018/native-captures"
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
                        "profile": "gridcrew.test.actual-publication-manual-recovery.v1",
                        "task_id": str(f.base.task.id),
                        "workflow_id": handle.id,
                        "run_id": handle.first_execution_run_id,
                        "original_effect": view.effect,
                        "recovery_command": message.model_dump(mode="json"),
                        "actual_recovery_receipt": actual.model_dump(mode="json"),
                        "native_close": status.status.name,
                        "histories": references,
                        "strict_Replay": True,
                        "actual_History_recovery_receipt_adapter": True,
                        "HTTP_journal_phases": [r["phase"] for r in service.journal()],
                        "external_publications_and_receipts": list(service.counts()),
                        "ports": [
                            "SQL_IAM_identity_Blob",
                            "initial_model_qualification_funding",
                            "execution_projection_persistence",
                        ],
                        "no_claims": [
                            "external_effect_reversed",
                            "PostgreSQL_real_model_or_whole_S4_passed",
                            "default_publication_enabled",
                        ],
                    }
                    (directory / (f.base.task.id.hex + ".witness.json")).write_text(
                        json.dumps(witness, ensure_ascii=False, indent=2) + "\n"
                    )
                finally:
                    if (await handle.describe()).status is WorkflowExecutionStatus.RUNNING:
                        await handle.terminate(
                            reason="Owned manual-recovery probe cleanup; not effect reversal"
                        )
