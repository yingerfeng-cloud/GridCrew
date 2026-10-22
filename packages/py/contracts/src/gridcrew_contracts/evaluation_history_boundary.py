"""Content-free observations of raw native History; never a privacy approval."""

import hashlib
from importlib.metadata import version
from importlib.util import find_spec
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract, LogicalKey
from gridcrew_contracts.model_execution import NativeReference

Count = Annotated[int, Field(strict=True, ge=0)]

# These are installed resources, not imports of the execution package. In
# particular, importing gridcrew_temporal_workflows would register workflows in
# an application-only reader. find_spec on a top-level package only locates it.
_BOUNDARY_RESOURCES = (
    ("gridcrew_temporal_workflows", "evaluation_history_boundary.py"),
    ("gridcrew_contracts", "evaluation_history_boundary.py"),
    ("gridcrew_contracts", "json_values.py"),
)
_DESCENDANT_RESOURCES = (
    ("gridcrew_temporal_workflows", "evaluation_history_descendants.py"),
    ("gridcrew_temporal_workflows", "evaluation_history_boundary.py"),
    ("gridcrew_temporal_workflows", "constants.py"),
    ("gridcrew_contracts", "evaluation_history_boundary.py"),
    ("gridcrew_contracts", "task_agent_approval_round.py"),
    ("gridcrew_contracts", "task_commands.py"),
)
# Transitive generated definitions of HistoryEvent at the locked Temporal
# version. Bind their actual installed bytes, as well as dependency versions.
# Changes to this frozen inventory are themselves covered by this module's pin.
_HISTORY_PROTOBUF_RESOURCES = (
    ("protobuf", "google/protobuf/duration_pb2.py"),
    ("protobuf", "google/protobuf/empty_pb2.py"),
    ("protobuf", "google/protobuf/field_mask_pb2.py"),
    ("protobuf", "google/protobuf/timestamp_pb2.py"),
    ("protobuf", "google/protobuf/wrappers_pb2.py"),
    *(
        ("temporalio", f"api/{name}_pb2.py")
        for name in (
            "activity/v1/message",
            "callback/v1/message",
            "common/v1/message",
            "compute/v1/config",
            "compute/v1/provider",
            "compute/v1/scaler",
            "deployment/v1/message",
            "enums/v1/activity",
            "enums/v1/common",
            "enums/v1/deployment",
            "enums/v1/event_type",
            "enums/v1/failed_cause",
            "enums/v1/nexus",
            "enums/v1/reset",
            "enums/v1/task_queue",
            "enums/v1/update",
            "enums/v1/workflow",
            "failure/v1/message",
            "history/v1/message",
            "sdk/v1/task_complete_metadata",
            "sdk/v1/user_metadata",
            "taskqueue/v1/message",
            "update/v1/message",
            "workflow/v1/message",
        )
    ),
)


def _resource_bytes(package: str, name: str) -> bytes:
    if package == "protobuf":
        # google is a namespace package; use the owning distribution to locate
        # these fixed files without importing it or a Temporal execution module.
        from importlib.metadata import distribution

        path = Path(str(distribution("protobuf").locate_file(name)))
    else:
        spec = find_spec(package)
        roots = list(spec.submodule_search_locations or ()) if spec is not None else []
        if len(roots) != 1:
            raise ValueError("Native History verifier resources unavailable")
        path = Path(roots[0]).joinpath(name)
    if path.is_symlink() or not path.is_file():
        raise ValueError("Native History verifier resources unavailable")
    with path.open("rb") as source:
        raw = source.read(1048577)
    if not raw or len(raw) > 1048576:
        raise ValueError("Native History verifier resources unavailable")
    return raw


def _resource_checksum(profile: bytes, resources: tuple[tuple[str, str], ...]) -> str:
    digest = hashlib.sha256(profile)
    try:
        for package, name in sorted(resources):
            label = (package + "/" + name).encode("ascii")
            raw = _resource_bytes(package, name)
            digest.update(len(label).to_bytes(4, "big") + label)
            digest.update(len(raw).to_bytes(8, "big") + hashlib.sha256(raw).digest())
        for dependency in ("temporalio", "protobuf", "pydantic"):
            label = (dependency + "=" + version(dependency)).encode("utf-8")
            digest.update(len(label).to_bytes(4, "big") + label)
    except (ImportError, OSError, ValueError) as error:
        raise ValueError("Native History verifier resources unavailable") from error
    return digest.hexdigest()


def history_boundary_verifier_checksum() -> str:
    """Recompute the raw observer pin without importing its execution module."""
    return _resource_checksum(
        b"gridcrew.native.history.boundary.verifier.v1\0",
        _BOUNDARY_RESOURCES + _HISTORY_PROTOBUF_RESOURCES,
    )


def descendant_history_verifier_checksum() -> str:
    """Recompute the collector pin using the same independent resource reader."""
    return _resource_checksum(
        b"gridcrew.native.history.descendants.verifier.v1\0", _DESCENDANT_RESOURCES
    )


class NativeHistoryBoundaryObservation(FrozenContract):
    profile: Literal["gridcrew.native_history_boundary.v1"] = "gridcrew.native_history_boundary.v1"
    # None means the complete original sequence could not be independently hashed.
    history_checksum: Checksum | None
    event_count: Count
    history_bytes: Count | None
    observed_event_count: Count
    verifier_checksum: Checksum | None
    # Complete traversal is distinct from explaining each field's data provenance.
    walk_complete: bool
    field_count: Count
    payload_count: Count
    coverage_checksum: Checksum
    violation_codes: tuple[LogicalKey, ...] = Field(default=(), max_length=32)
    unverified_codes: tuple[LogicalKey, ...] = Field(min_length=1, max_length=32)

    @model_validator(mode="after")
    def consistent_observation(self) -> Self:
        if self.observed_event_count > self.event_count:
            raise ValueError("Observed native event count exceeds the original sequence")
        if (self.history_checksum is None) != (self.history_bytes is None):
            raise ValueError("A complete native digest and byte count belong together")
        if self.walk_complete and (
            self.history_checksum is None
            or self.verifier_checksum is None
            or self.observed_event_count != self.event_count
        ):
            raise ValueError("Complete traversal requires the complete original sequence")
        for codes in (self.violation_codes, self.unverified_codes):
            if tuple(sorted(set(codes))) != codes:
                raise ValueError("Native observation codes must be unique and ordered")
        if not {"content_source_graph_unbound", "semantic_scope_unverified"} <= set(
            self.unverified_codes
        ):
            raise ValueError("Raw History observation cannot establish complete privacy")
        return self


class NativeHistoryDescendantRun(FrozenContract):
    namespace: NativeReference
    workflow_id: NativeReference
    run_id: NativeReference
    parent_workflow_id: NativeReference
    parent_run_id: NativeReference
    initiated_event_id: Annotated[int, Field(strict=True, ge=1)]
    previous_run_id: NativeReference | None
    status: Literal[
        "completed", "failed", "canceled", "terminated", "timed_out", "continued_as_new"
    ]
    observation: NativeHistoryBoundaryObservation


class NativeHistoryDescendantSources(FrozenContract):
    parent_history_checksum: Checksum
    verifier_checksum: Checksum
    expected_children_checksum: Checksum
    expected_child_count: Count
    runs: tuple[NativeHistoryDescendantRun, ...] = Field(default=(), max_length=32)
    unverified_codes: tuple[LogicalKey, ...] = Field(default=(), max_length=32)
