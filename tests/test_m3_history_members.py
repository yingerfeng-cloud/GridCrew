"""Original protobuf member inventory; synthetic bytes only, no live services."""

import base64
import hashlib
import json
from typing import Any, cast
from uuid import UUID

import pytest
from gridcrew_contracts.evaluation_history_members import (
    NativeHistoryMember,
    NativeHistoryMemberInventory,
    history_members_verifier_checksum,
)
from gridcrew_contracts.evaluation_native import EvaluationNativeTarget
from gridcrew_temporal_workflows import evaluation_history_members as producer
from gridcrew_temporal_workflows.evaluation_history_boundary import MAX_FIELDS, MAX_HISTORY_BYTES
from temporalio.api.common.v1 import Header, Memo, Payload, Payloads
from temporalio.api.enums.v1 import EventType
from temporalio.api.failure.v1 import ApplicationFailureInfo, Failure
from temporalio.api.history.v1 import (
    HistoryEvent,
    WorkflowExecutionFailedEventAttributes,
    WorkflowExecutionStartedEventAttributes,
    WorkflowTaskCompletedEventAttributes,
)


def target() -> EvaluationNativeTarget:
    return EvaluationNativeTarget(
        tenant_id=UUID(int=1),
        task_id=UUID(int=2),
        organization_id=UUID(int=3),
        workspace_id=UUID(int=4),
        execution_principal_id=UUID(int=5),
        namespace="members-test",
        workflow_id="members-workflow",
        run_id="members-physical-run",
        run_generation=1,
        workflow_build_id="members-build",
        input_digest="a" * 64,
        release_checksum="b" * 64,
    )


def checksum(events: list[HistoryEvent]) -> str:
    digest = hashlib.sha256(b"gridcrew.native.events.v1\0")
    for event in events:
        raw = event.SerializeToString(deterministic=True)
        digest.update(len(raw).to_bytes(4, "big") + raw)
    return digest.hexdigest()


def start(value: object = None) -> HistoryEvent:
    return HistoryEvent(
        event_id=1,
        event_type=EventType.EVENT_TYPE_WORKFLOW_EXECUTION_STARTED,
        workflow_execution_started_event_attributes=WorkflowExecutionStartedEventAttributes(
            input=Payloads(
                payloads=[
                    Payload(
                        metadata={"encoding": b"json/plain"},
                        data=json.dumps(value, ensure_ascii=False).encode(),
                    )
                ]
            ),
        ),
    )


def observe(events: list[HistoryEvent]) -> NativeHistoryMemberInventory:
    return producer.observe_history_members(
        events, target=target(), history_checksum=checksum(events)
    )


def raw(member: NativeHistoryMember) -> bytes:
    assert member.value_base64 is not None
    return base64.b64decode(member.value_base64, validate=True)


def test_full_original_message_presence_oneof_map_repeated_and_json_inventory() -> None:
    event = start({"nest": [{"引用": "source-A"}, 0, False, None, 1.25]})
    attrs = event.workflow_execution_started_event_attributes
    attrs.header.CopyFrom(
        Header(
            fields={
                "parent": Payload(metadata={"encoding": b"binary/null"}),
            }
        )
    )
    original = event.SerializeToString(deterministic=True)
    inventory = observe([event])
    assert inventory.walk_complete and not inventory.unverified_codes
    assert inventory.history_checksum == checksum([event])
    assert inventory.full_history_privacy == "not_established"
    assert event.SerializeToString(deterministic=True) == original
    assert base64.b64decode(inventory.events[0].raw_event_base64) == original
    assert inventory.events[0].attributes_descriptor == attrs.DESCRIPTOR.full_name
    assert inventory.events[0].event_type_name == "EVENT_TYPE_WORKFLOW_EXECUTION_STARTED"
    kinds = {member.kind for member in inventory.members}
    assert {
        "message",
        "presence",
        "oneof",
        "map",
        "map_key",
        "repeated",
        "scalar",
        "payload",
        "json_object",
        "json_array",
        "json_key",
        "json_scalar",
    } <= kinds
    assert len({member.member_id for member in inventory.members}) == len(inventory.members)
    assert any(
        member.value_encoding == "json_bool" and raw(member) == b"false"
        for member in inventory.members
    )
    assert any(
        member.value_encoding == "json_null" and raw(member) == b"null"
        for member in inventory.members
    )
    assert any(
        member.value_encoding == "json_number" and raw(member) == b"1.25"
        for member in inventory.members
    )
    key = next(
        member
        for member in inventory.members
        if member.kind == "json_key" and raw(member) == "引用".encode()
    )
    assert key.path[-1].key_checksum == hashlib.sha256(b"utf8\0" + "引用".encode()).hexdigest()
    assert any(
        part.field_descriptor and part.field_descriptor.endswith(".input") for part in key.path
    )
    assert any(part.kind == "repeated_item" and part.ordinal == 0 for part in key.path)
    # Absence is explicit in the pinned message schema, without hundreds of
    # separate empty attribute trees or duplicated complete protobuf messages.
    root = next(
        member for member in inventory.members if member.kind == "message" and not member.path
    )
    structure = json.loads(raw(root))
    assert structure["present_fields"] == [1, 3, 6]
    assert structure["absent_presence_fields"]
    assert len(inventory.model_dump_json()) < 200000


def test_failure_cause_stack_details_and_untrusted_text_are_all_private_members() -> None:
    event = HistoryEvent(
        event_id=1,
        event_type=EventType.EVENT_TYPE_WORKFLOW_EXECUTION_FAILED,
        workflow_execution_failed_event_attributes=WorkflowExecutionFailedEventAttributes(
            failure=Failure(
                message="synthetic failure body",
                stack_trace="synthetic stack bytes",
                cause=Failure(message="nested failure"),
                application_failure_info=ApplicationFailureInfo(
                    type="Synthetic",
                    non_retryable=True,
                    details=Payloads(
                        payloads=[
                            Payload(
                                metadata={"encoding": b"json/plain"},
                                data=b'{"detail":"synthetic value"}',
                            )
                        ]
                    ),
                ),
            ),
        ),
    )
    inventory = observe([event])
    assert inventory.walk_complete
    for expected in (b"synthetic failure body", b"synthetic stack bytes", b"nested failure"):
        assert any(raw(member) == expected for member in inventory.members)
    assert any(
        member.descriptor == "temporal.api.failure.v1.Failure" for member in inventory.members
    )
    assert "synthetic failure body" not in repr(inventory)
    assert "synthetic failure body" not in repr(inventory.members)


def test_payload_raw_data_and_every_decoded_leaf_are_kept_together() -> None:
    original_data = b'{ "b" : [1, 2], "a" : "text" }'
    event = start()
    event.workflow_execution_started_event_attributes.input.payloads[0].data = original_data
    inventory = observe([event])
    source = next(
        member
        for member in inventory.members
        if member.kind == "scalar" and member.descriptor == "temporal.api.common.v1.Payload.data"
    )
    assert raw(source) == original_data
    json_members = [member for member in inventory.members if member.kind == "json_scalar"]
    assert {raw(member) for member in json_members} == {b'"text"', b"1", b"2"}
    assert all(member.path[: len(source.path)] == source.path for member in json_members)


def test_map_insertion_order_is_irrelevant_but_key_identity_is_not_ordinal_only() -> None:
    first, second = start(), start()
    items = [
        ("left", Payload(metadata={"encoding": b"json/plain"}, data=b"1")),
        ("right", Payload(metadata={"encoding": b"json/plain"}, data=b"2")),
    ]
    first.workflow_execution_started_event_attributes.memo.CopyFrom(Memo(fields=dict(items)))
    second.workflow_execution_started_event_attributes.memo.CopyFrom(
        Memo(fields=dict(reversed(items)))
    )
    a, b = observe([first]), observe([second])
    assert a == b
    keys = [
        member
        for member in a.members
        if member.kind == "map_key" and member.descriptor.endswith("Memo.fields.key")
    ]
    assert len(keys) == 2 and keys[0].path != keys[1].path
    assert all(member.path[-1].key_checksum for member in keys)


def test_physical_owner_and_event_bytes_are_part_of_each_member_identity() -> None:
    event = start("first")
    a = observe([event])
    other = producer.observe_history_members(
        [event],
        target=target().model_copy(update={"run_id": "other-run"}),
        history_checksum=checksum([event]),
    )
    assert a.members[0].member_id != other.members[0].member_id
    changed = start("second")
    assert a.members[0].member_id != observe([changed]).members[0].member_id


@pytest.mark.parametrize(
    "payload",
    [
        Payload(metadata={"encoding": b"binary/plain"}, data=b"private binary"),
        Payload(metadata={"encoding": b"json/plain", "encryption": b"opaque"}, data=b"1"),
        Payload(metadata={"encoding": b"json/plain"}, data=b'{"same":1,"same":2}'),
        Payload(metadata={"encoding": b"json/plain"}, data=b"NaN"),
        Payload(metadata={"encoding": b"binary/null"}, data=b"not-empty"),
    ],
)
def test_unknown_encoding_metadata_or_invalid_json_keeps_raw_but_never_complete(
    payload: Payload,
) -> None:
    event = start()
    event.workflow_execution_started_event_attributes.input.payloads[0].CopyFrom(payload)
    inventory = observe([event])
    assert not inventory.walk_complete and inventory.unverified_codes
    assert inventory.events[0].raw_event_base64
    assert any(
        member.kind == "scalar" and raw(member) == payload.data for member in inventory.members
    )
    assert inventory.full_history_privacy == "not_established"


def test_unknown_wire_fields_are_preserved_in_original_event_and_explicitly_incomplete() -> None:
    event = start("known")
    raw_original = event.SerializeToString(deterministic=True) + b"\xf8\xf0\x04\x01"
    clone = HistoryEvent.FromString(raw_original)
    inventory = observe([clone])
    assert not inventory.walk_complete and "unknown_wire_fields" in inventory.unverified_codes
    assert base64.b64decode(inventory.events[0].raw_event_base64) == clone.SerializeToString(
        deterministic=True
    )
    assert any(
        member.kind == "json_scalar" and raw(member) == b'"known"' for member in inventory.members
    )


@pytest.mark.parametrize(
    "constant,value,code",
    [
        ("MAX_FIELDS", 4, "field_limit"),
        ("MAX_DEPTH", 0, "depth_limit"),
        ("MAX_PRIVATE_VALUE_BYTES", 1, "private_value_byte_limit"),
        ("MAX_HISTORY_BYTES", 1, "history_byte_limit"),
        ("MAX_MEMBERS", 2, "member_limit"),
    ],
)
def test_actual_bounds_are_not_silently_dropped_and_keep_known_violations(
    monkeypatch: pytest.MonkeyPatch,
    constant: str,
    value: int,
    code: str,
) -> None:
    event = start({"authorization": "Bearer synthetic-only-member-bound-marker"})
    monkeypatch.setattr(producer, constant, value)
    inventory = observe([event])
    assert not inventory.walk_complete and code in inventory.unverified_codes
    assert "bearer_credential_material" in inventory.violation_codes
    if constant == "MAX_PRIVATE_VALUE_BYTES":
        assert any(member.value_base64 is None for member in inventory.members)


def test_payload_byte_and_json_depth_limits_preserve_original_private_data() -> None:
    for data, expected in (
        (b'"' + b"a" * 262144 + b'"', "payload_byte_limit"),
        (b"[" * 30 + b"0" + b"]" * 30, "payload_json_unavailable"),
    ):
        event = start()
        event.workflow_execution_started_event_attributes.input.payloads[0].data = data
        inventory = observe([event])
        assert not inventory.walk_complete and expected in inventory.unverified_codes
        assert any(member.kind == "scalar" and raw(member) == data for member in inventory.members)


def test_unknown_enum_invalid_event_sequence_and_checksum_are_explicit() -> None:
    event = start()
    event.event_id = -1
    event.event_type = cast(Any, 9999)
    inventory = producer.observe_history_members(
        [event], target=target(), history_checksum="f" * 64
    )
    assert not inventory.walk_complete
    assert {
        "event_type_unrecognized",
        "unknown_enum_value",
        "event_sequence_unverified",
        "history_checksum_mismatch",
    } <= set(inventory.unverified_codes)
    assert inventory.history_checksum == checksum([event])


def test_inventory_rejects_removed_duplicate_corrupt_and_cross_owner_members() -> None:
    inventory = observe([start(["one", "two"])])
    for change in ("removed", "duplicate", "raw", "owner"):
        data: dict[str, Any] = inventory.model_dump(mode="json")
        if change == "removed":
            data["members"].pop()
        elif change == "duplicate":
            data["members"].append(data["members"][0])
        elif change == "raw":
            data["members"][0]["value_base64"] = base64.b64encode(b"corrupt").decode()
        else:
            data["owner"]["run_id"] = "different-run"
        with pytest.raises(ValueError):
            NativeHistoryMemberInventory.model_validate(data)


def test_empty_and_invalid_expected_digest_are_not_complete() -> None:
    empty = observe([])
    assert not empty.walk_complete and "empty_history" in empty.unverified_codes
    invalid = producer.observe_history_members([start()], target=target(), history_checksum="bad")
    assert not invalid.walk_complete and invalid.expected_history_checksum is None
    assert "invalid_expected_checksum" in invalid.unverified_codes


def test_member_resource_pin_covers_locked_protobuf_and_both_new_sources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gridcrew_contracts import evaluation_history_boundary as resources

    original = resources._resource_bytes
    before = history_members_verifier_checksum()

    def mutated(package: str, name: str) -> bytes:
        data = original(package, name)
        return (
            data + b"\n# changed\n"
            if (package, name) == ("temporalio", "api/history/v1/message_pb2.py")
            else data
        )

    monkeypatch.setattr(resources, "_resource_bytes", mutated)
    assert history_members_verifier_checksum() != before


async def test_archived_actual_synthetic_task_history_has_complete_non_expanding_inventory() -> (
    None
):
    from tests.fixtures.m3_evaluation_history import HistoryFixture

    f = await HistoryFixture.create()
    before = [event.SerializeToString(deterministic=True) for event in f.events]
    inventory = producer.observe_history_members(
        f.events, target=f.target, history_checksum=checksum(f.events)
    )
    assert inventory.walk_complete and len(inventory.events) == len(f.events)
    assert not inventory.unverified_codes and not inventory.violation_codes
    assert before == [event.SerializeToString(deterministic=True) for event in f.events]
    assert (
        sum(member.value_bytes for member in inventory.members) < producer.MAX_PRIVATE_VALUE_BYTES
    )
    assert inventory.full_history_privacy == "not_established"


def test_original_4096_event_limit_still_admits_a_complete_legal_profile() -> None:
    events = [
        HistoryEvent(
            event_id=index + 1,
            event_type=EventType.EVENT_TYPE_WORKFLOW_TASK_COMPLETED,
            workflow_task_completed_event_attributes=WorkflowTaskCompletedEventAttributes(),
        )
        for index in range(4096)
    ]
    inventory = observe(events)
    assert inventory.walk_complete and inventory.observed_event_count == 4096
    assert inventory.history_bytes < MAX_HISTORY_BYTES
    assert len(inventory.members) < MAX_FIELDS
    assert all(member.value_base64 is not None for member in inventory.members)


def test_event_limit_keeps_partial_inventory_and_complete_expected_size_is_not_claimed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events = [start("first"), start("second")]
    events[1].event_id = 2
    monkeypatch.setattr(producer, "MAX_EVENTS", 1)
    inventory = observe(events)
    assert not inventory.walk_complete
    assert inventory.event_count == 2 and inventory.observed_event_count == 1
    assert inventory.history_checksum is None
    assert {"event_limit", "history_digest_incomplete"} <= set(inventory.unverified_codes)


def test_compact_summary_keeps_digests_counts_and_never_private_members_or_event_bytes() -> None:
    inventory = observe([start({"synthetic-private-field": "synthetic-private-value"})])
    summary = inventory.summary()
    assert summary.walk_complete and summary.member_count == len(inventory.members)
    assert summary.members_checksum == inventory.members_checksum
    assert summary.history_checksum == inventory.history_checksum
    assert summary.owner == inventory.owner and summary.full_history_privacy == "not_established"
    wire = summary.model_dump_json()
    assert not {"members", "events", "value_base64", "raw_event_base64"}.intersection(
        summary.model_dump()
    )
    assert "synthetic-private" not in wire
    assert len(wire) < 3000
    with pytest.raises(ValueError):
        type(summary).model_validate(summary.model_copy(update={"member_count": 0}).model_dump())
