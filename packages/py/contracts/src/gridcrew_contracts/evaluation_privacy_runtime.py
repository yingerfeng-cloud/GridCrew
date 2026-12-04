"""Controlled M3 host source originals. None of these records grants privacy approval."""

import base64
import hashlib
import json
from typing import Annotated, Literal, Self
from uuid import UUID

from gridcrew_domain.assembly import payload_checksum
from pydantic import AwareDatetime, Field, JsonValue, model_validator

from gridcrew_contracts.assembly import AssetScopeContract, Checksum, FrozenContract, non_nil_uuid
from gridcrew_contracts.evaluation_journal_closings import JournalArchiveReference
from gridcrew_contracts.evaluation_privacy_sources import (
    PRIVACY_SOURCE_MAX_MEMBERS,
    PrivacySourceFaceInventory,
)

RUNTIME_FACES = ("process_roster", "process_outputs", "telemetry", "read_exports")

NATIVE_METADATA_CHUNK_BYTES = 49152
NATIVE_METADATA_MAX_BYTES = 64 * 1024 * 1024
# Complete 180-Task windows exceed the old 65536-record small-sample ceiling.
# Keep an explicit bound, including fragments rather than just logical records.
NATIVE_WINDOW_MAX_EVENTS = PRIVACY_SOURCE_MAX_MEMBERS


class RuntimeNativeMetadataFrame(FrozenContract):
    """Bounded JSON byte fragment; it never replaces the original metadata."""

    full_checksum: Checksum
    full_size_bytes: Annotated[int, Field(strict=True, ge=2, le=NATIVE_METADATA_MAX_BYTES)]
    data_base64: Annotated[str, Field(max_length=65536)]
    checksum: Checksum
    size_bytes: Annotated[int, Field(strict=True, ge=0, le=NATIVE_METADATA_CHUNK_BYTES)]

    @model_validator(mode="after")
    def original_bytes(self) -> Self:
        raw = base64.b64decode(self.data_base64, validate=True)
        if (
            len(raw) != self.size_bytes
            or base64.b64encode(raw).decode() != self.data_base64
            or hashlib.sha256(raw).hexdigest() != self.checksum
        ):
            raise ValueError("Native metadata fragment differs from its original bytes")
        return self


class RuntimeNativeEvent(FrozenContract):
    """Exact bounded source-channel page member, including physical stream chunks."""

    profile: Literal[
        "gridcrew.evaluation.owned-native-event.v1",
        "gridcrew.evaluation.owned-native-event.v2",
    ] = "gridcrew.evaluation.owned-native-event.v1"
    binding: "RuntimePrivacyBinding"
    producer_instance_id: UUID
    epoch_id: UUID
    sequence: Annotated[int, Field(strict=True, ge=1, le=NATIVE_WINDOW_MAX_EVENTS)]
    previous_checksum: Checksum
    observed_at: AwareDatetime
    kind: Annotated[str, Field(min_length=1, max_length=80)]
    purpose: Literal["business", "source_collection", "source_archive", "late_business"]
    payload: dict[str, JsonValue]
    metadata_frame: RuntimeNativeMetadataFrame | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    part: Annotated[int, Field(strict=True, ge=0, le=8191)]
    parts: Annotated[int, Field(strict=True, ge=1, le=8192)]
    full_raw_checksum: Checksum
    full_raw_bytes: Annotated[int, Field(strict=True, ge=0, le=536870912)]
    raw_base64: Annotated[str, Field(max_length=87384)]
    raw_checksum: Checksum
    raw_size_bytes: Annotated[int, Field(strict=True, ge=0, le=65536)]
    checksum: Checksum

    @model_validator(mode="after")
    def original_bytes(self) -> Self:
        raw = base64.b64decode(self.raw_base64, validate=True)
        if (
            self.part >= self.parts
            or len(raw) != self.raw_size_bytes
            or hashlib.sha256(raw).hexdigest() != self.raw_checksum
            or len(json.dumps(self.payload).encode()) > 131072
            or (
                self.profile == "gridcrew.evaluation.owned-native-event.v1"
                and self.metadata_frame is not None
            )
            or (
                self.profile == "gridcrew.evaluation.owned-native-event.v2"
                and (self.metadata_frame is None or bool(self.payload))
            )
            or payload_checksum(self.model_dump(mode="json", exclude={"checksum"})) != self.checksum
        ):
            raise ValueError("Native event differs from its original bounded channel bytes")
        return self


class RuntimePrivacyBinding(FrozenContract):
    scope: AssetScopeContract
    run_id: UUID
    snapshot_checksum: Checksum
    source_plan_checksum: Checksum
    window_id: UUID

    @model_validator(mode="after")
    def identity(self) -> Self:
        non_nil_uuid(self.run_id, "run_id")
        non_nil_uuid(self.window_id, "window_id")
        if self.scope.workspace_id is None:
            raise ValueError("Runtime privacy sources require their exact evaluation workspace")
        return self


class RuntimeArchiveReference(FrozenContract):
    reference: JournalArchiveReference
    scope: AssetScopeContract
    captured_at: AwareDatetime
    producer_instance_id: UUID

    @model_validator(mode="after")
    def identity(self) -> Self:
        non_nil_uuid(self.producer_instance_id, "producer_instance_id")
        if self.scope.workspace_id is None:
            raise ValueError("Runtime source archive requires its concrete workspace")
        return self


class RuntimeEventPage(FrozenContract):
    profile: Literal["gridcrew.evaluation.runtime-event-page.v1"] = (
        "gridcrew.evaluation.runtime-event-page.v1"
    )
    binding: RuntimePrivacyBinding
    events: tuple[RuntimeNativeEvent, ...] = Field(min_length=1, max_length=128)


class RuntimeArchiveIndex(FrozenContract):
    profile: Literal["gridcrew.evaluation.runtime-archive-index.v1"] = (
        "gridcrew.evaluation.runtime-archive-index.v1"
    )
    binding: RuntimePrivacyBinding
    pages: tuple[RuntimeArchiveReference, ...] = Field(min_length=1, max_length=128)


class RuntimeWindowManifest(FrozenContract):
    profile: Literal["gridcrew.evaluation.runtime-window-manifest.v1"] = (
        "gridcrew.evaluation.runtime-window-manifest.v1"
    )
    binding: RuntimePrivacyBinding
    producer_instances: tuple[UUID, ...] = Field(min_length=1, max_length=32)
    opening: RuntimeArchiveReference
    closing: RuntimeArchiveReference
    indexes: tuple[RuntimeArchiveReference, ...] = Field(min_length=1, max_length=64)
    business_sequence: Annotated[int, Field(strict=True, ge=2, le=NATIVE_WINDOW_MAX_EVENTS)]
    business_checksum: Checksum
    source_checksum: Checksum

    @model_validator(mode="after")
    def immutable_sources(self) -> Self:
        if (
            any(r.scope != self.binding.scope for r in (*self.indexes, self.opening, self.closing))
            or tuple(sorted(set(self.producer_instances))) != self.producer_instances
            or payload_checksum(self.model_dump(mode="json", exclude={"source_checksum"}))
            != self.source_checksum
        ):
            raise ValueError("Window manifest differs from its immutable scoped sources")
        return self


class HostPrivacySources(FrozenContract):
    profile: Literal["gridcrew.evaluation.host-privacy-sources.v1"] = (
        "gridcrew.evaluation.host-privacy-sources.v1"
    )
    binding: RuntimePrivacyBinding
    opening: RuntimeArchiveReference
    closing: RuntimeArchiveReference
    faces: tuple[PrivacySourceFaceInventory, ...] = Field(min_length=4, max_length=4)
    archives: tuple[RuntimeArchiveReference, ...] = Field(min_length=2, max_length=8192)
    violations: tuple[str, ...] = Field(max_length=256)
    unavailable_codes: tuple[str, ...] = Field(max_length=256)
    verifier_checksum: Checksum
    source_checksum: Checksum

    @model_validator(mode="after")
    def bound_originals(self) -> Self:
        if tuple(f.face for f in self.faces) != RUNTIME_FACES:
            raise ValueError("Every controlled host source face must retain the fixed order")
        if any(r.scope != self.binding.scope for r in self.archives):
            raise ValueError("Runtime archives cannot borrow another evaluation scope")
        if self.opening not in self.archives or self.closing not in self.archives:
            raise ValueError("Runtime sources require the exact original opening and closing")
        if self.closing.captured_at < self.opening.captured_at:
            raise ValueError("Runtime closing precedes its original opening")
        if (
            payload_checksum(self.model_dump(mode="json", exclude={"source_checksum"}))
            != self.source_checksum
        ):
            raise ValueError("Runtime source facts differ from their complete document digest")
        return self


class RuntimeProcessEpoch(FrozenContract):
    epoch_id: UUID
    producer_instance_id: UUID
    role: Annotated[str, Field(min_length=1, max_length=64)]
    pid: Annotated[int, Field(strict=True, ge=1)]
    uid: Annotated[int, Field(strict=True, ge=0)]
    parent_pid: Annotated[int, Field(strict=True, ge=1)]
    process_lstart: Annotated[str, Field(min_length=1, max_length=64)]
    argv: tuple[Annotated[str, Field(min_length=1, max_length=4096)], ...] = Field(
        min_length=1, max_length=64
    )
    startup_checksum: Checksum


class RuntimeRoute(FrozenContract):
    route_id: Checksum
    method: Annotated[str, Field(min_length=3, max_length=12)]
    path: Annotated[str, Field(min_length=1, max_length=512)]
    operation_id: Annotated[str, Field(min_length=1, max_length=256)]
    response_schema_checksum: Checksum | None


class RuntimeCaptureRecord(FrozenContract):
    profile: Literal["gridcrew.evaluation.runtime-capture-record.v1"] = (
        "gridcrew.evaluation.runtime-capture-record.v1"
    )
    binding: RuntimePrivacyBinding
    producer_instance_id: UUID
    sequence: Annotated[int, Field(strict=True, ge=1, le=1048576)]
    previous_checksum: Checksum
    observed_at: AwareDatetime
    kind: Literal[
        "process_start",
        "process_stop",
        "stream",
        "stream_end",
        "route_inventory",
        "exchange_start",
        "exchange_body",
        "exchange_end",
        "authorization",
        "otlp_opening",
        "otlp_request",
        "otlp_response",
        "otlp_receiver",
        "otlp_closing",
        "capture_gap",
        "opening",
        "closing",
    ]
    epoch_id: UUID | None
    native_request_id: UUID | None
    payload_json: Annotated[str, Field(min_length=2, max_length=196608)]
    raw_base64: Annotated[str, Field(max_length=87384)]
    raw_size_bytes: Annotated[int, Field(strict=True, ge=0, le=65536)]
    raw_checksum: Checksum
    checksum: Checksum

    @model_validator(mode="after")
    def original_bytes(self) -> Self:
        try:
            raw = base64.b64decode(self.raw_base64, validate=True)
            payload = json.loads(self.payload_json)
        except (ValueError, TypeError) as error:
            raise ValueError("Runtime record requires exact original bytes and JSON") from error
        if (
            not isinstance(payload, dict)
            or len(raw) != self.raw_size_bytes
            or hashlib.sha256(raw).hexdigest() != self.raw_checksum
        ):
            raise ValueError("Runtime record differs from its complete original bytes")
        if payload_checksum(self.model_dump(mode="json", exclude={"checksum"})) != self.checksum:
            raise ValueError("Runtime record differs from its complete document digest")
        return self
