"""Enumerate original protobuf and decoded Payload members without semantic approval."""

import base64
import hashlib
import math
import re
import struct
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, cast

from google.protobuf.descriptor import FieldDescriptor, OneofDescriptor
from google.protobuf.message import Message
from gridcrew_contracts.evaluation_history_members import (
    HistoryMemberEvent,
    HistoryMemberOwner,
    HistoryMemberPathPart,
    MemberEncoding,
    MemberKind,
    NativeHistoryMember,
    NativeHistoryMemberInventory,
    history_member_identity,
    history_members_verifier_checksum,
    member_canonical_bytes,
)
from gridcrew_contracts.evaluation_native import EvaluationNativeTarget
from gridcrew_contracts.json_values import JsonShapeError, decode_json
from temporalio.api.common.v1 import Payload
from temporalio.api.enums.v1 import EventType
from temporalio.api.history.v1 import HistoryEvent

from gridcrew_temporal_workflows.evaluation_history_boundary import (
    HISTORY_PREFIX,
    MAX_DEPTH,
    MAX_EVENTS,
    MAX_FIELDS,
    MAX_HISTORY_BYTES,
    MAX_JSON_DEPTH,
    MAX_JSON_NODES,
    MAX_PAYLOAD_BYTES,
    observe_history_boundary,
)

# The original traversal budgets are unchanged. Presence/container records do
# not consume a second legacy field unit. Private value bytes are linear:
# original scalar bytes + decoded JSON leaf bytes + compact structural facts.
MAX_MEMBERS = MAX_FIELDS * 4
MAX_PRIVATE_VALUE_BYTES = MAX_HISTORY_BYTES * 4


class _InventoryBound(Exception):
    pass


def _key_checksum(encoding: MemberEncoding, raw: bytes) -> str:
    return hashlib.sha256(encoding.encode("ascii") + b"\0" + raw).hexdigest()


@dataclass
class _Inventory:
    owner: HistoryMemberOwner
    members: list[NativeHistoryMember] = field(default_factory=list)
    unknown: set[str] = field(default_factory=set)
    units: int = 0
    rejections: int = 0
    private_bytes: int = 0
    event_index: int = 0
    event_id: int = 0
    event_checksum: str = "0" * 64

    def reject(self, code: str) -> None:
        self.unknown.add(code)
        self.rejections += 1

    def unit(self) -> None:
        if self.units >= MAX_FIELDS:
            self.reject("field_limit")
            raise _InventoryBound
        self.units += 1

    def add(
        self,
        path: tuple[HistoryMemberPathPart, ...],
        kind: MemberKind,
        descriptor: str,
        encoding: MemberEncoding,
        raw: bytes,
    ) -> None:
        if len(self.members) >= MAX_MEMBERS:
            self.reject("member_limit")
            raise _InventoryBound
        encoded = None
        if len(raw) > MAX_HISTORY_BYTES:
            self.reject("member_byte_limit")
        elif self.private_bytes + len(raw) > MAX_PRIVATE_VALUE_BYTES:
            self.reject("private_value_byte_limit")
        else:
            self.private_bytes += len(raw)
            encoded = base64.b64encode(raw).decode("ascii")
        self.members.append(
            NativeHistoryMember(
                member_id=history_member_identity(
                    self.owner,
                    self.event_index,
                    self.event_id,
                    self.event_checksum,
                    path,
                    kind,
                    descriptor,
                ),
                event_index=self.event_index,
                event_id=self.event_id,
                event_checksum=self.event_checksum,
                path=path,
                kind=kind,
                descriptor=descriptor,
                value_encoding=encoding,
                value_bytes=len(raw),
                value_checksum=hashlib.sha256(raw).hexdigest(),
                value_base64=encoded,
            )
        )

    def scalar(self, descriptor: FieldDescriptor, value: Any) -> tuple[MemberEncoding, bytes]:
        kind = descriptor.type
        if kind == FieldDescriptor.TYPE_STRING:
            return "utf8", value.encode("utf-8", errors="surrogatepass")
        if kind == FieldDescriptor.TYPE_BYTES:
            return "bytes", bytes(value)
        if kind == FieldDescriptor.TYPE_BOOL:
            return "bool", b"true" if value else b"false"
        if kind == FieldDescriptor.TYPE_ENUM:
            if descriptor.enum_type is None or value not in descriptor.enum_type.values_by_number:
                self.reject("unknown_enum_value")
            return "enum", str(value).encode("ascii")
        if kind in {FieldDescriptor.TYPE_FLOAT, FieldDescriptor.TYPE_DOUBLE}:
            if not math.isfinite(value):
                self.reject("nonfinite_scalar")
            return (
                ("float32", struct.pack(">f", value))
                if kind == FieldDescriptor.TYPE_FLOAT
                else ("float64", struct.pack(">d", value))
            )
        if kind in {
            FieldDescriptor.TYPE_INT32,
            FieldDescriptor.TYPE_INT64,
            FieldDescriptor.TYPE_SINT32,
            FieldDescriptor.TYPE_SINT64,
            FieldDescriptor.TYPE_SFIXED32,
            FieldDescriptor.TYPE_SFIXED64,
        }:
            return "int", str(value).encode("ascii")
        if kind in {
            FieldDescriptor.TYPE_UINT32,
            FieldDescriptor.TYPE_UINT64,
            FieldDescriptor.TYPE_FIXED32,
            FieldDescriptor.TYPE_FIXED64,
        }:
            return "uint", str(value).encode("ascii")
        self.reject("unsupported_scalar")
        raise _InventoryBound

    def value(
        self,
        descriptor: FieldDescriptor,
        value: Any,
        path: tuple[HistoryMemberPathPart, ...],
        depth: int,
    ) -> None:
        if isinstance(value, Message):
            self.message(value, path, depth)
        else:
            self.unit()
            encoding, raw = self.scalar(descriptor, value)
            self.add(path, "scalar", descriptor.full_name, encoding, raw)

    def message(
        self,
        message: Message,
        path: tuple[HistoryMemberPathPart, ...],
        depth: int,
    ) -> None:
        if depth > MAX_DEPTH:
            self.reject("depth_limit")
            raise _InventoryBound
        self.unit()
        fields = sorted(message.ListFields(), key=lambda item: item[0].number)
        present = {descriptor.number for descriptor, _ in fields}
        self.add(
            path,
            "message",
            message.DESCRIPTOR.full_name,
            "structure",
            member_canonical_bytes(
                {
                    "present_fields": sorted(present),
                    "absent_presence_fields": sorted(
                        descriptor.number
                        for descriptor in message.DESCRIPTOR.fields
                        if descriptor.has_presence and descriptor.number not in present
                    ),
                }
            ),
        )
        for ordinal, untyped_oneof in enumerate(message.DESCRIPTOR.oneofs):
            oneof = cast(OneofDescriptor, untyped_oneof)
            selected = message.WhichOneof(oneof.name)
            number = message.DESCRIPTOR.fields_by_name[selected].number if selected else 0
            self.add(
                (
                    *path,
                    HistoryMemberPathPart(
                        kind="oneof",
                        field_number=0,
                        field_descriptor=oneof.full_name,
                        ordinal=ordinal,
                    ),
                ),
                "oneof",
                oneof.full_name,
                "int",
                str(number).encode("ascii"),
            )
        for descriptor, child in fields:
            self.unit()
            field_path = (
                *path,
                HistoryMemberPathPart(
                    kind="field",
                    field_number=descriptor.number,
                    field_descriptor=descriptor.full_name,
                ),
            )
            self.add(field_path, "presence", descriptor.full_name, "bool", b"true")
            if (
                descriptor.message_type is not None
                and descriptor.message_type.GetOptions().map_entry
            ):
                self.add(
                    field_path, "map", descriptor.full_name, "int", str(len(child)).encode("ascii")
                )
                key_descriptor = descriptor.message_type.fields_by_name["key"]
                value_descriptor = descriptor.message_type.fields_by_name["value"]
                keys = [(self.scalar(key_descriptor, key), key) for key in child]
                for ordinal, ((encoding, raw), key) in enumerate(
                    sorted(keys, key=lambda item: item[0])
                ):
                    digest = _key_checksum(encoding, raw)
                    key_path = (
                        *path,
                        HistoryMemberPathPart(
                            kind="map_key",
                            field_number=descriptor.number,
                            field_descriptor=descriptor.full_name,
                            ordinal=ordinal,
                            key_checksum=digest,
                        ),
                    )
                    value_path = (
                        *path,
                        HistoryMemberPathPart(
                            kind="map_value",
                            field_number=descriptor.number,
                            field_descriptor=descriptor.full_name,
                            ordinal=ordinal,
                            key_checksum=digest,
                        ),
                    )
                    self.unit()
                    self.add(key_path, "map_key", descriptor.full_name + ".key", encoding, raw)
                    self.value(value_descriptor, child[key], value_path, depth + 1)
            elif descriptor.is_repeated:
                self.add(
                    field_path,
                    "repeated",
                    descriptor.full_name,
                    "int",
                    str(len(child)).encode("ascii"),
                )
                for ordinal, item in enumerate(child):
                    item_path = (
                        *path,
                        HistoryMemberPathPart(
                            kind="repeated_item",
                            field_number=descriptor.number,
                            field_descriptor=descriptor.full_name,
                            ordinal=ordinal,
                        ),
                    )
                    self.value(descriptor, item, item_path, depth + 1)
            else:
                self.value(descriptor, child, field_path, depth + 1)
        if isinstance(message, Payload):
            self.payload(message, path, depth)

    def payload(
        self, payload: Payload, path: tuple[HistoryMemberPathPart, ...], depth: int
    ) -> None:
        encoding = payload.metadata.get("encoding")
        self.add(
            path,
            "payload",
            payload.DESCRIPTOR.full_name,
            "structure",
            member_canonical_bytes(
                {
                    "encoding_base64": base64.b64encode(encoding).decode("ascii")
                    if encoding is not None
                    else None,
                    "data_bytes": len(payload.data),
                }
            ),
        )
        if set(payload.metadata) - {"encoding", "type"} or (
            "type" in payload.metadata
            and payload.metadata["type"]
            not in {
                b"KeywordList",
                b"Keyword",
                b"Text",
                b"Int",
                b"Double",
                b"Bool",
                b"Datetime",
            }
        ):
            self.reject("payload_metadata_unrecognized")
        if len(payload.data) > MAX_PAYLOAD_BYTES:
            self.reject("payload_byte_limit")
            return
        if encoding == b"binary/null" and not payload.data:
            return
        if encoding != b"json/plain":
            self.reject("unsupported_payload_encoding")
            return
        try:
            value = decode_json(
                payload.data,
                max_bytes=MAX_PAYLOAD_BYTES,
                max_depth=MAX_JSON_DEPTH,
                max_nodes=MAX_JSON_NODES,
            )
        except (JsonShapeError, ValueError, TypeError, RecursionError):
            self.reject("payload_json_unavailable")
            return
        data_descriptor = payload.DESCRIPTOR.fields_by_name["data"]
        data_path = (
            *path,
            HistoryMemberPathPart(
                kind="field",
                field_number=data_descriptor.number,
                field_descriptor=data_descriptor.full_name,
            ),
        )
        self.json(value, data_path, depth + 1)

    def json(self, value: Any, path: tuple[HistoryMemberPathPart, ...], depth: int) -> None:
        if depth > MAX_DEPTH:
            self.reject("depth_limit")
            raise _InventoryBound
        self.unit()
        if isinstance(value, dict):
            keys = sorted(value)
            digests = [_key_checksum("utf8", key.encode("utf-8")) for key in keys]
            self.add(
                path,
                "json_object",
                "json.object",
                "structure",
                member_canonical_bytes({"keys": digests}),
            )
            for ordinal, (key, digest) in enumerate(zip(keys, digests, strict=True)):
                self.unit()
                self.add(
                    (
                        *path,
                        HistoryMemberPathPart(
                            kind="json_key",
                            field_number=0,
                            ordinal=ordinal,
                            key_checksum=digest,
                        ),
                    ),
                    "json_key",
                    "json.key",
                    "utf8",
                    key.encode("utf-8"),
                )
                self.json(
                    value[key],
                    (
                        *path,
                        HistoryMemberPathPart(
                            kind="json_value",
                            field_number=0,
                            ordinal=ordinal,
                            key_checksum=digest,
                        ),
                    ),
                    depth + 1,
                )
        elif isinstance(value, list):
            self.add(
                path,
                "json_array",
                "json.array",
                "structure",
                member_canonical_bytes({"length": len(value)}),
            )
            for ordinal, item in enumerate(value):
                self.json(
                    item,
                    (
                        *path,
                        HistoryMemberPathPart(
                            kind="json_item",
                            field_number=0,
                            ordinal=ordinal,
                        ),
                    ),
                    depth + 1,
                )
        else:
            encoding: MemberEncoding = (
                "json_null"
                if value is None
                else "json_bool"
                if type(value) is bool
                else "json_number"
                if type(value) in {int, float}
                else "json_string"
            )
            self.add(path, "json_scalar", "json.scalar", encoding, member_canonical_bytes(value))


def observe_history_members(
    events: Sequence[HistoryEvent],
    *,
    target: EvaluationNativeTarget,
    history_checksum: str,
) -> NativeHistoryMemberInventory:
    """Inventory original events, including explicit missing/unknown coverage.

    Raw events remain unchanged. Private bytes are only source material for later
    semantic ownership checks; a complete traversal never grants privacy approval.
    """
    owner = HistoryMemberOwner(
        tenant_id=target.tenant_id,
        task_id=target.task_id,
        namespace=target.namespace,
        workflow_id=target.workflow_id,
        run_id=target.run_id,
        target_checksum=hashlib.sha256(
            member_canonical_bytes(target.model_dump(mode="json"))
        ).hexdigest(),
    )
    walker = _Inventory(owner)
    expected = history_checksum if re.fullmatch(r"[0-9a-f]{64}", history_checksum) else None
    if expected is None:
        walker.reject("invalid_expected_checksum")
    try:
        verifier = history_members_verifier_checksum()
    except ValueError:
        verifier = None
        walker.reject("verifier_source_unavailable")
    count = len(events)
    if not count:
        walker.reject("empty_history")
    if count > MAX_EVENTS:
        walker.reject("event_limit")
    digest = hashlib.sha256(HISTORY_PREFIX)
    size, hashed = 0, 0
    observed = []
    for index in range(min(count, MAX_EVENTS)):
        event: object = events[index]
        if not isinstance(event, HistoryEvent):
            walker.reject("unsupported_event")
            continue
        if size + event.ByteSize() > MAX_HISTORY_BYTES:
            walker.reject("history_byte_limit")
            break
        raw = event.SerializeToString(deterministic=True)
        size += len(raw)
        digest.update(len(raw).to_bytes(4, "big") + raw)
        hashed += 1
        walker.event_index, walker.event_id = index, event.event_id
        walker.event_checksum = hashlib.sha256(raw).hexdigest()
        before = walker.rejections
        name = None
        attribute = event.WhichOneof("attributes")
        try:
            name = EventType.Name(event.event_type)
            if attribute != name.removeprefix("EVENT_TYPE_").lower() + "_event_attributes":
                walker.reject("event_type_mismatch")
        except ValueError:
            walker.reject("event_type_unrecognized")
        if event.event_id != index + 1:
            walker.reject("event_sequence_unverified")
        clone = HistoryEvent()
        clone.CopyFrom(event)
        clone.DiscardUnknownFields()
        if clone.SerializeToString(deterministic=True) != raw:
            walker.reject("unknown_wire_fields")
        try:
            walker.message(event, (), 0)
        except _InventoryBound:
            pass
        except (ValueError, TypeError, UnicodeError, RecursionError, OverflowError):
            walker.reject("protobuf_member_unavailable")
        descriptor = event.DESCRIPTOR.fields_by_name[attribute] if attribute else None
        observed.append(
            HistoryMemberEvent(
                event_index=index,
                event_id=event.event_id,
                event_type=event.event_type,
                event_type_name=name,
                attributes_field_number=descriptor.number if descriptor is not None else None,
                attributes_descriptor=descriptor.message_type.full_name
                if descriptor is not None and descriptor.message_type is not None
                else None,
                event_checksum=walker.event_checksum,
                size_bytes=len(raw),
                complete=before == walker.rejections,
                raw_event_base64=base64.b64encode(raw).decode("ascii"),
            )
        )
    measured = digest.hexdigest() if hashed == count else None
    if measured is None:
        walker.reject("history_digest_incomplete")
    elif measured != expected:
        walker.reject("history_checksum_mismatch")
    member_digest = hashlib.sha256(b"gridcrew.native.history.members.v1\0")
    for member in walker.members:
        raw = member_canonical_bytes(member.model_dump(mode="json"))
        member_digest.update(len(raw).to_bytes(8, "big") + raw)
    # Preserve all positive findings of the existing raw observer, even when this
    # inventory encounters a later bound/unknown field. No old semantics change.
    boundary = observe_history_boundary(events, history_checksum=history_checksum)
    return NativeHistoryMemberInventory(
        owner=owner,
        expected_history_checksum=expected,
        history_checksum=measured,
        event_count=count,
        observed_event_count=len(observed),
        history_bytes=size,
        events=tuple(observed),
        members=tuple(walker.members),
        members_checksum=member_digest.hexdigest(),
        verifier_checksum=verifier,
        walk_complete=not walker.unknown and len(observed) == count,
        violation_codes=boundary.violation_codes,
        unverified_codes=tuple(sorted(walker.unknown)),
    )
