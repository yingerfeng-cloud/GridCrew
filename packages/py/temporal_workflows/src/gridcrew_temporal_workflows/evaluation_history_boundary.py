"""Bounded raw protobuf observation, independent of business-fact extraction.

Positive credential evidence is reported without its text. Absence of such
evidence never establishes safety: source provenance and semantic scope remain
unverified, including for otherwise completely traversed History.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from google.protobuf.message import Message
from gridcrew_contracts.evaluation_history_boundary import (
    NativeHistoryBoundaryObservation,
)
from gridcrew_contracts.evaluation_history_boundary import (
    history_boundary_verifier_checksum as history_boundary_verifier_checksum,
)
from gridcrew_contracts.json_values import JsonShapeError, decode_json
from temporalio.api.common.v1 import Payload
from temporalio.api.enums.v1 import EventType
from temporalio.api.history.v1 import HistoryEvent

MAX_EVENTS = 4096
MAX_HISTORY_BYTES = 8 * 1024 * 1024
MAX_FIELDS = 262144
MAX_DEPTH = 48
MAX_PAYLOAD_BYTES = 262144
MAX_JSON_DEPTH = 24
MAX_JSON_NODES = 32768
HISTORY_PREFIX = b"gridcrew.native.events.v1\0"

_CREDENTIAL_KEYS = frozenset(
    {
        "password",
        "passwd",
        "api_key",
        "apikey",
        "access_key",
        "secret_key",
        "client_secret",
        "access_token",
        "refresh_token",
        "id_token",
        "task_token",
        "authorization",
        "cookie",
        "set-cookie",
        "private_key",
    }
)
_PRIVATE_KEY = re.compile(rb"-----BEGIN (?:RSA |EC |DSA |OPENSSH |ENCRYPTED )?PRIVATE KEY-----")
_BEARER = re.compile(rb"\bBearer[ \t]+[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE)


class _WalkBound(Exception):
    """Only a fixed code, never a field value."""


def _verifier() -> str | None:
    try:
        return history_boundary_verifier_checksum()
    except ValueError:
        # Never substitute a synthetic checksum for unavailable implementation.
        return None


@dataclass
class _Walker:
    field_count: int = 0
    payload_count: int = 0
    complete: bool = True
    violations: set[str] = field(default_factory=set)
    unverified: set[str] = field(
        default_factory=lambda: {"content_source_graph_unbound", "semantic_scope_unverified"}
    )
    coverage: Any = field(
        default_factory=lambda: hashlib.sha256(b"gridcrew.native.history.coverage.v1\0")
    )

    def unknown(self, code: str, *, incomplete: bool = True) -> None:
        self.unverified.add(code)
        if incomplete:
            self.complete = False

    def mark(self, kind: str, data: bytes = b"") -> None:
        if self.field_count >= MAX_FIELDS:
            self.unknown("field_limit")
            raise _WalkBound
        self.field_count += 1
        name = kind.encode("utf-8")
        self.coverage.update(len(name).to_bytes(4, "big") + name)
        self.coverage.update(len(data).to_bytes(8, "big") + hashlib.sha256(data).digest())

    def text(self, value: str | bytes) -> None:
        raw = value.encode("utf-8", errors="surrogatepass") if isinstance(value, str) else value
        if _PRIVATE_KEY.search(raw):
            self.violations.add("private_key_material")
        if _BEARER.search(raw):
            self.violations.add("bearer_credential_material")

    def credential(self, key: object, value: object) -> None:
        if isinstance(key, str) and key.lower() in _CREDENTIAL_KEYS:
            if isinstance(value, (str, bytes)) and value:
                self.violations.add("credential_field_material")
            elif isinstance(value, Payload):
                raw = value.data
                if (
                    len(raw) <= MAX_PAYLOAD_BYTES
                    and value.metadata.get("encoding") == b"json/plain"
                ):
                    try:
                        decoded = decode_json(
                            raw,
                            max_bytes=MAX_PAYLOAD_BYTES,
                            max_depth=MAX_JSON_DEPTH,
                            max_nodes=MAX_JSON_NODES,
                        )
                    except (JsonShapeError, ValueError, TypeError, RecursionError):
                        return
                    if isinstance(decoded, str) and decoded:
                        self.violations.add("credential_field_material")

    def scalar(self, value: Any, *, kind: str) -> None:
        if isinstance(value, bytes):
            self.mark(kind, value)
            self.text(value)
        elif isinstance(value, str):
            self.mark(kind, value.encode("utf-8", errors="surrogatepass"))
            self.text(value)
        elif value is None or isinstance(value, (bool, int, float)):
            self.mark(kind, repr(value).encode("ascii"))
        else:
            self.unknown("unsupported_scalar")

    def json(self, value: Any, depth: int) -> None:
        if depth > MAX_DEPTH:
            self.unknown("depth_limit")
            raise _WalkBound
        if isinstance(value, dict):
            self.mark("json.object")
            for key in sorted(value):
                self.scalar(key, kind="json.key")
                self.credential(key, value[key])
                self.json(value[key], depth + 1)
        elif isinstance(value, list):
            self.mark("json.array")
            for item in value:
                self.json(item, depth + 1)
        else:
            self.scalar(value, kind="json.value")

    def payload(self, value: Payload, depth: int) -> None:
        self.payload_count += 1
        metadata = value.metadata
        raw = value.data
        self.unverified.add("payload_schema_unbound")
        encoding = metadata.get("encoding")
        if set(metadata) - {"encoding", "type"}:
            self.unknown("payload_metadata_unrecognized")
        if "type" in metadata and metadata["type"] not in {
            b"KeywordList",
            b"Keyword",
            b"Text",
            b"Int",
            b"Double",
            b"Bool",
            b"Datetime",
        }:
            self.unknown("payload_metadata_unrecognized")
        if len(raw) > MAX_PAYLOAD_BYTES:
            self.unknown("payload_byte_limit")
            return
        if encoding == b"binary/null" and not raw:
            return
        if encoding != b"json/plain":
            self.unknown("unsupported_payload_encoding")
            return
        try:
            decoded = decode_json(
                raw,
                max_bytes=MAX_PAYLOAD_BYTES,
                max_depth=MAX_JSON_DEPTH,
                max_nodes=MAX_JSON_NODES,
            )
        except (JsonShapeError, ValueError, TypeError, RecursionError):
            self.unknown("payload_json_unavailable")
            return
        self.json(decoded, depth + 1)

    def message(self, value: Message, depth: int = 0) -> None:
        if depth > MAX_DEPTH:
            self.unknown("depth_limit")
            raise _WalkBound
        self.mark("message:" + value.DESCRIPTOR.full_name)
        for descriptor, child in sorted(value.ListFields(), key=lambda item: item[0].number):
            self.mark("field:" + descriptor.full_name)
            self.credential(descriptor.name, child)
            if (
                descriptor.message_type is not None
                and descriptor.message_type.GetOptions().map_entry
            ):
                for key in sorted(child):
                    self.scalar(key, kind="protobuf.map_key")
                    self.credential(key, child[key])
                    self.value(child[key], depth + 1)
            elif descriptor.is_repeated:
                for item in child:
                    self.value(item, depth + 1)
            else:
                self.value(child, depth + 1)
        if isinstance(value, Payload):
            # Raw metadata/data were already visited. Interpret supported data as well.
            self.payload(value, depth)
        if value.DESCRIPTOR.full_name == "temporal.api.failure.v1.Failure":
            self.unverified.add("failure_semantics_unbound")

    def value(self, value: Any, depth: int) -> None:
        if isinstance(value, Message):
            self.message(value, depth)
        else:
            self.scalar(value, kind="protobuf.scalar")


def observe_history_boundary(
    events: Sequence[HistoryEvent], *, history_checksum: str
) -> NativeHistoryBoundaryObservation:
    """Walk actual fields without mutating events or trusting a supplied digest.

    Invalid, unknown or bounded-out content remains unverified. Findings made
    before any such boundary survive. No exception or field content is exported.
    """
    walker = _Walker()
    verifier = _verifier()
    if verifier is None:
        walker.unknown("verifier_source_unavailable")
    count = len(events)
    if not count:
        walker.unknown("empty_history")
    if count > MAX_EVENTS:
        walker.unknown("event_limit")
    expected_valid = (
        isinstance(history_checksum, str)
        and re.fullmatch(r"[0-9a-f]{64}", history_checksum) is not None
    )
    if not expected_valid:
        walker.unknown("invalid_expected_checksum")
    digest = hashlib.sha256(HISTORY_PREFIX)
    size, observed, hashed = 0, 0, 0
    for index in range(min(count, MAX_EVENTS)):
        event: object = events[index]
        if not isinstance(event, HistoryEvent):
            walker.unknown("unsupported_event")
            continue
        try:
            event_size = event.ByteSize()
            if size + event_size > MAX_HISTORY_BYTES:
                walker.unknown("history_byte_limit")
                break
            raw = event.SerializeToString(deterministic=True)
            size += len(raw)
            digest.update(len(raw).to_bytes(4, "big") + raw)
            hashed += 1
            clone = HistoryEvent()
            clone.CopyFrom(event)
            clone.DiscardUnknownFields()
            if clone.SerializeToString(deterministic=True) != raw:
                walker.unknown("unknown_wire_fields")
            if event.event_id != index + 1:
                walker.unknown("event_sequence_unverified")
            try:
                expected = EventType.Name(event.event_type).removeprefix("EVENT_TYPE_").lower()
                if event.WhichOneof("attributes") != expected + "_event_attributes":
                    walker.unknown("event_type_mismatch")
            except ValueError:
                walker.unknown("event_type_unrecognized")
            walker.message(event)
            observed += 1
        except _WalkBound:
            # Keep hashing the bounded original sequence even after traversal stops.
            continue
        except Exception:
            walker.unknown("protobuf_observation_unavailable")
    measured = digest.hexdigest() if hashed == count else None
    if measured is None:
        walker.unknown("history_digest_incomplete")
    elif expected_valid and measured != history_checksum:
        walker.unknown("history_checksum_mismatch")
    return NativeHistoryBoundaryObservation(
        history_checksum=measured,
        event_count=count,
        history_bytes=size if measured is not None else None,
        observed_event_count=observed,
        verifier_checksum=verifier,
        walk_complete=walker.complete and observed == count,
        field_count=walker.field_count,
        payload_count=walker.payload_count,
        coverage_checksum=walker.coverage.hexdigest(),
        violation_codes=tuple(sorted(walker.violations)),
        unverified_codes=tuple(sorted(walker.unverified)),
    )
