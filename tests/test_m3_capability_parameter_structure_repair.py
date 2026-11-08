"""Real repair/sender/checker code over explicit storage and HTTP doubles; no accounts."""

import json
from copy import deepcopy
from dataclasses import replace

import pytest

from tests.fixtures.m3_model_repairs import RepairFixture


def incomplete_candidate(fixture: RepairFixture, *, input_request: bool) -> str:
    if input_request:
        fixture.d.request_input("artifact", "expected_media_type", "expected_size_bytes")
    value = deepcopy(fixture.d.decision)
    if input_request:
        # The captured S01 shape: correct input request, but only artifact is
        # declared missing; the other required capability fields are uncovered.
        value["missing_inputs"] = value["missing_inputs"][:1]
    else:
        arguments = json.loads(value["plan"][0]["arguments_json"])
        arguments.pop("expected_size_bytes")
        value["plan"][0]["arguments_json"] = json.dumps(arguments)
    return json.dumps(value)


@pytest.mark.parametrize("input_request", [False, True])
async def test_required_parameter_omission_uses_one_original_budgeted_repair(
    monkeypatch: pytest.MonkeyPatch, input_request: bool
) -> None:
    fixture = RepairFixture(monkeypatch)
    fixture.initial_text = incomplete_candidate(fixture, input_request=input_request)
    policy = fixture.grant.model_policy_definition
    assert policy is not None
    fixture.grant = replace(
        fixture.grant, model_policy_definition=policy.model_copy(update={"max_model_calls": 2})
    )
    try:
        result = await fixture.runtime.run(fixture.prepared.request)
        assert result.decision is not None and result.decision.result == "checked_candidate"
        assert result.invocation.repair_source is not None
        assert result.invocation.repair_source.result == "invalid"
        assert result.invocation.repair_source.reason_code == "agent.structure.schema_validation"
        assert fixture.posts == 2 and fixture.call.attempt_count == 2
        assert fixture.call.budget_reservation_id == fixture.prepared.request.budget_reservation_id
        assert fixture.payloads[0]["messages"] == fixture.payloads[1]["messages"][:2]
        # Re-reading an already completed cognitive step does not send again.
        assert await fixture.runtime.run(fixture.prepared.request) == result
        assert fixture.posts == 2
    finally:
        await fixture.http.aclose()


async def test_uncovered_parameter_after_repair_stops_without_a_third_send(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = RepairFixture(monkeypatch)
    fixture.initial_text = incomplete_candidate(fixture, input_request=True)
    fixture.repaired_text = fixture.initial_text
    try:
        result = await fixture.runtime.run(fixture.prepared.request)
        assert result.decision is not None and result.decision.result == "invalid"
        assert result.decision.reason_code == "agent.structure.schema_validation"
        assert result.invocation.repair_source is not None and fixture.posts == 2
        assert await fixture.runtime.run(fixture.prepared.request) == result
        assert fixture.posts == 2
    finally:
        await fixture.http.aclose()


async def test_zero_repair_policy_keeps_the_original_parameter_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = RepairFixture(monkeypatch)
    fixture.initial_text = incomplete_candidate(fixture, input_request=True)
    policy = fixture.grant.model_policy_definition
    assert policy is not None
    fixture.grant = replace(
        fixture.grant, model_policy_definition=policy.model_copy(update={"max_repairs": 0})
    )
    try:
        result = await fixture.runtime.run(fixture.prepared.request)
        assert result.decision is not None and result.decision.result == "invalid"
        assert result.invocation.repair_source is None and fixture.posts == 1
    finally:
        await fixture.http.aclose()


async def test_unknown_capability_parameter_is_still_rejected_without_repair(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = RepairFixture(monkeypatch)
    value = deepcopy(fixture.d.decision)
    arguments = json.loads(value["plan"][0]["arguments_json"])
    arguments["unrecognized_parameter"] = "cannot gain capability by repair"
    value["plan"][0]["arguments_json"] = json.dumps(arguments)
    fixture.initial_text = json.dumps(value)
    try:
        result = await fixture.runtime.run(fixture.prepared.request)
        assert result.decision is not None and result.decision.result == "invalid"
        assert result.decision.reason_code == "agent.parameters_incomplete_or_extra"
        assert result.invocation.repair_source is None and fixture.posts == 1
    finally:
        await fixture.http.aclose()
