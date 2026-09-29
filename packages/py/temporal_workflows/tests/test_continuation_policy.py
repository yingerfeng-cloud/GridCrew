"""Frozen threshold boundaries and reference-only continuation contracts."""

from __future__ import annotations

from uuid import uuid4

import pytest
from gridcrew_contracts import CreateTaskRequest, TaskRunContinuation, TaskWorkflowInput
from gridcrew_temporal_workflows.continuation import (
    MAX_CONTINUATION_BYTES,
    should_continue,
)
from pydantic import ValidationError


@pytest.mark.parametrize(
    "events,size,rounds,commands,suggested,expected",
    [
        (2047, 1048575, 7, 31, False, False),
        (2048, 0, 0, 0, False, True),
        (0, 1048576, 0, 0, False, True),
        (0, 0, 8, 0, False, True),
        (0, 0, 0, 32, False, True),
        (0, 0, 0, 0, True, True),
    ],
)
def test_frozen_continue_thresholds(
    events: int, size: int, rounds: int, commands: int, suggested: bool, expected: bool
) -> None:
    assert (
        should_continue(
            history_events=events,
            history_bytes=size,
            input_rounds=rounds,
            commands=commands,
            suggested=suggested,
        )
        is expected
    )


def test_carried_state_contains_no_input_text_result_body_or_command_set() -> None:
    continuation = TaskRunContinuation(
        run_generation=2,
        parent_run_id=str(uuid4()),
        approval_round=9,
        input_round=8,
        approver_principal_id=uuid4(),
        input_digest="a" * 64,
        input_revision_id=uuid4(),
        source_checksum="b" * 64,
        output_checksum="c" * 64,
        output_size_bytes=123,
    )
    request = TaskWorkflowInput(
        tenant_id=uuid4(),
        task_id=uuid4(),
        correlation_id="checkpoint",
        trace_id="d" * 32,
        continuation=continuation,
    )
    assert len(request.model_dump_json().encode()) < MAX_CONTINUATION_BYTES
    for forbidden in ("review_context", "content_summary", "commands", "next_step"):
        with pytest.raises(ValidationError):
            TaskRunContinuation.model_validate({**continuation.model_dump(), forbidden: "injected"})
    assert "continuation" not in CreateTaskRequest.model_fields
    initial = request.model_copy(update={"continuation": None})
    assert "continuation" not in initial.model_dump()
