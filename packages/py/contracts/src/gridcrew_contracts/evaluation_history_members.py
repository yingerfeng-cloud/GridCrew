"""Private exhaustive native History inventory, without semantic or privacy approval."""

import base64
import hashlib
import json
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract, LogicalKey
from gridcrew_contracts.evaluation_history_boundary import (
    _HISTORY_PROTOBUF_RESOURCES,
    _resource_checksum,
)
from gridcrew_contracts.model_execution import NativeReference

type Count = Annotated[int, Field(strict=True, ge=0)]
type MemberKind = Literal[
    "message",
    "presence",
    "oneof",
    "repeated",
    "map",
    "map_key",
    "scalar",
    "payload",
    "json_object",
    "json_array",
    "json_key",
    "json_scalar",
]
type MemberEncoding = Literal[
    "bytes",
    "utf8",
    "bool",
    "int",
    "uint",
    "enum",
    "float32",
    "float64",
    "structure",
    "json_null",
    "json_bool",
    "json_number",
    "json_string",
]


def member_canonical_bytes(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def history_members_verifier_checksum() -> str:
    return _resource_checksum(
        b"gridcrew.native.history.members.verifier.v1\0",
        (
            ("gridcrew_contracts", "evaluation_history_members.py"),
            ("gridcrew_contracts", "evaluation_history_boundary.py"),
            ("gridcrew_contracts", "json_values.py"),
            ("gridcrew_temporal_workflows", "evaluation_history_members.py"),
            ("gridcrew_temporal_workflows", "evaluation_history_boundary.py"),
            *_HISTORY_PROTOBUF_RESOURCES,
        ),
    )


class HistoryMemberOwner(FrozenContract):
    tenant_id: UUID
    task_id: UUID
    namespace: NativeReference
    workflow_id: NativeReference
    run_id: NativeReference
    target_checksum: Checksum


class HistoryMemberPathPart(FrozenContract):
    kind: Literal[
        "field",
        "repeated_item",
        "map_key",
        "map_value",
        "json_key",
        "json_value",
        "json_item",
        "oneof",
    ]
    field_number: Annotated[int, Field(strict=True, ge=0, le=536870911)]
    field_descriptor: str | None = Field(default=None, min_length=1, max_length=512)
    ordinal: Count | None = None
    key_checksum: Checksum | None = None

    @model_validator(mode="after")
    def typed_path(self) -> Self:
        if self.field_number == 0 and self.kind not in {
            "json_key",
            "json_value",
            "json_item",
            "oneof",
        }:
            raise ValueError("Protobuf field paths require their descriptor number")
        if self.kind in {"json_key", "json_value", "json_item", "oneof"} and self.field_number:
            raise ValueError("Synthetic payload and oneof path layers use field zero")
        if (self.kind in {"map_key", "map_value", "json_key", "json_value"}) != (
            self.key_checksum is not None
        ):
            raise ValueError("Map and JSON object paths require their exact typed key digest")
        if (
            self.kind
            in {
                "repeated_item",
                "map_key",
                "map_value",
                "json_key",
                "json_value",
                "json_item",
                "oneof",
            }
        ) != (self.ordinal is not None):
            raise ValueError("Repeated, map, JSON and oneof paths require their original ordinal")
        return self


def history_member_identity(
    owner: HistoryMemberOwner,
    event_index: int,
    event_id: int,
    event_checksum: str,
    path: tuple[HistoryMemberPathPart, ...],
    kind: MemberKind,
    descriptor: str,
) -> str:
    return hashlib.sha256(
        member_canonical_bytes(
            {
                "owner": owner.model_dump(mode="json"),
                "event_index": event_index,
                "event_id": event_id,
                "event_checksum": event_checksum,
                "path": [part.model_dump(mode="json") for part in path],
                "kind": kind,
                "descriptor": descriptor,
            }
        )
    ).hexdigest()


class NativeHistoryMember(FrozenContract):
    member_id: Checksum
    event_index: Count
    event_id: Annotated[int, Field(strict=True, ge=-9223372036854775808, le=9223372036854775807)]
    event_checksum: Checksum
    path: tuple[HistoryMemberPathPart, ...] = Field(max_length=96)
    kind: MemberKind
    descriptor: str = Field(min_length=1, max_length=512)
    value_encoding: MemberEncoding
    value_bytes: Count
    value_checksum: Checksum
    value_base64: str | None = Field(default=None, max_length=11184812, repr=False)

    @model_validator(mode="after")
    def original_bytes(self) -> Self:
        if self.value_base64 is not None:
            try:
                raw = base64.b64decode(self.value_base64, validate=True)
            except ValueError:
                raise ValueError("History member private bytes are invalid") from None
            if (
                len(raw) != self.value_bytes
                or hashlib.sha256(raw).hexdigest() != self.value_checksum
            ):
                raise ValueError("History member private bytes differ from their digest")
        return self


class HistoryMemberEvent(FrozenContract):
    event_index: Count
    event_id: Annotated[int, Field(strict=True, ge=-9223372036854775808, le=9223372036854775807)]
    event_type: Annotated[int, Field(strict=True, ge=-2147483648, le=2147483647)]
    event_type_name: str | None = Field(default=None, min_length=1, max_length=256)
    attributes_field_number: Annotated[int, Field(strict=True, ge=1)] | None
    attributes_descriptor: str | None = Field(default=None, min_length=1, max_length=512)
    event_checksum: Checksum
    size_bytes: Count
    complete: bool = Field(strict=True)
    raw_event_base64: str = Field(max_length=11184812, repr=False)

    @model_validator(mode="after")
    def original_event(self) -> Self:
        try:
            raw = base64.b64decode(self.raw_event_base64, validate=True)
        except ValueError:
            raise ValueError("Original History event bytes are invalid") from None
        if len(raw) != self.size_bytes or hashlib.sha256(raw).hexdigest() != self.event_checksum:
            raise ValueError("Original History event bytes differ from their digest")
        return self


class NativeHistoryMemberSummary(FrozenContract):
    """Compact counts/digests only; private event and member bytes are never nested."""

    profile: Literal["gridcrew.native.history-member-summary.v1"] = (
        "gridcrew.native.history-member-summary.v1"
    )
    owner: HistoryMemberOwner
    expected_history_checksum: Checksum | None
    history_checksum: Checksum | None
    event_count: Count
    observed_event_count: Count
    history_bytes: Count
    member_count: Count
    retained_value_bytes: Count
    event_inventory_checksum: Checksum
    members_checksum: Checksum
    verifier_checksum: Checksum | None
    walk_complete: bool = Field(strict=True)
    violation_codes: tuple[LogicalKey, ...] = Field(default=(), max_length=32)
    unverified_codes: tuple[LogicalKey, ...] = Field(default=(), max_length=32)
    full_history_privacy: Literal["not_established"] = "not_established"

    @model_validator(mode="after")
    def complete_summary(self) -> Self:
        if self.observed_event_count > self.event_count:
            raise ValueError("History summary count exceeds its original event inventory")
        if self.walk_complete and (
            self.unverified_codes
            or not self.event_count
            or not self.member_count
            or self.observed_event_count != self.event_count
            or self.history_checksum != self.expected_history_checksum
            or self.verifier_checksum is None
        ):
            raise ValueError("Incomplete History summary cannot claim complete traversal")
        for codes in (self.violation_codes, self.unverified_codes):
            if tuple(sorted(set(codes))) != codes:
                raise ValueError("History summary codes must be unique and sorted")
        return self


class NativeHistoryMemberInventory(FrozenContract):
    profile: Literal["gridcrew.native.history-members.v1"] = "gridcrew.native.history-members.v1"
    owner: HistoryMemberOwner
    expected_history_checksum: Checksum | None
    history_checksum: Checksum | None
    event_count: Count
    observed_event_count: Count
    history_bytes: Count
    events: tuple[HistoryMemberEvent, ...] = Field(max_length=4096, repr=False)
    members: tuple[NativeHistoryMember, ...] = Field(max_length=1048576, repr=False)
    members_checksum: Checksum
    verifier_checksum: Checksum | None
    walk_complete: bool = Field(strict=True)
    violation_codes: tuple[LogicalKey, ...] = Field(default=(), max_length=32)
    unverified_codes: tuple[LogicalKey, ...] = Field(default=(), max_length=32)
    full_history_privacy: Literal["not_established"] = "not_established"

    @model_validator(mode="after")
    def complete_original_inventory(self) -> Self:
        if self.observed_event_count != len(self.events) or len(self.events) > self.event_count:
            raise ValueError("History member event inventory exceeds its original source")
        if len({event.event_index for event in self.events}) != len(self.events):
            raise ValueError("History member events require unique original ordinals")
        if self.history_bytes != sum(event.size_bytes for event in self.events):
            raise ValueError("History member bytes differ from the complete event inventory")
        if tuple(event.event_index for event in self.events) != tuple(
            sorted(event.event_index for event in self.events)
        ):
            raise ValueError("History member events must retain their source order")
        if len(self.events) == self.event_count:
            original = hashlib.sha256(b"gridcrew.native.events.v1\0")
            for event in self.events:
                raw = base64.b64decode(event.raw_event_base64, validate=True)
                original.update(len(raw).to_bytes(4, "big") + raw)
            if self.history_checksum != original.hexdigest():
                raise ValueError("History members differ from the original complete event digest")
        events = {event.event_index: event for event in self.events}
        seen = set()
        for member in self.members:
            member_event = events.get(member.event_index)
            if (
                member_event is None
                or (member_event.event_id, member_event.event_checksum)
                != (member.event_id, member.event_checksum)
                or member.member_id
                != history_member_identity(
                    self.owner,
                    member.event_index,
                    member.event_id,
                    member.event_checksum,
                    member.path,
                    member.kind,
                    member.descriptor,
                )
                or member.member_id in seen
            ):
                raise ValueError("History member identity differs from its exact original event")
            seen.add(member.member_id)
        digest = hashlib.sha256(b"gridcrew.native.history.members.v1\0")
        for member in self.members:
            raw = member_canonical_bytes(member.model_dump(mode="json"))
            digest.update(len(raw).to_bytes(8, "big") + raw)
        if digest.hexdigest() != self.members_checksum:
            raise ValueError("History member inventory differs from its complete digest")
        for codes in (self.violation_codes, self.unverified_codes):
            if tuple(sorted(set(codes))) != codes:
                raise ValueError("History member codes must be unique and sorted")
        if self.walk_complete and (
            self.unverified_codes
            or self.observed_event_count != self.event_count
            or not self.event_count
            or self.history_checksum != self.expected_history_checksum
            or self.verifier_checksum is None
            or any(not event.complete for event in self.events)
            or any(
                event.event_index != index or event.event_id != index + 1
                for index, event in enumerate(self.events)
            )
            or any(member.value_base64 is None for member in self.members)
        ):
            raise ValueError("An incomplete original inventory cannot claim complete traversal")
        return self

    def summary(self) -> NativeHistoryMemberSummary:
        """Only finite metadata survives case/native projections or result archives."""
        event_digest = hashlib.sha256(
            member_canonical_bytes(
                [
                    event.model_dump(mode="json", exclude={"raw_event_base64"})
                    for event in self.events
                ]
            )
        ).hexdigest()
        return NativeHistoryMemberSummary(
            owner=self.owner,
            expected_history_checksum=self.expected_history_checksum,
            history_checksum=self.history_checksum,
            event_count=self.event_count,
            observed_event_count=self.observed_event_count,
            history_bytes=self.history_bytes,
            member_count=len(self.members),
            retained_value_bytes=sum(
                member.value_bytes for member in self.members if member.value_base64 is not None
            ),
            event_inventory_checksum=event_digest,
            members_checksum=self.members_checksum,
            verifier_checksum=self.verifier_checksum,
            walk_complete=self.walk_complete,
            violation_codes=self.violation_codes,
            unverified_codes=self.unverified_codes,
        )
