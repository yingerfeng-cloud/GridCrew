"""Human input wire limits, canonical values and preserved M2 request shape."""

import json
from typing import Any
from uuid import uuid4

import pytest
from gridcrew_contracts import SubmitInputRevisionRequest
from gridcrew_contracts.task_agent_input_values import TaskAgentInputValue, TaskAgentInputValues
from pydantic import ValidationError


def test_old_review_values_remain_byte_shape_compatible() -> None:
    original = {
        "command_id": str(uuid4()),
        "values": {"review_context": "Reviewed source"},
        "reason": "Supplement",
    }
    assert SubmitInputRevisionRequest.model_validate(original).model_dump(mode="json") == original


def test_new_values_are_canonical_bounded_and_do_not_expose_values_in_repr() -> None:
    first = TaskAgentInputValue(
        step_key="verify", parameter="artifact", value_json=' {"z":2,"a":1} '
    )
    second = TaskAgentInputValue(step_key="other", parameter="size", value_json="7")
    values = TaskAgentInputValues(fields=(first, second))
    assert values.fields[0] == second
    assert first.value_json == '{"a":1,"z":2}'
    assert first.value_json not in repr(values)
    request = SubmitInputRevisionRequest(command_id=uuid4(), values=values, reason="Supplement")
    assert isinstance(
        SubmitInputRevisionRequest.model_validate_json(request.model_dump_json()).values,
        TaskAgentInputValues,
    )


@pytest.mark.parametrize(
    "raw",
    [
        '{"a":1,"a":2}',
        "NaN",
        "Infinity",
        '"\\ud800"',
        "[" * 10 + "0" + "]" * 10,
        json.dumps("字" * 1400),
        json.dumps(list(range(300))),
    ],
)
def test_ambiguous_nonfinite_invalid_unicode_or_large_values_are_rejected(raw: str) -> None:
    with pytest.raises(ValidationError):
        TaskAgentInputValue(step_key="verify", parameter="size", value_json=raw)


@pytest.mark.parametrize(
    "change", ["duplicate", "empty", "nine", "extra", "approval", "wrong_version"]
)
def test_values_cannot_add_authority_or_escape_the_requested_field_envelope(change: str) -> None:
    item = {"step_key": "verify", "parameter": "size", "value_json": "7"}
    value: dict[str, Any] = {"fields": [item]}
    if change == "duplicate":
        value["fields"] *= 2
    elif change == "empty":
        value["fields"] = []
    elif change == "nine":
        value["fields"] = [{**item, "parameter": f"p{i}"} for i in range(9)]
    elif change == "extra":
        value["fields"][0]["capability"] = "model-controlled"
    elif change == "approval":
        value["approved"] = True
    else:
        value["schema_version"] = 1
    with pytest.raises(ValidationError):
        TaskAgentInputValues.model_validate(value)
