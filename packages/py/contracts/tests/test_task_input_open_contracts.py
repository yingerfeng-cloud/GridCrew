"""Reference-only opening frames; no caller schema, text or approval flags."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from gridcrew_contracts.task_agent_input_opening import (
    TaskAgentInputOpenRequest,
    task_agent_input_open_checksum,
)
from pydantic import ValidationError

from tests.fixtures.m3_model_call_inputs import inputs
from tests.fixtures.m3_task_plan import plan_request


def frame() -> TaskAgentInputOpenRequest:
    return TaskAgentInputOpenRequest(
        decision=plan_request(inputs()),
        plan_checksum="a" * 64,
        input_round=1,
        assignee_principal_id=uuid4(),
        deadline_at=datetime.now(UTC) + timedelta(hours=23),
        correlation_id="software",
        trace_id="software",
    )


def test_opening_frame_retains_only_exact_original_input_references() -> None:
    request = frame()
    opened = request.opened_input()
    assert (opened.tenant_id, opened.task_id, opened.round, opened.baseline_input_digest) == (
        request.decision.tenant_id,
        request.decision.task_id,
        1,
        request.decision.inputs.context.input_digest,
    )
    assert task_agent_input_open_checksum(
        TaskAgentInputOpenRequest.model_validate_json(request.model_dump_json())
    ) == task_agent_input_open_checksum(request)
    assert "arguments_json" not in request.model_dump_json()


@pytest.mark.parametrize("change", ["assignee", "plan", "deadline", "correlation", "trace"])
def test_native_opening_digest_binds_all_control_metadata(change: str) -> None:
    request = frame()
    field, value = {
        "assignee": ("assignee_principal_id", uuid4()),
        "plan": ("plan_checksum", "b" * 64),
        "deadline": ("deadline_at", request.deadline_at + timedelta(seconds=1)),
        "correlation": ("correlation_id", "changed"),
        "trace": ("trace_id", "changed"),
    }[change]
    assert task_agent_input_open_checksum(
        request.model_copy(update={field: value})
    ) != task_agent_input_open_checksum(request)


@pytest.mark.parametrize(
    "field,value",
    [
        ("input_round", 2),
        ("input_round", 0),
        ("input_round", 7),
        ("input_round", True),
        ("assignee_principal_id", "00000000-0000-0000-0000-000000000000"),
        ("approved", True),
        ("schema", {}),
    ],
)
def test_opening_cannot_target_another_revision_or_supply_its_own_authority(
    field: str, value: object
) -> None:
    with pytest.raises(ValidationError):
        TaskAgentInputOpenRequest.model_validate({**frame().model_dump(), field: value})
