"""Real archived native approval parsing and actual durable producer/source algorithms.

Offline SDK, SQL, IAM and blob ports are explicit; the archive came from the
separate successful owned Temporal Task/human-child/HTTP test.
"""

import asyncio
from importlib.resources import files as real_files
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_contracts.evaluation_approvals import HistoricalNativeApproval
from gridcrew_contracts.evaluation_native import EvaluationNativeUnavailable
from gridcrew_contracts.task_agent_approval_round import TaskAgentApprovalWorkflowInput
from gridcrew_contracts.task_commands import ApprovalWorkflowOutcome
from gridcrew_persistence.approval_facts import _outcome_from_decision
from gridcrew_persistence.evaluation_content_sources import SqlEvaluationContentSources
from gridcrew_temporal_workflows import DATA_CONVERTER
from temporalio.api.common.v1 import Payloads
from temporalio.client import WorkflowExecutionStatus

from tests.fixtures.m3_evaluation_approvals import ApprovalHistoryFixture
from tests.fixtures.m3_evaluation_publication_contents import EvaluationPublicationFixture


async def test_actual_archived_parent_and_child_results_need_only_pinned_reads() -> None:
    f = await ApprovalHistoryFixture.create()
    proof = await f.read()
    assert proof.outcome.decision == "approved"
    assert proof.parent_history_checksum == f.native.history_checksum
    assert f.request.approval is not None
    assert proof.child_run_id == f.request.approval.child_run_id
    assert f.calls == [
        "handle",
        "parent:describe",
        "parent:history",
        "parent:describe",
        "handle",
        "child:describe",
        "child:history",
        "child:describe",
    ]


@pytest.mark.parametrize("change", ["namespace", "parent_run", "unrelated_frame", "running"])
async def test_unrelated_or_live_approval_source_has_no_native_read(change: str) -> None:
    f = await ApprovalHistoryFixture.create()
    if change == "namespace":
        f.namespace = "other"
    elif change == "parent_run":
        f.native = f.native.model_copy(
            update={"target": f.native.target.model_copy(update={"run_id": "other"})}
        )
    elif change == "unrelated_frame":
        f.frame = f.frame.model_copy(update={"task_id": uuid4()})
    else:
        f.native = f.native.model_copy(update={"status": "running"})
    with pytest.raises(EvaluationNativeUnavailable):
        await f.read()
    assert not f.calls


@pytest.mark.parametrize("change", ["gap", "type", "history_changed", "oversize"])
async def test_parent_history_requires_complete_unchanged_bounded_source(change: str) -> None:
    f = await ApprovalHistoryFixture.create()
    if change == "gap":
        f.parent.events[2].event_id += 1
    elif change == "type":
        f.parent.description.workflow_type = "OtherWorkflow"
    elif change == "history_changed":
        f.parent.after_history = lambda: setattr(f.parent.description, "history_length", 1)
    else:
        f.parent.events[0].workflow_execution_started_event_attributes.input.payloads[0].data = (
            b"x" * 8388609
        )
    with pytest.raises(EvaluationNativeUnavailable):
        await f.read()
    assert "child:history" not in f.calls


@pytest.mark.parametrize("change", ["start_link", "child_run", "frame", "decision", "credit"])
async def test_rehashed_parent_still_must_preserve_approval_causality(change: str) -> None:
    f = await ApprovalHistoryFixture.create()
    end = next(
        e
        for e in f.parent.events
        if e.HasField("child_workflow_execution_completed_event_attributes")
    )
    attr = end.child_workflow_execution_completed_event_attributes
    if change == "start_link":
        attr.started_event_id = 1
    elif change == "child_run":
        attr.workflow_execution.run_id = "other"
    elif change == "frame":
        init = next(
            e
            for e in f.parent.events
            if e.HasField("start_child_workflow_execution_initiated_event_attributes")
        )
        frame = f.frame.model_copy(update={"approver_principal_id": uuid4()})
        init.start_child_workflow_execution_initiated_event_attributes.input.CopyFrom(
            Payloads(payloads=await DATA_CONVERTER.encode([frame]))
        )
    elif change == "decision":
        outcome = (await DATA_CONVERTER.decode(attr.result.payloads, [ApprovalWorkflowOutcome]))[0]
        outcome = outcome.model_copy(update={"decision": "rejected"})
        attr.result.CopyFrom(Payloads(payloads=await DATA_CONVERTER.encode([outcome])))
    else:
        first = next(
            e
            for e in f.parent.events
            if e.HasField("activity_task_scheduled_event_attributes")
            and e.activity_task_scheduled_event_attributes.activity_type.name
            == "gridcrew.task.agent.execute_step.v1"
        )
        first.activity_task_scheduled_event_attributes.workflow_task_completed_event_id = 1
    f.refresh_parent()
    with pytest.raises(EvaluationNativeUnavailable):
        await f.read()


@pytest.mark.parametrize("change", ["parent", "run_status", "input", "result", "gap", "changed"])
async def test_independent_child_history_cannot_be_replaced_by_parent_claim(change: str) -> None:
    f = await ApprovalHistoryFixture.create()
    if change == "parent":
        f.child.description.raw_description.workflow_execution_info.parent_execution.run_id = (
            "other"
        )
    elif change == "run_status":
        f.child.description.status = WorkflowExecutionStatus.RUNNING
    elif change == "input":
        frame = f.frame.model_copy(update={"approver_principal_id": uuid4()})
        f.child.events[0].workflow_execution_started_event_attributes.input.CopyFrom(
            Payloads(payloads=await DATA_CONVERTER.encode([frame]))
        )
    elif change == "result":
        attr = f.child.events[-1].workflow_execution_completed_event_attributes
        outcome = (await DATA_CONVERTER.decode(attr.result.payloads, [ApprovalWorkflowOutcome]))[0]
        attr.result.CopyFrom(
            Payloads(
                payloads=await DATA_CONVERTER.encode(
                    [outcome.model_copy(update={"command_id": uuid4()})]
                )
            )
        )
    elif change == "gap":
        f.child.events[2].event_id += 1
    else:
        f.child.after_history = lambda: setattr(f.child.description, "history_length", 1)
    with pytest.raises(EvaluationNativeUnavailable):
        await f.read()


@pytest.mark.parametrize("error", [TimeoutError, asyncio.CancelledError])
async def test_history_timeout_is_bounded_and_cancellation_propagates(
    error: type[BaseException],
) -> None:
    f = await ApprovalHistoryFixture.create()
    f.child.error = error("synthetic private SDK diagnostic")
    with pytest.raises(
        EvaluationNativeUnavailable if error is TimeoutError else asyncio.CancelledError
    ) as caught:
        await f.read()
    if error is TimeoutError:
        assert "synthetic private" not in str(caught.value)


class ApprovalNativePort:
    verifier_checksum = "e" * 64

    def __init__(self, source: EvaluationPublicationFixture) -> None:
        self.source, self.calls = source, 0
        self.on_read: Any = None
        self.drift = False
        self.large = False

    async def read_approval(
        self, parent: Any, request: Any, frame: TaskAgentApprovalWorkflowInput
    ) -> HistoricalNativeApproval:
        self.calls += 1
        f = self.source.f.base
        assert frame == f.frame and request == self.source.f.request
        assert request.approval is not None
        if self.on_read:
            self.on_read(self.calls)
        outcome = _outcome_from_decision(f.rounds[frame.approval_id, frame.round], f.decisions[0])
        return HistoricalNativeApproval(
            parent_history_checksum=parent.history_checksum,
            child_workflow_id=frame.child_workflow_id,
            child_run_id=request.approval.child_run_id,
            initiated_event_id=3,
            completed_event_id=6,
            child_history_checksum="b" * 64 if self.drift and self.calls > 1 else "a" * 64,
            child_history_bytes=8388608 if self.large else 1024,
            child_event_count=8,
            outcome=outcome,
        )


async def source(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> tuple[EvaluationPublicationFixture, ApprovalNativePort]:
    x = await EvaluationPublicationFixture.create(monkeypatch, tmp_path)
    port = ApprovalNativePort(x)
    old = x.reader
    x.reader = SqlEvaluationContentSources(
        old._inventory,
        old._decisions,
        old._contracts,
        old._file_inspector,
        publication_environments=old._publication_environments,
        native_approvals=port,
    )
    return x, port


async def test_native_outcome_is_compared_to_actual_durable_human_producers(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    x, port = await source(monkeypatch, tmp_path)
    result = await x.collect()
    p = next(p for p in result.publications if p.kind == "publication")
    assert p.approval_verification == "native_outcome_verified"
    assert p.approval_native_checksum is not None and port.calls == 2
    assert result.assessment == "not_scored" and p.service_journal_verification == "not_verified"
    assert x.transport.phases == ["preview", "lookup", "write"]


@pytest.mark.parametrize("change", ["round", "command", "receipt", "authorization", "actor"])
async def test_native_result_does_not_replace_original_durable_approval_facts(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    change: str,
) -> None:
    x, _ = await source(monkeypatch, tmp_path)
    f = x.f.base
    if change == "round":
        next(iter(f.rounds.values())).child_run_id = "different"
    elif change == "command":
        next(iter(f.commands.values())).payload = {"decision": "approved"}
    elif change == "receipt":
        next(r for r in f.command_receipts if r.phase == "completed").run_id = "different"
    elif change == "authorization":
        f.decisions[0].authorization_result = {"allowed": False}
    else:
        f.principals[f.decisions[0].decided_by].actor_type = "service"
    with pytest.raises(InvalidMutation):
        await x.collect()


async def test_current_read_denial_precedes_native_child_io(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    x, port = await source(monkeypatch, tmp_path)
    x.f.p.iam.denied.add("approval:read")
    with pytest.raises(AuthorizationDenied):
        await x.collect()
    assert port.calls == 0


async def test_native_read_revocation_blocks_export(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    x, port = await source(monkeypatch, tmp_path)
    port.on_read = lambda _: x.f.p.iam.denied.add("approval:read")
    with pytest.raises(AuthorizationDenied):
        await x.collect()


async def test_second_native_snapshot_cannot_change_after_content_io(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    x, port = await source(monkeypatch, tmp_path)
    port.drift = True
    with pytest.raises(InvalidMutation, match="native approval changed"):
        await x.collect()


async def test_disabled_original_approver_does_not_become_current_execution_identity(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    x, _ = await source(monkeypatch, tmp_path)
    f = x.f.base
    f.principals[f.decisions[0].decided_by].status = "disabled"
    result = await x.collect()
    assert any(p.approval_verification == "native_outcome_verified" for p in result.publications)


async def test_durable_command_change_during_final_native_io_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    x, port = await source(monkeypatch, tmp_path)

    def change(number: int) -> None:
        if number == 2:
            next(iter(x.f.base.commands.values())).payload = {"decision": "rejected"}

    port.on_read = change
    with pytest.raises(InvalidMutation, match="facts changed"):
        await x.collect()


async def test_child_history_uses_the_same_case_native_byte_budget(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    x, port = await source(monkeypatch, tmp_path)
    port.large = True
    with pytest.raises(InvalidMutation, match="native byte bound"):
        await x.collect()


@pytest.mark.parametrize("change", ["encoding", "duplicate_json"])
async def test_child_payload_requires_the_original_bounded_json_codec(change: str) -> None:
    f = await ApprovalHistoryFixture.create()
    payload = f.child.events[0].workflow_execution_started_event_attributes.input.payloads[0]
    if change == "encoding":
        payload.metadata["encoding"] = b"unknown"
    else:
        payload.data = b'{"round":1,"round":2}'
    with pytest.raises(EvaluationNativeUnavailable):
        await f.read()


def test_default_factory_installs_the_actual_readonly_native_approval_adapter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from typing import cast

    from gridcrew_temporal_workflows.evaluation_approvals import TemporalHistoricalApprovalReader
    from gridcrew_worker_agent import evaluation_sources
    from sqlalchemy.ext.asyncio import AsyncEngine
    from temporalio.client import Client

    from scripts.generate_openapi import generated_settings

    monkeypatch.setattr(evaluation_sources, "S3ObjectStore", lambda _: object())
    service = evaluation_sources.evaluation_content_sources(
        generated_settings(),
        cast(AsyncEngine, None),
        cast(Client, None),
    )
    assert isinstance(service._contents, SqlEvaluationContentSources)
    assert isinstance(service._contents._native_approvals, TemporalHistoricalApprovalReader)


@pytest.mark.parametrize(
    "resource",
    [
        "gridcrew_temporal_workflows/approval_escalation_history.py",
        "gridcrew_contracts/task_agent_approval_round.py",
    ],
)
def test_native_verifier_identity_changes_when_shared_approval_rules_change(
    monkeypatch: pytest.MonkeyPatch,
    resource: str,
) -> None:
    from typing import cast

    from gridcrew_temporal_workflows import evaluation_approvals as native
    from temporalio.client import Client

    before = native.TemporalHistoricalApprovalReader(cast(Client, None)).verifier_checksum

    class Changed:
        def __init__(self, value: Traversable, key: str) -> None:
            self.value, self.key = value, key

        def joinpath(self, name: str) -> "Changed":
            return Changed(self.value.joinpath(name), self.key + "/" + name)

        def read_bytes(self) -> bytes:
            value = self.value.read_bytes()
            return value + b"\n# synthetic changed rule\n" if self.key == resource else value

    monkeypatch.setattr(native, "files", lambda package: Changed(real_files(package), package))
    assert native.TemporalHistoricalApprovalReader(cast(Client, None)).verifier_checksum != before
