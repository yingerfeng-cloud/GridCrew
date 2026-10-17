"""Continuation references carry no values, lifecycle decision or fresh time credit."""

from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from gridcrew_contracts import TaskRunContinuation, TaskWorkflowInput
from gridcrew_contracts.task_agent_checkpoint import (
    TaskAgentCheckpointRequest,
    task_agent_checkpoint_checksum,
    task_agent_restore_checksum,
)
from gridcrew_contracts.task_agent_continuation import TaskAgentContinuation
from pydantic import ValidationError

from tests.fixtures.m3_task_continuation import ContinuationPreparationFixture


@pytest.mark.parametrize(
    "change",
    [
        "nil",
        "bool_generation",
        "initial_generation",
        "initial_input",
        "too_many_inputs",
        "sha",
        "naive",
    ],
)
async def test_invalid_native_preparation_reference_is_rejected(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = await ContinuationPreparationFixture.continued(monkeypatch)
    ref = (await f.checkpoints.read(f.checkpoint)).model_dump()
    if change == "nil":
        ref["preparation_operation_id"] = UUID(int=0)
    elif change == "bool_generation":
        ref["run_generation"] = True
    elif change == "initial_generation":
        ref["run_generation"] = 1
    elif change == "initial_input":
        ref["input_revision"] = 1
    elif change == "too_many_inputs":
        ref["input_revision"] = 8
    elif change == "sha":
        ref["preparation_checksum"] = "placeholder"
    else:
        ref["deadline"] = ref["deadline"].replace(tzinfo=None)
    with pytest.raises(ValidationError):
        TaskAgentContinuation.model_validate(ref)


async def test_initial_wire_is_unchanged_and_two_continuations_cannot_be_combined(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await ContinuationPreparationFixture.continued(monkeypatch)
    assert set(f.request.model_dump(mode="json")) == {
        "schema_version",
        "tenant_id",
        "task_id",
        "correlation_id",
        "trace_id",
    }
    ref = await f.checkpoints.read(f.checkpoint)
    old = TaskRunContinuation(
        run_generation=2,
        parent_run_id="run",
        approval_round=2,
        input_round=1,
        approver_principal_id=uuid4(),
        input_digest=ref.input_digest,
        input_revision_id=uuid4(),
        source_checksum="b" * 64,
        output_checksum="c" * 64,
        output_size_bytes=1,
    )
    with pytest.raises(ValidationError):
        TaskWorkflowInput.model_validate(
            {**f.request.model_dump(), "continuation": old, "agent_continuation": ref}
        )


async def test_native_request_hashes_cover_original_task_trace_and_exact_time_credit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await ContinuationPreparationFixture.continued(monkeypatch)
    frame = f.checkpoint
    changed = TaskAgentCheckpointRequest(
        request=f.request.model_copy(update={"trace_id": "changed"}), bootstrap=frame.bootstrap
    )
    assert task_agent_checkpoint_checksum(changed) != task_agent_checkpoint_checksum(frame)
    ref = await f.checkpoints.read(frame)
    request = f.request.model_copy(update={"agent_continuation": ref})
    changed_request = request.model_copy(
        update={
            "agent_continuation": ref.model_copy(
                update={"deadline": ref.deadline + timedelta(microseconds=1)}
            )
        }
    )
    assert task_agent_restore_checksum(changed_request) != task_agent_restore_checksum(request)
