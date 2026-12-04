"""Real preparation code over explicit SQL/IAM/native/blob test ports; no runtime claim."""

from collections.abc import Awaitable, Callable
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Literal
from uuid import uuid4

import pytest
from gridcrew_application import IdempotencyConflict
from gridcrew_contracts import PrepareTaskActivityResult, TaskWorkflowInput
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.task_agent_checkpoint import TaskAgentRestoreDocument
from gridcrew_contracts.task_agent_inputs import TaskAgentPreparationDocument
from gridcrew_contracts.task_agent_preparation_snapshot import TaskAgentPreparationSnapshot
from gridcrew_contracts.task_agent_resume import TaskAgentResumeDocument
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.models import ActivityOperation
from pydantic import ValidationError

from tests.fixtures.m3_task_continuation import ContinuationPreparationFixture
from tests.fixtures.m3_task_preparation import TaskPreparationFixture
from tests.fixtures.m3_task_resume import ResumePreparationFixture

Kind = Literal["initial", "resume", "restore"]
Document = TaskAgentPreparationDocument | TaskAgentResumeDocument | TaskAgentRestoreDocument
DOCUMENTS: dict[Kind, type[Document]] = {
    "initial": TaskAgentPreparationDocument,
    "resume": TaskAgentResumeDocument,
    "restore": TaskAgentRestoreDocument,
}


@dataclass
class PreparationExercise:
    fixture: TaskPreparationFixture
    call: Callable[[], Awaitable[object]]
    request: TaskWorkflowInput
    captured: list[PrepareTaskActivityResult] = field(default_factory=list)

    def operation(self) -> ActivityOperation:
        bootstrap = self.captured[-1].agent
        assert bootstrap is not None and bootstrap.preparation_operation_id is not None
        return self.fixture.operations[bootstrap.preparation_operation_id]


async def exercise(monkeypatch: pytest.MonkeyPatch, kind: Kind) -> PreparationExercise:
    if kind == "initial":
        f: TaskPreparationFixture = TaskPreparationFixture(monkeypatch)
        item = PreparationExercise(f, f.prepare, f.request)
    elif kind == "resume":
        revised = await ResumePreparationFixture.create(monkeypatch)
        item = PreparationExercise(revised, revised.prepare_resume, revised.resume.request)
    else:
        continued = await ContinuationPreparationFixture.continued(monkeypatch)
        continued.start_child(await continued.checkpoints.read(continued.checkpoint))
        item = PreparationExercise(continued, continued.restore, continued.request)
    original = item.fixture.preparer._prepare

    async def capture(*args: Any, **kwargs: Any) -> PrepareTaskActivityResult:
        # Observe the real shared producer's returned DTO, not a reconstructed expectation.
        result = await original(*args, **kwargs)
        item.captured.append(result)
        return result

    monkeypatch.setattr(item.fixture.preparer, "_prepare", capture)
    return item


@pytest.mark.parametrize("kind", ["initial", "resume", "restore"])
async def test_new_receipt_contains_exact_complete_producer_request_and_result(
    monkeypatch: pytest.MonkeyPatch, kind: Kind
) -> None:
    item = await exercise(monkeypatch, kind)
    await item.call()
    f, op = item.fixture, item.operation()
    document = DOCUMENTS[kind].model_validate(op.external_receipt)
    snapshot = document.native_snapshot
    assert snapshot is not None
    assert snapshot.request == item.request
    assert snapshot.result == item.captured[0]
    assert snapshot.result.agent == document.bootstrap
    assert snapshot.result.model_dump(mode="json") == item.captured[0].model_dump(mode="json")
    assert snapshot.result.requester_principal_id == f.task.requester_principal_id
    assert snapshot.result.risk_level == f.task.risk_level
    assert snapshot.result.input_count == len(document.bootstrap.inputs.input_references)
    assert snapshot.result.approval_required == document.bootstrap.require_approval
    assert payload_checksum(document.model_dump(mode="json")) == op.result_digest
    assert op.external_receipt is not None
    assert snapshot.model_dump(mode="json") == op.external_receipt["native_snapshot"]
    assert set(snapshot.model_dump()) == {"profile", "request", "result"}
    assert "request=" not in repr(snapshot) and "result=" not in repr(snapshot)
    before = assembly_bytes(op.external_receipt), op.result_digest, op.attempt_count
    f.now += timedelta(seconds=3)
    await item.call()
    assert item.captured[1] == item.captured[0]
    assert before == (assembly_bytes(op.external_receipt), op.result_digest, op.attempt_count)
    assert f.round.held_amount == f.round.settled_amount == 0


@pytest.mark.parametrize("kind", ["initial", "resume", "restore"])
async def test_legacy_applied_receipt_is_reused_without_snapshot_or_rehash(
    monkeypatch: pytest.MonkeyPatch, kind: Kind
) -> None:
    item = await exercise(monkeypatch, kind)
    await item.call()
    op = item.operation()
    assert op.external_receipt is not None
    legacy = deepcopy(op.external_receipt)
    legacy.pop("native_snapshot")
    op.external_receipt, op.result_digest = legacy, payload_checksum(legacy)
    encoded, checksum = assembly_bytes(legacy), op.result_digest
    legacy_doc = DOCUMENTS[kind].model_validate(legacy)
    assert legacy_doc.native_snapshot is None
    assert legacy_doc.model_dump(mode="json") == legacy
    assert assembly_bytes(legacy_doc.model_dump(mode="json")) == encoded
    for _ in range(2):
        item.fixture.now += timedelta(seconds=3)
        await item.call()
        assert item.captured[-1] == item.captured[0]
        assert "native_snapshot" not in op.external_receipt
        assert assembly_bytes(op.external_receipt) == encoded
        assert op.result_digest == checksum
    assert payload_checksum(legacy_doc.model_dump(mode="json")) == checksum


@pytest.mark.parametrize("kind", ["initial", "resume", "restore"])
async def test_snapshot_creation_rolls_back_with_original_preparation_transaction(
    monkeypatch: pytest.MonkeyPatch, kind: Kind
) -> None:
    item = await exercise(monkeypatch, kind)
    f = item.fixture
    before = (
        {
            key: (deepcopy(op.external_receipt), op.result_digest)
            for key, op in f.operations.items()
        },
        list(f.events),
    )

    async def failed_event(*_: object, **__: object) -> None:
        # At this point the real producer already staged the new snapshot-bearing row.
        assert len(f.operations) == len(before[0]) + 1
        new = next(op for key, op in f.operations.items() if key not in before[0])
        assert new.external_receipt is not None and "native_snapshot" in new.external_receipt
        raise RuntimeError("synthetic event persistence failure")

    with monkeypatch.context() as fault:
        fault.setattr(
            "gridcrew_persistence.task_agent_preparation._append_execution_event", failed_event
        )
        with pytest.raises(RuntimeError, match="synthetic event persistence failure"):
            await item.call()
    assert before == (
        {key: (op.external_receipt, op.result_digest) for key, op in f.operations.items()},
        f.events,
    )
    assert item.captured == []
    assert f.round.held_amount == f.round.settled_amount == 0
    await item.call()
    assert item.operation().external_receipt is not None


@pytest.mark.parametrize("kind", ["initial", "resume", "restore"])
@pytest.mark.parametrize("change", ["request", "result", "bootstrap"])
async def test_document_rejects_inconsistent_snapshot_even_when_json_hash_is_recomputed(
    monkeypatch: pytest.MonkeyPatch, kind: Kind, change: str
) -> None:
    item = await exercise(monkeypatch, kind)
    await item.call()
    op = item.operation()
    assert op.external_receipt is not None
    changed = deepcopy(op.external_receipt)
    snapshot = changed["native_snapshot"]
    assert isinstance(snapshot, dict)
    if change == "request":
        snapshot["request"]["task_id"] = str(uuid4())
    elif change == "result":
        snapshot["result"]["input_digest"] = "e" * 64
    else:
        snapshot["result"]["agent"]["max_steps"] -= 1
    with pytest.raises(ValidationError):
        DOCUMENTS[kind].model_validate(changed)
    op.external_receipt, op.result_digest = changed, payload_checksum(changed)
    before = assembly_bytes(changed), op.result_digest
    with pytest.raises((ValidationError, IdempotencyConflict)):
        await item.call()
    assert (assembly_bytes(op.external_receipt), op.result_digest) == before


@pytest.mark.parametrize("kind", ["initial", "resume", "restore"])
async def test_new_receipt_rejects_changed_transport_request_without_replacement(
    monkeypatch: pytest.MonkeyPatch, kind: Kind
) -> None:
    item = await exercise(monkeypatch, kind)
    await item.call()
    op = item.operation()
    before = assembly_bytes(op.external_receipt), op.result_digest
    f = item.fixture
    if isinstance(f, ResumePreparationFixture) and kind == "resume":
        f.resume = f.resume.model_copy(
            update={
                "request": f.resume.request.model_copy(
                    update={"trace_id": "b" * 32, "projection_sequence": 3}
                )
            }
        )
    else:
        f.request = f.request.model_copy(update={"trace_id": "b" * 32, "projection_sequence": 3})
    with pytest.raises(IdempotencyConflict):
        await item.call()
    assert (assembly_bytes(op.external_receipt), op.result_digest) == before


@pytest.mark.parametrize("kind", ["initial", "resume", "restore"])
async def test_private_snapshot_rejects_foreign_or_unprepared_owner(
    monkeypatch: pytest.MonkeyPatch, kind: Kind
) -> None:
    item = await exercise(monkeypatch, kind)
    await item.call()
    result = item.captured[0]
    body = TaskAgentPreparationSnapshot(request=item.request, result=result).model_dump(mode="json")
    for key in ("tenant_id", "task_id"):
        changed = deepcopy(body)
        changed["request"][key] = str(uuid4())
        with pytest.raises(ValidationError):
            TaskAgentPreparationSnapshot.model_validate(changed)
    for key, value in (
        ("task_id", str(uuid4())),
        ("employee_release_checksum", "f" * 64),
        ("input_count", result.input_count + 1),
        ("approval_required", not result.approval_required),
        ("agent", None),
    ):
        changed = deepcopy(body)
        changed["result"][key] = value
        with pytest.raises(ValidationError):
            TaskAgentPreparationSnapshot.model_validate(changed)
