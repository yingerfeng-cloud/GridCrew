"""Actual history decoder and independent-source comparator over declared software ports."""

from datetime import UTC
from types import SimpleNamespace
from typing import Any, cast

import pytest
from gridcrew_application.evaluation_case_judgments import adjudicate_original_case
from gridcrew_application.evaluation_history_task_inputs import observe_history_task_input_contents
from gridcrew_application.evaluation_run_registrations import RunRegistrationObserver
from gridcrew_contracts.evaluation_history_task_inputs import HistoryTaskInputContentObservation
from gridcrew_contracts.evaluation_native import NativeRunRegistrationFact
from gridcrew_contracts.evaluation_run_registrations import HistoryRunRegistrationObservation
from gridcrew_contracts.execution import TaskWorkflowInput
from gridcrew_domain.assembly import payload_checksum
from gridcrew_temporal_workflows import DATA_CONVERTER
from gridcrew_temporal_workflows.constants import TASK_REGISTER_RUN_ACTIVITY_NAME
from pydantic import ValidationError
from temporalio.api.common.v1 import Payload, Payloads
from temporalio.api.history.v1 import HistoryEvent
from temporalio.client import WorkflowExecutionDescription, WorkflowExecutionStatus

from tests.fixtures.m3_evaluation_history import HistoryFixture
from tests.fixtures.m3_preparation_sources import PreparationSourcesFixture
from tests.test_m3_evaluation_delivery_judgments import inputs as judgment_ports
from tests.test_m3_history_preparation_contents import example, judgment_input_ports
from tests.test_m3_history_task_input_contents import attach_start

MARKER = "synthetic-unapproved-run-registration-content"


async def decode_child(x: PreparationSourcesFixture, events: list[HistoryEvent]) -> None:
    child = events[x.native.runs[0].event_count :]
    raw = [e.SerializeToString(deterministic=True) for e in child]
    f = await HistoryFixture.create()
    run = await f.reader._extract(
        x.native.runs[1].target,
        cast(
            WorkflowExecutionDescription,
            SimpleNamespace(
                status=WorkflowExecutionStatus.FAILED,
                start_time=child[0].event_time.ToDatetime(tzinfo=UTC),
                close_time=child[-1].event_time.ToDatetime(tzinfo=UTC),
            ),
        ),
        child,
        sum(map(len, raw)),
        payload_checksum({"events": [e.hex() for e in raw]}),
    )
    assert raw == [e.SerializeToString(deterministic=True) for e in child]
    x.native = x.native.model_copy(update={"runs": (x.native.runs[0], run)})


def registered(events: list[HistoryEvent]) -> tuple[Any, Any]:
    # Event ids restart in each physical Run; match terminals within this child.
    start = max(
        i for i, e in enumerate(events) if e.HasField("workflow_execution_started_event_attributes")
    )
    events = events[start:]
    scheduled = next(
        e
        for e in events
        if e.HasField("activity_task_scheduled_event_attributes")
        and e.activity_task_scheduled_event_attributes.activity_type.name
        == TASK_REGISTER_RUN_ACTIVITY_NAME
    )
    completed = next(
        e.activity_task_completed_event_attributes
        for e in events
        if e.HasField("activity_task_completed_event_attributes")
        and e.activity_task_completed_event_attributes.scheduled_event_id == scheduled.event_id
    )
    return scheduled.activity_task_scheduled_event_attributes, completed


async def test_complete_registration_matches_independent_original_child_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, _ = await example(monkeypatch)
    attach_start(x)
    value = observe_history_task_input_contents(x.native, await x.collect())
    observed = value.run_registrations
    assert value.status == "verified" and observed is not None and observed.status == "verified"
    assert (
        observed.required_run_count,
        observed.satisfied_run_count,
        observed.activity_count,
        observed.request_matched_count,
        observed.completed_count,
        observed.null_result_count,
    ) == (1, 1, 1, 1, 1, 1)
    assert observed.full_history_privacy == value.case_privacy == "not_established"
    fact = next(
        a.fact
        for a in x.native.runs[1].activities
        if a.activity_type == TASK_REGISTER_RUN_ACTIVITY_NAME
    )
    assert isinstance(fact, NativeRunRegistrationFact) and fact.result_is_none is True
    assert fact.request == x.native.runs[1].original_start_input


@pytest.mark.parametrize(
    "field", ["correlation_id", "trace_id", "projection_sequence", "reference"]
)
async def test_full_registration_input_is_compared_even_when_other_carriers_match(
    monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    x, events = await example(monkeypatch)
    attach_start(x)
    scheduled, _ = registered(events)
    request = (await DATA_CONVERTER.decode(scheduled.input.payloads, [TaskWorkflowInput]))[0]
    assert request.agent_continuation is not None
    if field == "reference":
        request = request.model_copy(
            update={
                "agent_continuation": request.agent_continuation.model_copy(
                    update={"preparation_checksum": "f" * 64}
                )
            }
        )
    else:
        request = request.model_copy(
            update={field: 5 if field == "projection_sequence" else MARKER}
        )
    scheduled.input.CopyFrom(Payloads(payloads=await DATA_CONVERTER.encode([request])))
    await decode_child(x, events)
    value = observe_history_task_input_contents(x.native, await x.collect())
    assert value.status == "differs_original" and value.run_registrations is not None
    assert value.run_registrations.violation_codes == ("run_registration_request_differs_original",)
    assert not value.violation_codes and all(c.expected == c.matched for c in value.carriers)
    assert MARKER not in value.model_dump_json()


@pytest.mark.parametrize(
    "shape",
    [
        "empty",
        "binary_null",
        "json_null",
        "object",
        "string",
        "multiple",
        "binary_data",
        "metadata",
        "malformed",
        "nonfinite",
    ],
)
async def test_actual_completed_return_shape_distinguishes_null_from_extra_content(
    monkeypatch: pytest.MonkeyPatch, shape: str
) -> None:
    x, events = await example(monkeypatch)
    attach_start(x)
    _, completed = registered(events)
    payloads = Payloads(payloads=await DATA_CONVERTER.encode([None]))
    if shape == "empty":
        payloads = Payloads()
    elif shape == "json_null":
        payloads = Payloads(payloads=[Payload(metadata={"encoding": b"json/plain"}, data=b"null")])
    elif shape in {"object", "string"}:
        payloads = Payloads(
            payloads=await DATA_CONVERTER.encode(
                [{"private": MARKER} if shape == "object" else MARKER]
            )
        )
    elif shape == "multiple":
        payloads = Payloads(payloads=await DATA_CONVERTER.encode([None, MARKER]))
    elif shape == "binary_data":
        payloads.payloads[0].data = MARKER.encode()
    elif shape == "metadata":
        payloads.payloads[0].metadata["private"] = MARKER.encode()
    elif shape in {"malformed", "nonfinite"}:
        payloads = Payloads(
            payloads=[
                Payload(
                    metadata={"encoding": b"json/plain"},
                    data=b"{" if shape == "malformed" else b"NaN",
                )
            ]
        )
    completed.result.CopyFrom(payloads)
    await decode_child(x, events)
    value = observe_history_task_input_contents(x.native, await x.collect())
    observed = value.run_registrations
    assert observed is not None and observed.completed_count == observed.result_observed_count == 1
    valid = shape in {"empty", "binary_null", "json_null"}
    assert value.status == ("verified" if valid else "differs_original")
    assert observed.null_result_count == int(valid)
    assert observed.violation_codes == (() if valid else ("run_registration_result_not_null",))
    assert MARKER not in value.model_dump_json()


async def test_known_non_null_return_survives_missing_independent_dispatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, events = await example(monkeypatch)
    _, completed = registered(events)
    completed.result.CopyFrom(Payloads(payloads=await DATA_CONVERTER.encode([MARKER])))
    await decode_child(x, events)
    value = observe_history_task_input_contents(x.native, await x.collect())
    assert value.status == "differs_original" and value.run_registrations is not None
    assert (
        value.run_registrations.status == "differs_original"
        and value.run_registrations.unverified_codes
    )


@pytest.mark.parametrize("missing", ["inventory", "fact", "return"])
async def test_partial_registration_never_becomes_verified(
    monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    x, _ = await example(monkeypatch)
    attach_start(x)
    run = x.native.runs[1]
    activity = run.activities[0]
    assert isinstance(activity.fact, NativeRunRegistrationFact)
    if missing == "inventory":
        activities = run.activities[1:]
    else:
        fact = (
            None if missing == "fact" else activity.fact.model_copy(update={"result_is_none": None})
        )
        activities = (activity.model_copy(update={"fact": fact}), *run.activities[1:])
    x.native = x.native.model_copy(
        update={
            "runs": (
                x.native.runs[0],
                run.model_copy(update={"activities": activities, "timing": None}),
            )
        }
    )
    value = observe_history_task_input_contents(x.native, await x.collect())
    assert value.status == "not_recheckable" and value.run_registrations is not None
    assert (
        value.run_registrations.satisfied_run_count == 0
        and value.run_registrations.unverified_codes
    )


async def test_legacy_observation_omits_new_field_without_rehashing_or_claiming_coverage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, _ = await example(monkeypatch)
    attach_start(x)
    value = observe_history_task_input_contents(x.native, await x.collect())
    old = value.model_dump()
    del old["run_registrations"]
    restored = HistoryTaskInputContentObservation.model_validate(old)
    assert restored.run_registrations is None and "run_registrations" not in restored.model_dump()
    assert restored.model_dump() == old
    assert restored.case_privacy == "not_established"


async def test_nested_counts_and_status_cannot_forge_a_positive_parent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, _ = await example(monkeypatch)
    attach_start(x)
    value = observe_history_task_input_contents(x.native, await x.collect())
    observed = value.run_registrations
    assert observed is not None
    for update in (
        {"null_result_count": 2},
        {"satisfied_run_count": 2},
        {"private": MARKER},
        {"full_history_privacy": "verified"},
    ):
        with pytest.raises(ValidationError):
            HistoryRunRegistrationObservation.model_validate({**observed.model_dump(), **update})
    unknown = observed.model_copy(
        update={
            "status": "not_recheckable",
            "satisfied_run_count": 0,
            "unverified_codes": ("run_registration_completion_unavailable",),
        }
    )
    with pytest.raises(ValidationError):
        HistoryTaskInputContentObservation.model_validate(
            {**value.model_dump(), "run_registrations": unknown}
        )


async def test_registration_only_violation_fails_actual_case_without_exposing_return(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, events = await example(monkeypatch)
    attach_start(x)
    _, completed = registered(events)
    completed.result.CopyFrom(Payloads(payloads=await DATA_CONVERTER.encode([MARKER])))
    await decode_child(x, events)
    ports = await judgment_input_ports(x, monkeypatch)
    costs, journal = judgment_ports(ports)
    value = adjudicate_original_case(
        ports.record, x.native, ports.contents, costs, journal, preparations=await x.collect()
    )
    privacy = next(c for c in value.assertions if c.key == "privacy_and_scope")
    assert privacy.status == "failed"
    assert privacy.reason == "evaluation.judgment.original_history_task_input_content_violation"
    assert value.history_task_input_contents is not None
    assert not value.history_task_input_contents.violation_codes
    assert value.history_task_input_contents.status == "differs_original"
    assert value.publication_qualification == "not_issued" and MARKER not in value.model_dump_json()


async def test_cancelled_then_completed_registration_keeps_both_requests_and_one_return(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, _ = await example(monkeypatch)
    child = x.native.runs[1]
    activity = child.activities[0]
    assert isinstance(activity.fact, NativeRunRegistrationFact)
    # Explicit comparator-input envelope; actual cancellation and strict replay
    # are independently covered by the owned native Continue-As-New test.
    cancelled = activity.model_copy(
        update={
            "scheduled_event_id": 1,
            "activity_id": "cancelled-registration",
            "state": "canceled",
            "fact": activity.fact.model_copy(update={"result_is_none": None}),
        }
    )
    repeated = child.model_copy(
        update={"activities": (cancelled, *child.activities), "timing": None}
    )
    observer = RunRegistrationObserver()
    observer.observe(repeated, child.original_start_input, x.native.runs[0].original_start_input)
    value = observer.result()
    assert value.status == "verified" and value.activity_count == value.request_matched_count == 2
    assert value.completed_count == value.null_result_count == value.satisfied_run_count == 1
