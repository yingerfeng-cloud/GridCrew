"""Lossless bounded runtime pages; old plain pages remain readable.

Compression changes storage framing only. Every native event, metadata byte,
physical byte, scope and chain checksum must survive reconstruction.
"""

import base64
import gzip
import hashlib
import json
import zlib
from collections.abc import Iterator, Sequence
from typing import Annotated, Any, Literal

from pydantic import Field

from gridcrew_contracts.assembly import Checksum, FrozenContract
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.evaluation_privacy_runtime import (
    RuntimeEventPage,
    RuntimeNativeEvent,
    RuntimePrivacyBinding,
)
from gridcrew_contracts.json_values import decode_json

PAGE_MAX_EVENTS = 512
PAGE_MAX_EXPANDED_BYTES = 16 * 1024 * 1024
PAGE_MAX_COMPRESSED_BYTES = 180 * 1024


class _BoundedRuntimeGzipDocument(FrozenContract):
    codec: Literal["gzip"] = "gzip"
    expanded_size_bytes: Annotated[int, Field(strict=True, ge=2, le=PAGE_MAX_EXPANDED_BYTES)]
    expanded_checksum: Checksum
    data_base64: Annotated[str, Field(max_length=4 * ((524288 + 2) // 3))]

    def original_bytes(self) -> bytes:
        compressed = base64.b64decode(self.data_base64, validate=True)
        if len(compressed) > 524288 or base64.b64encode(compressed).decode() != self.data_base64:
            raise ValueError("Runtime page is not its bounded canonical compressed original")
        inflater = zlib.decompressobj(wbits=31)
        try:
            # No unbounded gzip.decompress: a bomb cannot allocate beyond this
            # page's declared, independently limited original length plus one.
            raw = inflater.decompress(compressed, self.expanded_size_bytes + 1)
        except zlib.error:
            raise ValueError("Runtime page compressed stream is invalid") from None
        if (
            len(raw) != self.expanded_size_bytes
            or inflater.unconsumed_tail
            or inflater.unused_data
            or not inflater.eof
            or hashlib.sha256(raw).hexdigest() != self.expanded_checksum
        ):
            raise ValueError("Runtime page is truncated, extended or differs from its original")
        return raw


class RuntimeCompressedEventPage(_BoundedRuntimeGzipDocument):
    profile: Literal["gridcrew.evaluation.runtime-event-page.v2"] = (
        "gridcrew.evaluation.runtime-event-page.v2"
    )
    binding: RuntimePrivacyBinding
    event_count: Annotated[int, Field(strict=True, ge=1, le=PAGE_MAX_EVENTS)]
    data_base64: Annotated[str, Field(max_length=4 * ((PAGE_MAX_COMPRESSED_BYTES + 2) // 3))]

    def original_events(self) -> tuple[RuntimeNativeEvent, ...]:
        decoded = decode_json(
            self.original_bytes(),
            max_bytes=PAGE_MAX_EXPANDED_BYTES,
            max_depth=48,
            max_nodes=2097152,
        )
        if not isinstance(decoded, list) or len(decoded) != self.event_count:
            raise ValueError("Runtime page omitted or added an original event")
        events = tuple(RuntimeNativeEvent.model_validate(event) for event in decoded)
        if any(event.binding != self.binding for event in events):
            raise ValueError("Runtime page substituted another native scope or Run")
        return events


class RuntimeArchiveAuthorizationChunk(_BoundedRuntimeGzipDocument):
    profile: Literal["gridcrew.evaluation.runtime-archive-authorization-chunk.v1"] = (
        "gridcrew.evaluation.runtime-archive-authorization-chunk.v1"
    )
    segment_count: Annotated[int, Field(strict=True, ge=1, le=32)]

    def original_segments(self) -> tuple[dict[str, Any], ...]:
        from gridcrew_contracts.evaluation_privacy_runtime import RuntimeArchiveReference
        from gridcrew_contracts.model_authorizations import ModelAuthorizationEnvelope

        value = decode_json(
            self.original_bytes(),
            max_bytes=PAGE_MAX_EXPANDED_BYTES,
            max_depth=48,
            max_nodes=2097152,
        )
        if not isinstance(value, list) or len(value) != self.segment_count:
            raise ValueError("Archive authority chunk omitted or added an original segment")
        result = []
        for segment in value:
            if not isinstance(segment, dict) or set(segment) != {"reference", "authorizations"}:
                raise ValueError("Complete original archive authority segment required")
            RuntimeArchiveReference.model_validate(segment["reference"])
            ModelAuthorizationEnvelope.model_validate(segment["authorizations"])
            result.append(segment)
        return tuple(result)


def encode_authorization_chunks(
    segments: Sequence[dict[str, Any]],
) -> Iterator[RuntimeArchiveAuthorizationChunk]:
    start = 0
    while start < len(segments):
        count = min(32, len(segments) - start)
        while True:
            raw = json.dumps(
                list(segments[start : start + count]),
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode()
            if len(raw) <= PAGE_MAX_EXPANDED_BYTES:
                compressed = gzip.compress(raw, compresslevel=6, mtime=0)
                if len(compressed) <= 524288:
                    break
            if count == 1:
                raise ValueError("One complete archive authority segment exceeds its bound")
            count //= 2
        yield RuntimeArchiveAuthorizationChunk(
            segment_count=count,
            expanded_size_bytes=len(raw),
            expanded_checksum=hashlib.sha256(raw).hexdigest(),
            data_base64=base64.b64encode(compressed).decode(),
        )
        start += count


def encode_runtime_pages(
    binding: RuntimePrivacyBinding, events: Sequence[RuntimeNativeEvent]
) -> Iterator[RuntimeCompressedEventPage]:
    """Split bounded complete prefixes without dropping any byte."""
    start = 0
    while start < len(events):
        pieces: list[bytes] = []
        size = 2
        for event in events[start : start + PAGE_MAX_EVENTS]:
            piece = json.dumps(
                event.model_dump(mode="json"),
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode()
            if pieces and size + len(piece) + 1 > PAGE_MAX_EXPANDED_BYTES:
                break
            if size + len(piece) > PAGE_MAX_EXPANDED_BYTES or event.binding != binding:
                raise ValueError("One runtime event exceeds its original bounded page")
            size += len(piece) + (1 if pieces else 0)
            pieces.append(piece)
        while True:
            raw = b"[" + b",".join(pieces) + b"]"
            compressed = gzip.compress(raw, compresslevel=6, mtime=0)
            if len(compressed) <= PAGE_MAX_COMPRESSED_BYTES:
                break
            if len(pieces) == 1:
                raise ValueError("One runtime event exceeds its compressed M1 page")
            pieces = pieces[: max(1, len(pieces) // 2)]
        page = RuntimeCompressedEventPage(
            binding=binding,
            event_count=len(pieces),
            expanded_size_bytes=len(raw),
            expanded_checksum=hashlib.sha256(raw).hexdigest(),
            data_base64=base64.b64encode(compressed).decode(),
        )
        assembly_bytes(page.model_dump(mode="json"))
        yield page
        start += len(pieces)


def decode_runtime_page(raw: bytes) -> tuple[RuntimePrivacyBinding, tuple[RuntimeNativeEvent, ...]]:
    value = decode_json(raw, max_bytes=262144, max_depth=48, max_nodes=65536)
    if (
        isinstance(value, dict)
        and value.get("profile") == "gridcrew.evaluation.runtime-event-page.v2"
    ):
        page = RuntimeCompressedEventPage.model_validate(value)
        return page.binding, page.original_events()
    old = RuntimeEventPage.model_validate(value)
    return old.binding, old.events
