"""Time credit and immutable resumption contracts; no native or execution grant."""

from datetime import timedelta

import pytest
from gridcrew_contracts.task_agent_resume import TaskAgentResumeRequest, task_agent_resume_checksum
from pydantic import ValidationError

from tests.fixtures.m3_task_resume import ResumePreparationFixture


@pytest.mark.parametrize(
    "change",
    [
        "Task",
        "round",
        "revision",
        "zero",
        "credit",
        "boolean",
        "deadline",
        "future_pause",
        "operation",
        "logical_step",
    ],
)
async def test_changed_checkpoint_or_time_credit_is_rejected(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = await ResumePreparationFixture.create(monkeypatch)
    request = f.resume.model_dump()
    if change == "Task":
        request["request"]["task_id"] = request["previous"]["inputs"]["context"]["release"][
            "object_id"
        ]
    elif change == "round":
        request["revision"]["round"] = 2
    elif change == "revision":
        request["revision"]["revision"] = 2
    elif change == "zero":
        request["remaining_microseconds"] = 0
    elif change == "credit":
        request["remaining_microseconds"] += 1
    elif change == "boolean":
        request["remaining_microseconds"] = True
    elif change == "deadline":
        request["deadline"] += timedelta(seconds=1)
    elif change == "future_pause":
        request["paused_at"] = request["resumed_at"] + timedelta(seconds=1)
    elif change == "operation":
        request["previous"]["inputs"]["operation"] = "understand"
    else:
        request["previous"]["inputs"]["context"]["logical_step"] = "unrelated"
    with pytest.raises(ValidationError):
        TaskAgentResumeRequest.model_validate(request)


@pytest.mark.parametrize(
    "field",
    [
        "max_steps",
        "max_tool_operations",
        "require_approval",
        "deadline",
        "input_digest",
        "references",
    ],
)
async def test_resumed_bootstrap_cannot_reset_governance(
    monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    f = await ResumePreparationFixture.create(monkeypatch)
    bootstrap = await f.prepare_resume()
    if field in {"max_steps", "max_tool_operations", "require_approval"}:
        bootstrap = bootstrap.model_copy(
            update={field: False if field == "require_approval" else 1}
        )
        if field == "require_approval":
            bootstrap = bootstrap.model_copy(update={field: True})
    else:
        inputs = bootstrap.inputs
        if field == "deadline":
            inputs = inputs.model_copy(update={"deadline": inputs.deadline + timedelta(seconds=1)})
        elif field == "input_digest":
            inputs = inputs.model_copy(
                update={"context": inputs.context.model_copy(update={"input_digest": "d" * 64})}
            )
        else:
            inputs = inputs.model_copy(update={"input_references": (inputs.input_references[0],)})
        bootstrap = bootstrap.model_copy(update={"inputs": inputs})
    with pytest.raises(ValueError):
        f.resume.validate_bootstrap(bootstrap)


async def test_resume_checksum_covers_trace_and_exact_time_frame(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await ResumePreparationFixture.create(monkeypatch)
    changed = f.resume.model_copy(
        update={"request": f.resume.request.model_copy(update={"trace_id": "b" * 32})}
    )
    assert task_agent_resume_checksum(changed) != task_agent_resume_checksum(f.resume)
