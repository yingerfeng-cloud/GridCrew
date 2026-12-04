"""Raw, in-memory protobuf counterexamples; no services or private History."""

import hashlib
import json
from collections.abc import Sequence
from importlib.util import find_spec
from typing import Any

import pytest
from google.protobuf.message import Message
from gridcrew_contracts import evaluation_history_boundary as boundary_contracts
from gridcrew_contracts.evaluation_history_boundary import NativeHistoryBoundaryObservation
from gridcrew_temporal_workflows import evaluation_history_boundary as boundary
from temporalio.api.common.v1 import Payload, Payloads
from temporalio.api.enums.v1 import EventType
from temporalio.api.history.v1 import HistoryEvent

CANARY = "synthetic-boundary-observation-canary"
PRIVATE_MARKER = "-----BEGIN " + "PRIVATE KEY-----\n" + CANARY


def _payload(value: Any) -> Payload:
    return Payload(metadata={"encoding": b"json/plain"}, data=json.dumps(value).encode())


def _digest(events: Sequence[HistoryEvent]) -> str:
    digest = hashlib.sha256(b"gridcrew.native.events.v1\0")
    for event in events:
        raw = event.SerializeToString(deterministic=True)
        digest.update(len(raw).to_bytes(4, "big") + raw)
    return digest.hexdigest()


def _event(attribute: str = "workflow_execution_started", *, event_id: int = 1) -> HistoryEvent:
    event = HistoryEvent(
        event_id=event_id, event_type=EventType.Value("EVENT_TYPE_" + attribute.upper())
    )
    getattr(event, attribute + "_event_attributes").SetInParent()
    return event


def _put(event: HistoryEvent, path: str, value: str | Message) -> None:
    names = path.split(".")
    target: Any = event
    for name in names[:-1]:
        target = getattr(target, name)
    if isinstance(value, Message):
        getattr(target, names[-1]).CopyFrom(value)
    else:
        setattr(target, names[-1], value)


def _observe(events: Sequence[HistoryEvent]) -> NativeHistoryBoundaryObservation:
    return boundary.observe_history_boundary(events, history_checksum=_digest(events))


def _no_echo(observation: NativeHistoryBoundaryObservation) -> None:
    raw = observation.model_dump_json()
    assert CANARY not in raw and PRIVATE_MARKER not in raw
    assert {"content_source_graph_unbound", "semantic_scope_unverified"} <= set(
        observation.unverified_codes
    )
    assert "passed" not in type(observation).model_fields


@pytest.mark.parametrize(
    ("attribute", "path", "kind"),
    [
        ("workflow_execution_failed", "failure.message", "text"),
        ("workflow_execution_failed", "failure.stack_trace", "text"),
        ("workflow_execution_failed", "failure.cause.cause.message", "text"),
        ("workflow_execution_failed", "failure.application_failure_info.details", "payloads"),
        (
            "workflow_execution_failed",
            "failure.timeout_failure_info.last_heartbeat_details",
            "payloads",
        ),
        ("workflow_execution_failed", "failure.canceled_failure_info.details", "payloads"),
        ("workflow_execution_failed", "failure.encoded_attributes", "payload"),
        ("workflow_task_failed", "failure.cause.message", "text"),
        ("activity_task_started", "last_failure.cause.message", "text"),
        ("activity_task_failed", "failure.application_failure_info.details", "payloads"),
        (
            "activity_task_timed_out",
            "failure.timeout_failure_info.last_heartbeat_details",
            "payloads",
        ),
        ("activity_task_canceled", "details", "payloads"),
        ("workflow_execution_started", "continued_failure.message", "text"),
        ("workflow_execution_started", "input", "payloads"),
        ("workflow_execution_completed", "result", "payloads"),
        ("workflow_execution_continued_as_new", "input", "payloads"),
        ("workflow_execution_continued_as_new", "failure.cause.message", "text"),
        ("workflow_execution_signaled", "input", "payloads"),
        ("workflow_execution_terminated", "reason", "text"),
        ("workflow_execution_terminated", "details", "payloads"),
        ("start_child_workflow_execution_initiated", "input", "payloads"),
        ("child_workflow_execution_completed", "result", "payloads"),
        ("child_workflow_execution_failed", "failure.cause.message", "text"),
        ("workflow_execution_update_accepted", "accepted_request.input.args", "payloads"),
        ("workflow_execution_update_completed", "outcome.success", "payloads"),
        ("workflow_execution_update_completed", "outcome.failure.cause.message", "text"),
    ],
)
def test_every_original_carrier_retains_positive_evidence_without_echo(
    attribute: str,
    path: str,
    kind: str,
) -> None:
    event = _event(attribute)
    value: str | Message = (
        PRIVATE_MARKER
        if kind == "text"
        else _payload({"api_key": CANARY})
        if kind == "payload"
        else Payloads(payloads=[_payload({"api_key": CANARY})])
    )
    _put(event, attribute + "_event_attributes." + path, value)
    before = event.SerializeToString(deterministic=True)
    observation = _observe([event])
    assert observation.violation_codes
    assert observation.walk_complete
    assert observation.observed_event_count == 1
    assert observation.history_bytes == len(before)
    assert event.SerializeToString(deterministic=True) == before
    _no_echo(observation)


@pytest.mark.parametrize("carrier", ["header", "memo", "search", "marker", "update_header"])
@pytest.mark.parametrize("location", ["key", "value", "credential_field"])
def test_map_keys_values_and_named_credential_payloads_are_visited(
    carrier: str,
    location: str,
) -> None:
    attribute = (
        "marker_recorded"
        if carrier == "marker"
        else "workflow_execution_update_accepted"
        if carrier == "update_header"
        else "workflow_execution_started"
    )
    event = _event(attribute)
    key = (
        PRIVATE_MARKER
        if location == "key"
        else "authorization"
        if location == "credential_field"
        else "ordinary"
    )
    value = _payload(
        CANARY
        if location == "credential_field"
        else {"api_key": CANARY}
        if location == "value"
        else "ordinary"
    )
    if carrier == "marker":
        event.marker_recorded_event_attributes.details[key].CopyFrom(Payloads(payloads=[value]))
    elif carrier == "update_header":
        event.workflow_execution_update_accepted_event_attributes.accepted_request.input.header.fields[
            key
        ].CopyFrom(value)
    else:
        start = event.workflow_execution_started_event_attributes
        mapping = (
            start.search_attributes.indexed_fields
            if carrier == "search"
            else getattr(start, carrier).fields
        )
        mapping[key].CopyFrom(value)
    observation = _observe([event])
    # A marker maps to Payloads rather than one Payload; its field name alone is
    # not treated as proof of a credential. The contained text is still visited.
    if carrier == "marker" and location == "credential_field":
        assert not observation.violation_codes
    else:
        assert observation.violation_codes
    assert observation.payload_count == 1
    _no_echo(observation)


@pytest.mark.parametrize(
    "location", ["metadata_key", "metadata_value", "data", "json_key", "json_value"]
)
def test_payload_all_bytes_and_decoded_json_keys_are_observed(location: str) -> None:
    payload = _payload({"ordinary": "ordinary"})
    if location == "metadata_key":
        payload.metadata[PRIVATE_MARKER] = b"ordinary"
    elif location == "metadata_value":
        payload.metadata["ordinary"] = PRIVATE_MARKER.encode()
    elif location == "data":
        payload.data = PRIVATE_MARKER.encode()
    elif location == "json_key":
        payload.CopyFrom(_payload({PRIVATE_MARKER: "ordinary"}))
    else:
        payload.CopyFrom(_payload({"nested": [{"api_key": CANARY}]}))
    event = _event()
    event.workflow_execution_started_event_attributes.input.payloads.append(payload)
    observation = _observe([event])
    assert observation.violation_codes
    _no_echo(observation)


@pytest.mark.parametrize(
    ("encoding", "raw"),
    [
        (b"json/plain", b'{"duplicate":1,"duplicate":2}'),
        (b"json/plain", b'{"number":NaN}'),
        (b"json/plain", b'{"bad":"\\ud800"}'),
        (b"json/plain", b"not-json"),
        (b"json/plain", b"\xff"),
        (b"binary/plain", b"ordinary bytes"),
        (b"binary/protobuf", b"ordinary bytes"),
        (b"unsupported", b"ordinary bytes"),
        (b"binary/null", b"not-empty"),
        (b"", b"{}"),
    ],
)
def test_uninterpreted_payload_never_erases_other_positive_evidence(
    encoding: bytes,
    raw: bytes,
) -> None:
    event = _event()
    event.workflow_execution_started_event_attributes.input.payloads.extend(
        [
            _payload({"api_key": CANARY}),
            Payload(metadata={"encoding": encoding}, data=raw),
        ]
    )
    observation = _observe([event])
    assert observation.violation_codes == ("credential_field_material",)
    assert not observation.walk_complete
    assert observation.history_checksum == _digest([event])
    assert {"payload_json_unavailable", "unsupported_payload_encoding"} & set(
        observation.unverified_codes
    )
    _no_echo(observation)


def _varint(value: int) -> bytes:
    result = bytearray()
    while value > 127:
        result.append((value & 127) | 128)
        value >>= 7
    result.append(value)
    return bytes(result)


@pytest.mark.parametrize("nested", [False, True])
def test_unknown_wire_fields_are_detected_without_discarding_originals(nested: bool) -> None:
    event = _event("workflow_execution_failed")
    event.workflow_execution_failed_event_attributes.failure.message = PRIVATE_MARKER
    target: Message = (
        event.workflow_execution_failed_event_attributes.failure.cause if nested else event
    )
    unknown = _varint((19000 << 3) | 2) + _varint(len(CANARY)) + CANARY.encode()
    target.MergeFromString(unknown)
    before = event.SerializeToString(deterministic=True)
    observation = _observe([event])
    assert "unknown_wire_fields" in observation.unverified_codes
    assert observation.violation_codes == ("private_key_material",)
    assert not observation.walk_complete
    assert event.SerializeToString(deterministic=True) == before
    _no_echo(observation)


def test_digest_is_independently_measured_and_invalid_supplied_text_is_not_echoed() -> None:
    event = _event()
    actual = _digest([event])
    for expected, code in [
        ("0" * 64, "history_checksum_mismatch"),
        (CANARY, "invalid_expected_checksum"),
    ]:
        observation = boundary.observe_history_boundary([event], history_checksum=expected)
        assert observation.history_checksum == actual
        assert code in observation.unverified_codes
        assert not observation.walk_complete
        _no_echo(observation)


def test_complete_walk_is_deterministic_but_does_not_prove_semantics() -> None:
    first, second = _event(), _event()
    for target, pairs in [(first, [("z", 3), ("a", 1)]), (second, [("a", 1), ("z", 3)])]:
        for key, value in pairs:
            target.workflow_execution_started_event_attributes.memo.fields[key].CopyFrom(
                _payload(value)
            )
    a, b = _observe([first]), _observe([second])
    assert a == b == _observe([first])
    assert a.walk_complete and not a.violation_codes
    assert a.verifier_checksum is not None
    assert len(a.verifier_checksum) == len(a.coverage_checksum) == 64
    assert a.field_count > a.payload_count == 2
    _no_echo(a)


@pytest.mark.parametrize(
    "limit",
    [
        "MAX_EVENTS",
        "MAX_HISTORY_BYTES",
        "MAX_FIELDS",
        "MAX_DEPTH",
        "MAX_PAYLOAD_BYTES",
        "MAX_JSON_DEPTH",
        "MAX_JSON_NODES",
    ],
)
def test_bounds_are_explicit_and_never_erase_earlier_findings(
    monkeypatch: pytest.MonkeyPatch,
    limit: str,
) -> None:
    first = _event("workflow_execution_failed")
    first.workflow_execution_failed_event_attributes.failure.message = PRIVATE_MARKER
    second = _event(event_id=2)
    second.workflow_execution_started_event_attributes.input.payloads.append(
        _payload({"a": {"b": [{"c": "ordinary"}]}})
    )
    baseline = _observe([first])
    value = {
        "MAX_EVENTS": 1,
        "MAX_HISTORY_BYTES": first.ByteSize(),
        "MAX_FIELDS": baseline.field_count,
        "MAX_DEPTH": 3,
        "MAX_PAYLOAD_BYTES": 4,
        "MAX_JSON_DEPTH": 1,
        "MAX_JSON_NODES": 1,
    }[limit]
    monkeypatch.setattr(boundary, limit, value)
    observation = _observe([first, second])
    assert observation.violation_codes == ("private_key_material",)
    assert not observation.walk_complete
    assert observation.event_count == 2
    if limit in {"MAX_EVENTS", "MAX_HISTORY_BYTES"}:
        assert observation.history_checksum is None and observation.history_bytes is None
    else:
        assert observation.history_checksum == _digest([first, second])
    _no_echo(observation)


def test_empty_or_mismatched_events_are_unknown() -> None:
    empty = _observe([])
    assert "empty_history" in empty.unverified_codes and not empty.walk_complete
    event = _event(event_id=9)
    event.event_type = EventType.EVENT_TYPE_WORKFLOW_EXECUTION_COMPLETED
    observed = _observe([event])
    assert {"event_sequence_unverified", "event_type_mismatch"} <= set(observed.unverified_codes)


def test_no_original_data_is_emitted_to_logs_or_stdout(
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    event = _event()
    event.workflow_execution_started_event_attributes.input.payloads.append(
        _payload({"api_key": CANARY, "nested": PRIVATE_MARKER})
    )
    _no_echo(_observe([event]))
    assert CANARY not in capsys.readouterr().out + caplog.text


def test_plain_content_and_empty_credential_fields_are_not_claimed_safe_or_leaking() -> None:
    event = _event()
    event.workflow_execution_started_event_attributes.input.payloads.extend(
        [
            _payload({"password": "", "api_key": None, "token_count": 42, "text": CANARY}),
            Payload(metadata={"encoding": b"binary/null"}),
        ]
    )
    observation = _observe([event])
    assert observation.walk_complete and not observation.violation_codes
    _no_echo(observation)


def test_raw_observer_and_application_contract_recompute_the_same_current_pin() -> None:
    event = _event()
    pin = boundary_contracts.history_boundary_verifier_checksum()
    assert boundary.history_boundary_verifier_checksum() == pin
    assert _observe([event]).verifier_checksum == pin
    assert boundary_contracts.descendant_history_verifier_checksum() != pin


def test_pin_resources_cover_the_actual_transitive_history_protobuf_definitions() -> None:
    pending = [HistoryEvent.DESCRIPTOR.file]
    definitions: set[tuple[str, str]] = set()
    visited: set[str] = set()
    while pending:
        descriptor = pending.pop()
        if descriptor.name in visited:
            continue
        visited.add(descriptor.name)
        source_name = descriptor.name.removesuffix(".proto") + "_pb2.py"
        definitions.add(
            ("temporalio", source_name.removeprefix("temporal/"))
            if source_name.startswith("temporal/")
            else ("protobuf", source_name)
        )
        pending.extend(descriptor.dependencies)
    assert definitions == set(boundary_contracts._HISTORY_PROTOBUF_RESOURCES)


@pytest.mark.parametrize(
    "pin", ["history_boundary_verifier_checksum", "descendant_history_verifier_checksum"]
)
def test_pin_reads_resources_without_loading_any_workflow_module(
    monkeypatch: pytest.MonkeyPatch,
    pin: str,
) -> None:
    requested: list[str] = []

    def locate_top_level(name: str) -> Any:
        assert name in {"gridcrew_contracts", "gridcrew_temporal_workflows", "temporalio"}
        requested.append(name)
        return find_spec(name)

    monkeypatch.setattr(boundary_contracts, "find_spec", locate_top_level)
    assert len(getattr(boundary_contracts, pin)()) == 64
    assert "gridcrew_temporal_workflows" in requested


@pytest.mark.parametrize(
    ("package", "name"),
    [
        ("gridcrew_temporal_workflows", "evaluation_history_boundary.py"),
        ("gridcrew_contracts", "evaluation_history_boundary.py"),
        ("gridcrew_contracts", "json_values.py"),
        ("temporalio", "api/history/v1/message_pb2.py"),
        ("protobuf", "google/protobuf/timestamp_pb2.py"),
    ],
)
def test_current_source_or_schema_changes_invalidate_the_observer_pin_without_caching(
    monkeypatch: pytest.MonkeyPatch,
    package: str,
    name: str,
) -> None:
    original = boundary_contracts._resource_bytes
    before = boundary_contracts.history_boundary_verifier_checksum()

    def changed(current_package: str, current_name: str) -> bytes:
        raw = original(current_package, current_name)
        return (
            raw + b"\n# different source\n"
            if (current_package, current_name) == (package, name)
            else raw
        )

    monkeypatch.setattr(boundary_contracts, "_resource_bytes", changed)
    after = boundary_contracts.history_boundary_verifier_checksum()
    assert after != before
    assert _observe([_event()]).verifier_checksum == after


def test_missing_verifier_source_never_hides_already_observed_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def missing(_: str, __: str) -> bytes:
        raise OSError(CANARY)

    event = _event("workflow_execution_failed")
    event.workflow_execution_failed_event_attributes.failure.message = PRIVATE_MARKER
    monkeypatch.setattr(boundary_contracts, "_resource_bytes", missing)
    with pytest.raises(ValueError, match="Native History verifier resources unavailable"):
        boundary_contracts.history_boundary_verifier_checksum()
    observation = _observe([event])
    assert observation.verifier_checksum is None
    assert observation.violation_codes == ("private_key_material",)
    assert "verifier_source_unavailable" in observation.unverified_codes
    assert not observation.walk_complete
    assert observation.history_checksum == _digest([event])
    _no_echo(observation)


def test_known_violation_after_unreadable_field_is_still_visited() -> None:
    first = _event()
    first.workflow_execution_started_event_attributes.input.payloads.append(
        Payload(metadata={"encoding": b"unavailable-codec"}, data=b"opaque content")
    )
    later = _event("workflow_execution_failed", event_id=2)
    later.workflow_execution_failed_event_attributes.failure.cause.message = PRIVATE_MARKER
    observation = _observe([first, later])
    assert observation.violation_codes == ("private_key_material",)
    assert "unsupported_payload_encoding" in observation.unverified_codes
    assert observation.observed_event_count == 2 and not observation.walk_complete
    _no_echo(observation)


def test_only_original_timestamps_affect_digests_and_no_collection_clock_is_added() -> None:
    event = _event()
    event.event_time.seconds = 123
    first = _observe([event])
    assert _observe([event]).model_dump(mode="json") == first.model_dump(mode="json")
    assert not any("observed_at" in key for key in first.model_dump())
    event.event_time.nanos = 1
    changed = _observe([event])
    assert changed.history_checksum != first.history_checksum
    assert changed.coverage_checksum != first.coverage_checksum
    assert changed.verifier_checksum == first.verifier_checksum


def test_contract_cannot_call_a_missing_pin_or_partial_sequence_a_complete_walk() -> None:
    payload = _observe([_event()]).model_dump(mode="json")
    for change in ({"verifier_checksum": None}, {"observed_event_count": 0}):
        with pytest.raises(ValueError, match="Complete traversal requires"):
            NativeHistoryBoundaryObservation.model_validate({**payload, **change})
