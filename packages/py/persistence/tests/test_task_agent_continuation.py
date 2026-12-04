"""Actual parent preparation/checkpoint/restore and lineage; database/native are doubles."""

from datetime import timedelta
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application import (
    AuthorizationDenied,
    IdempotencyConflict,
    InvalidMutation,
    OpenWorkflowExecution,
    ResourceConflict,
    WorkflowCloseReceipt,
    WorkflowStartReceipt,
)
from gridcrew_application.task_input_revisions import task_agent_revision_digest
from gridcrew_contracts import InputRevisionOutcome
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.task_agent_checkpoint import TaskAgentRestoreDocument
from gridcrew_contracts.task_agent_input_values import (
    TaskAgentInputRequestSchema,
    TaskAgentInputValues,
)
from gridcrew_contracts.task_agent_resume import TaskAgentResumeRequest
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.dispatch import SqlTemporalDispatchStore
from gridcrew_persistence.models import InputRequest, InputRevision
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_task_continuation import ContinuationPreparationFixture
from tests.fixtures.m3_task_preparation import TaskPreparationFixture
from tests.fixtures.m3_task_resume import ResumePreparationFixture


async def test_checkpoint_restore_retains_actual_preparation_deadline_and_funding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await ContinuationPreparationFixture.continued(monkeypatch)
    old = f.current_bootstrap
    funding = f.funding, f.round.held_amount, f.round.settled_amount
    reference = await f.checkpoints.read(f.checkpoint)
    assert len(f.operations) == 2 and f.native_calls == 2
    original = f.operations[reference.preparation_operation_id]
    assert reference.preparation_checksum == original.result_digest
    f.start_child(reference)
    result = await f.restore()
    new = result.agent
    assert new is not None and new.preparation_operation_id != old.preparation_operation_id
    assert new.inputs.context == old.inputs.context.model_copy(update={"run_generation": 2})
    assert (
        new.model_copy(
            update={"inputs": old.inputs, "preparation_operation_id": old.preparation_operation_id}
        )
        == old
    )
    assert new.inputs.deadline == old.inputs.deadline
    assert (f.funding, f.round.held_amount, f.round.settled_amount) == funding
    assert f.native_calls == 2 and len(f.operations) == 3
    assert new.preparation_operation_id is not None
    op = f.operations[new.preparation_operation_id]
    doc = TaskAgentRestoreDocument.model_validate(op.external_receipt)
    assert (op.first_run_id, op.completed_run_id) == ("child", "child")
    assert payload_checksum(doc.model_dump(mode="json")) == op.result_digest
    f.now += timedelta(seconds=8)
    assert await f.restore() == result and len(f.operations) == 3


@pytest.mark.parametrize(
    "change",
    [
        "digest",
        "time",
        "generation",
        "input",
        "reference",
        "receipt",
        "missing",
        "closed",
        "native",
        "late_native",
    ],
)
async def test_checkpoint_rejects_replaced_or_stale_source_without_any_write(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = await ContinuationPreparationFixture.continued(monkeypatch)
    assert f.revision is not None
    identity = f.current_bootstrap.preparation_operation_id
    assert identity is not None
    op = f.operations[identity]
    if change == "digest":
        op.result_digest = "a" * 64
    elif change == "time":
        f.checkpoint = f.checkpoint.model_copy(
            update={
                "bootstrap": f.current_bootstrap.model_copy(
                    update={
                        "inputs": f.current_bootstrap.inputs.model_copy(
                            update={
                                "deadline": f.current_bootstrap.inputs.deadline
                                + timedelta(seconds=1)
                            }
                        )
                    }
                )
            }
        )
    elif change == "generation":
        f.chain.current_generation = 2
    elif change == "input":
        f.revision.input_digest = "b" * 64
    elif change == "reference":
        f.checkpoint = f.checkpoint.model_copy(
            update={
                "bootstrap": f.current_bootstrap.model_copy(
                    update={"preparation_operation_id": uuid4()}
                )
            }
        )
    elif change == "receipt":
        op.external_receipt = {"profile": "unknown"}
    elif change == "missing":
        f.operations.pop(identity)
    elif change == "closed":
        f.run.close_status = "cancelled"
    else:
        f.deny_native_at = 1 if change == "native" else 2
    before = (
        {k: (v.result_digest, str(v.external_receipt)) for k, v in f.operations.items()},
        list(f.events),
    )
    with pytest.raises((IdempotencyConflict, InvalidMutation, ModelExecutionProofRejected)):
        await f.checkpoints.read(f.checkpoint)
    assert before == (
        {k: (v.result_digest, str(v.external_receipt)) for k, v in f.operations.items()},
        f.events,
    )


@pytest.mark.parametrize(
    "change",
    [
        "sha",
        "deadline",
        "generation",
        "parent",
        "parent_open",
        "source_run",
        "revision",
        "requester",
        "actor",
        "source",
        "funding",
        "release",
        "native",
        "late_native",
        "expired",
    ],
)
async def test_restore_revalidates_current_sources_and_never_grants_more_time_or_funding(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = await ContinuationPreparationFixture.continued(monkeypatch)
    reference = await f.checkpoints.read(f.checkpoint)
    f.start_child(reference)
    ref = reference
    if change == "sha":
        ref = ref.model_copy(update={"preparation_checksum": "f" * 64})
    elif change == "deadline":
        ref = ref.model_copy(update={"deadline": ref.deadline + timedelta(seconds=1)})
    elif change == "generation":
        ref = ref.model_copy(update={"run_generation": 3})
    elif change == "parent":
        ref = ref.model_copy(update={"parent_run_id": "other"})
    elif change == "parent_open":
        f.runs[1].close_status = None
    elif change == "source_run":
        f.operations[ref.preparation_operation_id].completed_run_id = "other"
    elif change == "revision":
        assert f.revision is not None
        f.revision.input_digest = "e" * 64
    elif change == "requester":
        f.requester.status = "disabled"
    elif change == "actor":
        f.actor.status = "disabled"
    elif change == "source":
        f.bad_source = True
    elif change == "funding":
        f.funding = None  # type: ignore[assignment]
    elif change == "release":
        f.employee.status = "disabled"
    elif change == "expired":
        f.now = ref.deadline
    else:
        f.deny_native_at = 1 if change == "native" else 2
    f.request = f.request.model_copy(update={"agent_continuation": ref})
    before = len(f.operations), len(f.events)
    with pytest.raises(
        (InvalidMutation, IdempotencyConflict, AuthorizationDenied, ModelExecutionProofRejected)
    ):
        await f.restore()
    assert before == (len(f.operations), len(f.events))
    assert f.round.held_amount == f.round.settled_amount == 0


@pytest.mark.parametrize("resuming", [False, True], ids=["initial", "resume"])
async def test_legacy_preparation_without_metadata_id_is_reused_without_rewriting_history(
    monkeypatch: pytest.MonkeyPatch, resuming: bool
) -> None:
    f = (
        await ResumePreparationFixture.create(monkeypatch)
        if resuming
        else TaskPreparationFixture(monkeypatch)
    )
    bootstrap = (
        await f.prepare_resume()
        if isinstance(f, ResumePreparationFixture)
        else (await f.prepare()).agent
    )
    assert bootstrap is not None and bootstrap.preparation_operation_id is not None
    op = f.operations[bootstrap.preparation_operation_id]
    assert op.external_receipt is not None
    legacy_bootstrap = op.external_receipt["bootstrap"]
    assert isinstance(legacy_bootstrap, dict)
    op.external_receipt = {
        **{k: v for k, v in op.external_receipt.items() if k != "native_snapshot"},
        "bootstrap": {k: v for k, v in legacy_bootstrap.items() if k != "preparation_operation_id"},
    }
    op.result_digest = payload_checksum(op.external_receipt)
    old_sha = op.result_digest
    reused = (
        await f.prepare_resume()
        if isinstance(f, ResumePreparationFixture)
        else (await f.prepare()).agent
    )
    assert reused == bootstrap.model_copy(update={"preparation_operation_id": None})
    assert op.result_digest == old_sha


async def test_retry_rejects_persisted_restore_tampering(monkeypatch: pytest.MonkeyPatch) -> None:
    f = await ContinuationPreparationFixture.continued(monkeypatch)
    f.start_child(await f.checkpoints.read(f.checkpoint))
    result = await f.restore()
    assert result.agent is not None
    assert result.agent.preparation_operation_id is not None
    op = f.operations[result.agent.preparation_operation_id]
    assert op.external_receipt is not None
    op.external_receipt = {
        **op.external_receipt,
        "restored_at": (f.now + timedelta(seconds=1)).isoformat(),
    }
    with pytest.raises(IdempotencyConflict):
        await f.restore()


async def test_native_chain_store_registers_actual_agent_preparation_without_fabricated_approval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await ContinuationPreparationFixture.continued(monkeypatch)
    reference = await f.checkpoints.read(f.checkpoint)
    request = f.request.model_copy(update={"agent_continuation": reference})
    parent = OpenWorkflowExecution(
        tenant_id=f.task.tenant_id,
        task_id=f.task.id,
        namespace=f.chain.namespace,
        workflow_id=f.chain.workflow_id,
        run_id=f.run.run_id,
    )
    successor = WorkflowStartReceipt(
        namespace=f.chain.namespace,
        workflow_id=f.chain.workflow_id,
        run_id="child",
        workflow_type=f.chain.workflow_type,
        task_queue=f.chain.task_queue,
        worker_build_id=f.chain.worker_build_id,
        started_at=f.now + timedelta(seconds=1),
    )
    receipt = WorkflowCloseReceipt(
        close_status="continued_as_new",
        closed_at=f.now,
        close_event_id=100,
        continued_run=successor,
        continued_generation=2,
        first_run_id=f.chain.first_run_id,
    )

    async def event(_: object, **kwargs: Any) -> None:
        f.events.append(kwargs)

    monkeypatch.setattr("gridcrew_persistence.dispatch._append_execution_event", event)
    store = SqlTemporalDispatchStore(cast(async_sessionmaker[AsyncSession], f))
    await store.record_continuation(parent, receipt, request=request)
    assert f.chain.current_generation == 2 and f.runs[2].parent_run_id == "run"
    assert f.runs[1].close_status == "continued_as_new"
    await store.record_continuation(parent, receipt, request=request)
    assert len(f.runs) == 2
    changed = request.model_copy(
        update={
            "agent_continuation": reference.model_copy(update={"preparation_checksum": "e" * 64})
        }
    )
    with pytest.raises(ResourceConflict):
        await store.record_continuation(parent, receipt, request=changed)
    f.run = f.runs[2]
    f.request = request.model_copy(update={"projection_sequence": 2})
    f.now += timedelta(seconds=8)
    restored = await f.restore()
    assert restored.agent.inputs.context.run_generation == 2


async def test_second_human_revision_uses_the_childs_real_restoration_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await ContinuationPreparationFixture.continued(monkeypatch)
    f.start_child(await f.checkpoints.read(f.checkpoint))
    old = (await f.restore()).agent
    assert old is not None and f.revision is not None
    paused = f.now + timedelta(seconds=5)
    resumed = paused + timedelta(hours=1)
    credit = (old.inputs.deadline - paused) // timedelta(microseconds=1)
    schema = TaskAgentInputRequestSchema.model_validate(
        {
            **f.opening.schema,
            "input_revision": 2,
            "baseline_input_digest": old.inputs.context.input_digest,
        }
    )
    values = TaskAgentInputValues.model_validate(f.revision.values)
    f.opening = InputRequest(
        id=uuid4(),
        tenant_id=f.task.tenant_id,
        task_id=f.task.id,
        round=2,
        schema=schema.model_dump(mode="json"),
        baseline_input_digest=schema.baseline_input_digest,
        assignee_principal_id=f.requester.id,
        deadline_at=paused + timedelta(days=1),
        close_reason="provided",
        closed_at=resumed,
    )
    f.revision = InputRevision(
        id=uuid4(),
        tenant_id=f.task.tenant_id,
        task_id=f.task.id,
        request_id=f.opening.id,
        round=2,
        revision=1,
        submitted_by=f.requester.id,
        values=values.model_dump(mode="json"),
        input_digest=task_agent_revision_digest(f.task.id, 2, schema, values),
    )
    f.openings.append(f.opening)
    f.accepted_revisions.append(f.revision)
    f.resume = TaskAgentResumeRequest(
        request=f.request,
        previous=old,
        revision=InputRevisionOutcome(
            request_id=f.opening.id,
            revision_id=f.revision.id,
            round=2,
            revision=1,
            input_digest=f.revision.input_digest,
            submitted_by=f.requester.id,
        ),
        paused_at=paused,
        resumed_at=resumed,
        remaining_microseconds=credit,
        deadline=resumed + timedelta(microseconds=credit),
    )
    f.now = resumed + timedelta(seconds=2)
    new = await f.prepare_resume()
    assert new.inputs.context.run_generation == 2 and new.inputs.context.input_revision == 3
    assert new.inputs.deadline == f.resume.deadline
    assert new.max_automatic_seconds < old.max_automatic_seconds and len(f.operations) == 4
    assert f.round.held_amount == f.round.settled_amount == 0
