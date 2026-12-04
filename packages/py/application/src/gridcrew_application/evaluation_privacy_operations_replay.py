"""Replay the complete sealed M1/SDK ledger; never infer zero from submitted rows."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Any, Literal
from uuid import UUID, uuid5

from gridcrew_contracts.assembly import AssetScopeContract
from gridcrew_contracts.evaluation_contents import EvaluationCaseContentSources
from gridcrew_contracts.evaluation_delivery_authorizations import (
    HistoricalDeliveryAuthorizationInventory,
)
from gridcrew_contracts.evaluation_privacy_runtime import (
    RuntimeArchiveReference,
    RuntimePrivacyBinding,
)
from gridcrew_contracts.evaluation_privacy_witness import (
    PrivacyCaseBinding,
    PrivacyObjectAllocation,
    PrivacyObjectWindow,
    PrivacyOriginalAccess,
    PrivacyReadArchiveWindow,
    PrivateRuntimeObjectAuthority,
)
from gridcrew_contracts.model_authorizations import (
    ModelAuthorizationEnvelope,
    ObservedAuthorizationInputs,
)
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application import ArtifactService, AuthorizationSubject, InvalidMutation
from gridcrew_application.evaluation_privacy_activity_authorizations import (
    ActivityAuthorizationPrefix,
    activity_authorization_prefixes,
    approval_metadata_tasks,
    native_activity_checksum,
    private_read_actor,
)
from gridcrew_application.evaluation_privacy_private_objects import (
    PRIVATE_KINDS,
    known_case_evidence,
)
from gridcrew_application.evaluation_privacy_witness import privacy_witness_verifier_checksum
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _uuid(value: Any) -> UUID | None:
    try:
        return UUID(str(value)) if value is not None else None
    except (ValueError, TypeError, AttributeError):
        raise InvalidMutation("Native operation identity is malformed") from None


def _envelope(value: Any) -> ModelAuthorizationEnvelope | None:
    if value is None:
        return None
    document = json.loads(value) if isinstance(value, bytes) else _thaw(value)
    checks = document.get("checks") if isinstance(document, dict) else None
    contract = (
        ObservedAuthorizationInputs
        if isinstance(checks, list) and len(checks) > 2048
        else ModelAuthorizationEnvelope
    )
    return contract.model_validate(document)


def _thaw(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _thaw(child) for key, child in value.items()}
    if isinstance(value, (list, tuple)):
        return [_thaw(child) for child in value]
    return value


def _freeze(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType({key: _freeze(child) for key, child in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(child) for child in value)
    return value


def _fixed_bucket_health_probe(
    start: Any, end: Any, inventories: dict[str, list[Any]], stream_events: Sequence[Any]
) -> bool:
    """Retain an objectless SDK liveness check without inventing a business Task.

    The actual parent/epoch and complete SDK pairs are verified independently.
    Only a successful empty HEAD of the exact independently inventoried bucket
    qualifies; object reads, lists, writes and failed/unknown calls do not.
    """
    if end is None or stream_events:
        return False
    owner = (start.producer_instance_id, start.epoch_id)
    if owner != (end.producer_instance_id, end.epoch_id):
        return False
    empty = _digest(b"")
    for event in (start, end):
        p = event.payload
        if (
            event.purpose != "business"
            or p.get("phase") != "business"
            or p.get("operation") != "head_bucket"
            or any(
                p.get(key) is not None
                for key in (
                    "task_id",
                    "namespace",
                    "workflow_id",
                    "run_id",
                    "activity_id",
                    "activity_attempt",
                    "m1_operation_id",
                    "activity_authorization_checksum",
                    "activity_authorization_position",
                )
            )
        ):
            return False
    p, q = start.payload, end.payload
    if (
        p.get("physical_operation_id") != q.get("physical_operation_id")
        or start.raw != b""
        or end.raw != b""
        or type(p.get("request_body_size")) is not int
        or p["request_body_size"] != 0
        or p.get("request_body_sha256") != empty
        or q.get("outcome") != "response"
        or q.get("error_type") is not None
    ):
        return False
    buckets = []
    for phase in ("opening", "closing"):
        pages = inventories[phase]
        values = {event.payload.get("bucket") for event in pages}
        if not pages or len(values) != 1 or None in values:
            return False
        buckets.append(next(iter(values)))
    if not isinstance(buckets[0], str) or buckets[0] != buckets[1]:
        return False
    from gridcrew_contracts.json_values import decode_json

    try:
        request = decode_json(str(p.get("request_json")).encode(), max_bytes=4096)
        response = decode_json(str(q.get("response_json")).encode(), max_bytes=16384)
        if request != {"Bucket": buckets[0]} or not isinstance(response, dict):
            return False
        if set(response) - {"ResponseMetadata", "BucketRegion", "AccessPointAlias"}:
            return False
        metadata = response.get("ResponseMetadata")
        return (
            isinstance(metadata, dict)
            and not set(metadata)
            - {"RequestId", "HostId", "HTTPStatusCode", "HTTPHeaders", "RetryAttempts"}
            and type(metadata.get("HTTPStatusCode")) is int
            and metadata["HTTPStatusCode"] == 200
        )
    except (ValueError, TypeError):
        return False


@dataclass(frozen=True, slots=True)
class OperationLedger:
    """Pure finite indices over one original sealed window; no authorization grant."""

    runtime: RuntimePrivacyBinding
    events: Sequence[Any]
    snapshot: Any
    all_task_ids: frozenset[UUID]
    environment: str
    starts: Mapping[UUID, Any]
    ends: Mapping[UUID, Any]
    sdk_starts: Mapping[UUID, Any]
    sdk_ends: Mapping[UUID, Any]
    fences: Mapping[UUID, Mapping[str, Any]]
    streams: Mapping[UUID, tuple[Any, ...]]
    auths: Mapping[str, bytes]
    activity_prefixes: Mapping[UUID, ActivityAuthorizationPrefix]
    physical: Mapping[str, frozenset[str]]
    inventory_refs: tuple[Any, ...]
    closing_objects: Mapping[str, Any]
    sdk_by_m1: Mapping[UUID, tuple[Any, ...]]
    starts_by_task: Mapping[UUID | None, Mapping[UUID, Any]]
    sdk_by_task: Mapping[UUID | None, Mapping[UUID, Any]]
    sdk_by_key: Mapping[str, tuple[tuple[UUID, Any], ...]]
    violations: tuple[str, ...]
    gaps: tuple[str, ...]
    registration_checksum: str | None = None

    def case_archives(self, task_id: UUID) -> tuple[RuntimeArchiveReference, ...]:
        """Keep all original index roots and the body pages for this task's operations."""
        manifest = self.snapshot.manifest
        pages = dict.fromkeys(
            (manifest.opening, manifest.closing, *manifest.indexes, *self.inventory_refs)
        )
        for starts, ends in ((self.starts_by_task, self.ends), (self.sdk_by_task, self.sdk_ends)):
            for identity, start in starts.get(task_id, {}).items():
                pages.update(dict.fromkeys(start.archives))
                if (end := ends.get(identity)) is not None:
                    pages.update(dict.fromkeys(end.archives))
        return tuple(pages)


def _approval_service_reads(
    runtime: RuntimePrivacyBinding,
    finals: Sequence[Any],
    prefixes: Mapping[UUID, ActivityAuthorizationPrefix],
    starts: Mapping[UUID, Any],
    ends: Mapping[UUID, Any],
    sdk_starts: Mapping[UUID, Any],
) -> dict[UUID, UUID]:
    """Recover a read only from its original download or its bounded IAM decisions."""
    approved: dict[UUID, UUID] = {}
    workers = set()
    for identity, proof in prefixes.items():
        if proof.approval_task_id is None:
            continue
        read = sdk_starts[identity]
        workers.add((read.producer_instance_id, read.epoch_id))
        parent_value = read.payload.get("m1_operation_id")
        if parent_value is None:
            continue
        parent = _uuid(parent_value)
        if parent is None or parent not in starts or parent not in ends:
            raise InvalidMutation("Approval file read lacks its referenced download")
        opened, closed = starts[parent], ends[parent]
        if (
            any(
                (e.producer_instance_id, e.epoch_id) != (read.producer_instance_id, read.epoch_id)
                or e.purpose != "business"
                or e.payload.get("phase") != "business"
                or e.payload.get("operation") != "artifact_download"
                or e.payload.get("tenant_id") != str(runtime.scope.tenant_id)
                or e.payload.get("task_id") not in (None, str(proof.approval_task_id))
                for e in (opened, closed)
            )
            or not opened.sequence < read.sequence < closed.sequence
            or approved.setdefault(parent, proof.approval_task_id) != proof.approval_task_id
        ):
            raise InvalidMutation("Approval file read conflicts with its original download")
    metadata = {}
    actions = {"artifact_read": "artifact:read", "evidence_read": "evidence:read"}
    for identity, opened in starts.items():
        data = opened.payload
        end = ends.get(identity)
        producer = opened.producer_instance_id, opened.epoch_id
        if (
            producer not in workers
            or end is None
            or data.get("operation") not in actions
            or data.get("task_id") is not None
            or data.get("http_exchange_id") is not None
        ):
            continue
        keys = (
            "operation_id",
            "operation",
            "tenant_id",
            "actor_id",
            "resource_id",
            "phase",
            "task_id",
            "namespace",
            "workflow_id",
            "run_id",
            "activity_id",
            "activity_attempt",
        )
        if (
            producer != (end.producer_instance_id, end.epoch_id)
            or end.sequence <= opened.sequence
            or opened.purpose != "business"
            or end.purpose != "business"
            or data.get("phase") != "business"
            or data.get("tenant_id") != str(runtime.scope.tenant_id)
            or any(data.get(k) != end.payload.get(k) for k in keys)
            or any(
                data.get(k) is not None
                for k in ("namespace", "workflow_id", "run_id", "activity_id", "activity_attempt")
            )
            or end.payload.get("unavailable_codes") not in ((), [])
        ):
            continue
        envelope = _envelope(end.payload.get("original_authorization"))
        resource = _uuid(data.get("resource_id"))
        if (
            envelope is not None
            and resource is not None
            and any(
                c.origin == "iam"
                and c.action == actions[data["operation"]]
                and c.resource_id == resource
                and c.tenant_id == runtime.scope.tenant_id
                and c.organization_id == runtime.scope.organization_id
                and c.workspace_id == runtime.scope.workspace_id
                and str(envelope.snapshots[c.snapshot_checksum].actor.principal_id)
                == data.get("actor_id")
                for c in envelope.checks
            )
        ):
            metadata[identity] = opened, end, envelope
    approved.update(approval_metadata_tasks(finals, sdk_starts, prefixes, metadata))
    return approved


def build_operation_ledger(
    events: Sequence[Any],
    snapshot: Any,
    runtime: RuntimePrivacyBinding,
    all_task_ids: frozenset[UUID],
    environment: str,
    record: EvaluationRunReadRecord | None = None,
) -> OperationLedger:
    """Inventory every operation before selecting a case, retaining global gaps."""
    if snapshot.binding != runtime:
        raise InvalidMutation("Operation ledger belongs to another runtime window")
    violations: set[str] = set()
    gaps: set[str] = set()
    starts: dict[UUID, Any] = {}
    ends: dict[UUID, Any] = {}
    sdk_starts: dict[UUID, Any] = {}
    sdk_ends: dict[UUID, Any] = {}
    fences: dict[UUID, dict[str, Any]] = {}
    streams: dict[UUID, list[Any]] = {}
    auths: dict[str, bytes] = {}
    activity_finals = []
    pending_starts = []
    inventories: dict[str, list[Any]] = {"opening": [], "closing": []}
    for event in events:
        kind = event.kind
        if kind not in {
            "activity_authorization",
            "runtime_native_task_start",
            "m1_operation_start",
            "m1_operation_end",
            "m1_source_fence",
            "object_sdk_start",
            "object_sdk_end",
            "physical_inventory_page",
            "physical_inventory_object",
        } and not kind.startswith("object_stream"):
            continue
        event = replace(event, payload=_freeze(event.payload))
        p = event.payload
        if kind == "activity_authorization" and p.get("phase") == "activity_finally":
            activity_finals.append(event)
        elif kind == "runtime_native_task_start":
            pending_starts.append(event)
        if kind == "activity_authorization" and p.get("authorization_checksum"):
            digest = str(p["authorization_checksum"])
            if _digest(event.raw) != digest:
                violations.add("native_activity_authorization_bytes_differ")
            else:
                _envelope(event.raw)
                auths[digest] = event.raw
        if kind in {"m1_operation_start", "m1_operation_end"}:
            identity = _uuid(p.get("operation_id"))
            if identity is None:
                gaps.add("native_m1_identity_unavailable")
                continue
            target = starts if kind.endswith("start") else ends
            if identity in target:
                violations.add("duplicate_native_m1_operation")
            target[identity] = event
        elif kind == "m1_source_fence":
            identity = _uuid(p.get("m1_operation_id"))
            if identity is None:
                gaps.add("native_source_fence_owner_unavailable")
                continue
            label = str(p.get("label"))
            if label in fences.setdefault(identity, {}):
                violations.add("duplicate_m1_source_fence")
            fences[identity][label] = event
        elif kind in {"object_sdk_start", "object_sdk_end"}:
            identity = _uuid(p.get("physical_operation_id"))
            if identity is None:
                gaps.add("native_sdk_identity_unavailable")
                continue
            target = sdk_starts if kind.endswith("start") else sdk_ends
            if identity in target:
                violations.add("duplicate_native_sdk_operation")
            target[identity] = event
        elif kind.startswith("object_stream"):
            identity = _uuid(p.get("physical_operation_id"))
            if identity is None:
                gaps.add("native_sdk_stream_identity_unavailable")
                continue
            streams.setdefault(identity, []).append(event)
            if kind in {"object_stream_error", "object_stream_gap"}:
                gaps.add("native_object_stream_incomplete")
        elif kind == "physical_inventory_page":
            phase = p.get("inventory_phase")
            if phase not in inventories:
                gaps.add("physical_inventory_barrier_phase_unavailable")
            else:
                inventories[phase].append(event)
    if starts.keys() != ends.keys():
        gaps.add("native_m1_start_end_inventory_differs")
    if sdk_starts.keys() != sdk_ends.keys():
        gaps.add("native_sdk_start_end_inventory_differs")
    inventory_refs = []
    physical: dict[str, set[str]] = {}
    for phase, pages in inventories.items():
        keys: set[str] = set()
        prior = 0
        prefix = None
        for event in pages:
            p = event.payload
            if p.get("page_number") != prior + 1 or (prior and prefix != p.get("prefix")):
                violations.add("physical_inventory_native_cursor_differs")
            prior += 1
            prefix = p.get("prefix")
            current = p.get("keys")
            if not isinstance(current, (list, tuple)) or any(
                not isinstance(k, str) for k in current
            ):
                gaps.add("physical_inventory_original_keys_unavailable")
                continue
            if any(k in keys for k in current):
                violations.add("physical_inventory_native_key_duplicated")
            if (
                not isinstance(prefix, str)
                or not prefix.startswith(f"{environment}/tenants/{runtime.scope.tenant_id}/")
                or any(not k.startswith(prefix) for k in current)
            ):
                violations.add("physical_inventory_exact_prefix_differs")
            keys.update(current)
            inventory_refs.extend(event.archives)
        if not pages or pages[-1].payload.get("is_truncated") is not False:
            gaps.add("physical_inventory_complete_native_pages_unavailable")
        physical[phase] = keys
    closing_objects = {}
    for event in events:
        if (
            event.kind == "physical_inventory_object"
            and event.payload.get("inventory_phase") == "closing"
        ):
            event = replace(event, payload=_freeze(event.payload))
            key = event.payload.get("key")
            if not isinstance(key, str) or key in closing_objects:
                violations.add("physical_closing_object_identity_differs")
                continue
            if event.payload.get("size_bytes") != len(event.raw) or event.payload.get(
                "sha256"
            ) != _digest(event.raw):
                violations.add("physical_closing_object_bytes_differ")
            closing_objects[key] = event
    # Preserve the full SDK ledger, including unowned operations. Associate
    # each physical request once instead of rescanning all requests per M1 row.
    sdk_by_m1: dict[UUID, list[Any]] = {}
    for event in sdk_starts.values():
        parent = _uuid(event.payload.get("m1_operation_id"))
        if parent is not None:
            sdk_by_m1.setdefault(parent, []).append(event)
    starts_by_task: dict[UUID | None, dict[UUID, Any]] = {}
    sdk_by_task: dict[UUID | None, dict[UUID, Any]] = {}
    sdk_by_key: dict[str, list[tuple[UUID, Any]]] = {}
    all_written: set[str] = set()
    prefixes = activity_authorization_prefixes(
        activity_finals,
        sdk_starts,
        runtime.scope.tenant_id,
        all_task_ids,
        pending_starts=pending_starts,
        run_id=runtime.run_id,
    )
    approval_tasks = _approval_service_reads(
        runtime, activity_finals, prefixes, starts, ends, sdk_starts
    )
    for identity, event in starts.items():
        task = approval_tasks.get(identity) or _uuid(event.payload.get("task_id"))
        starts_by_task.setdefault(task, {})[identity] = event
    for identity, event in sdk_starts.items():
        task = _uuid(event.payload.get("task_id"))
        if task is None and identity in prefixes:
            task = prefixes[identity].approval_task_id
        sdk_by_task.setdefault(task, {})[identity] = event
        request = json.loads(str(event.payload.get("request_json")))
        key = request.get("Key")
        if isinstance(key, str):
            sdk_by_key.setdefault(key, []).append((identity, event))
            if event.payload.get("operation") in {"put_object", "copy_object"}:
                all_written.add(key)
    if physical["closing"] - physical["opening"] - all_written:
        violations.add("physical_object_outside_native_allocation_inventory")
    ledger = OperationLedger(
        runtime,
        events,
        snapshot,
        all_task_ids,
        environment,
        MappingProxyType(starts),
        MappingProxyType(ends),
        MappingProxyType(sdk_starts),
        MappingProxyType(sdk_ends),
        MappingProxyType({k: MappingProxyType(v) for k, v in fences.items()}),
        MappingProxyType({k: tuple(v) for k, v in streams.items()}),
        MappingProxyType(auths),
        MappingProxyType(prefixes),
        MappingProxyType({k: frozenset(v) for k, v in physical.items()}),
        tuple(inventory_refs),
        MappingProxyType(closing_objects),
        MappingProxyType({k: tuple(v) for k, v in sdk_by_m1.items()}),
        MappingProxyType({k: MappingProxyType(v) for k, v in starts_by_task.items()}),
        MappingProxyType({k: MappingProxyType(v) for k, v in sdk_by_task.items()}),
        MappingProxyType({k: tuple(v) for k, v in sdk_by_key.items()}),
        tuple(sorted(violations)),
        tuple(sorted(gaps)),
    )
    from gridcrew_application.evaluation_privacy_registration import registration_operations

    registration, registered_sdk, checksum = registration_operations(
        ledger, record, inventories, gaps
    )
    if starts_by_task.get(None, {}).keys() - registration:
        gaps.add("business_operation_original_task_unavailable")
    for identity, event in sdk_by_task.get(None, {}).items():
        if identity not in registered_sdk and not _fixed_bucket_health_probe(
            event, sdk_ends.get(identity), inventories, streams.get(identity, ())
        ):
            gaps.add("business_operation_original_task_unavailable")
    for owner in starts_by_task.keys() | sdk_by_task.keys():
        if owner is not None and owner not in all_task_ids:
            gaps.add("business_operation_original_task_unavailable")
    if any(event.purpose != "business" for event in starts.values()) or any(
        event.purpose != "business" for event in sdk_starts.values()
    ):
        gaps.add("business_ledger_contains_unexpected_proof_phase")
    return replace(ledger, registration_checksum=checksum, gaps=tuple(sorted(gaps)))


def _read_original_stream(
    events: Sequence[Any],
    response: Any,
    violations: set[str],
    gaps: set[str],
    *,
    before_sequence: int | None = None,
) -> bytes:
    """Reconstruct the native GET body, including an explicit close when the caller made one."""
    chunks: list[bytes] = []
    offset, previous = 0, response.sequence
    eof = closed = False
    for event in events:
        p = event.payload
        if (
            (event.producer_instance_id, event.epoch_id)
            != (response.producer_instance_id, response.epoch_id)
            or event.purpose != response.purpose
            or event.sequence <= previous
            or (before_sequence is not None and event.sequence >= before_sequence)
            or closed
        ):
            violations.add("physical_read_original_stream_binding_differs")
        previous = event.sequence
        if event.kind == "object_stream_close":
            closed = True
            if (
                p.get("offset") != offset
                or p.get("expected_size") != offset
                or p.get("eof") is not eof
            ):
                gaps.add("physical_read_close_original_differs")
        elif event.kind == "object_stream":
            if (
                p.get("start_offset") != offset
                or p.get("end_offset") != offset + len(event.raw)
                or p.get("sha256") != _digest(event.raw)
                or (eof and event.raw)
            ):
                violations.add("physical_read_original_bytes_differ")
            offset += len(event.raw)
            chunks.append(event.raw)
            eof = p.get("eof") is True
        else:
            gaps.add("native_object_stream_incomplete")
    if not chunks or not eof:
        gaps.add("physical_read_actual_eof_unavailable")
    return b"".join(chunks)


def _original_access(
    identity: UUID,
    event: Any,
    end: Any,
    scope: AssetScopeContract,
    owner_task_id: UUID | None,
    related: Sequence[Any],
    fences: Mapping[str, Any],
    violations: set[str],
    gaps: set[str],
) -> PrivacyOriginalAccess | None:
    p = event.payload
    q = end.payload
    for field in (
        "http_exchange_id",
        "actor_id",
        "tenant_id",
        "resource_id",
        "operation",
        "task_id",
        "workflow_id",
        "run_id",
        "activity_id",
        "activity_attempt",
        "phase",
    ):
        if p.get(field) != q.get(field):
            violations.add("native_m1_start_end_binding_differs")
    operation = p.get("operation")
    if operation not in {
        "artifact_read",
        "artifact_download",
        "evidence_read",
        "artifact_create",
        "artifact_upload",
        "evidence_create",
    }:
        gaps.add("native_m1_operation_kind_unavailable")
        return None
    result = json.loads(end.raw) if end.raw and operation != "artifact_download" else {}
    resource = _uuid(p.get("resource_id")) or _uuid(
        result.get("id") if isinstance(result, dict) else None
    )
    if (
        resource is None
        and operation in {"artifact_create", "evidence_create"}
        and q.get("outcome") == "refused_or_failed"
    ):
        # No target was created. This is the server's operation identity;
        # original IAM replay still requires the actual create resource None.
        resource = identity
    if resource is None:
        gaps.add("native_m1_resource_unavailable")
        return None
    key_checksums: list[str] = []
    for row in related:
        request = json.loads(str(row.payload.get("request_json")))
        if isinstance(request.get("Key"), str):
            key_checksums.append(_digest(request["Key"].encode()))
    before = fences.get("before_object_read")
    after = fences.get("after_object_read")
    stamp = _digest(end.raw)
    if operation == "artifact_download":
        if before is None or after is None:
            gaps.add("native_download_metadata_fences_unavailable")
        before_stamp = _digest(before.raw) if before else stamp
        after_stamp = _digest(after.raw) if after else None
    else:
        before_stamp = after_stamp = stamp  # single metadata operation, no physical read boundary
    if q.get("unavailable_codes"):
        gaps.add("native_m1_original_authorization_incomplete")
    return PrivacyOriginalAccess(
        operation_id=identity,
        actor_id=UUID(str(p["actor_id"])),
        scope=scope,
        owner_task_id=owner_task_id,
        phase=p.get("phase", "business"),
        operation=operation,
        resource_id=resource,
        source_checksum=stamp,
        object_key_checksums=tuple(sorted(set(key_checksums))),
        outcome="completed"
        if q.get("outcome") == "completed"
        else "refused"
        if q.get("outcome") == "refused_or_failed"
        else "unknown",
        before_source_checksum=before_stamp,
        after_source_checksum=after_stamp,
        native_operation_source=end.archives[0],
        original_authorization=_envelope(q.get("original_authorization")),
    )


async def compile_operation_windows(
    subject: AuthorizationSubject,
    binding: PrivacyCaseBinding,
    events: Sequence[Any],
    snapshot: Any,
    artifacts: ArtifactService,
    contents: EvaluationCaseContentSources,
    *,
    all_task_ids: frozenset[UUID],
    environment: str,
    ledger: OperationLedger | None = None,
    delivery_authorizations: HistoricalDeliveryAuthorizationInventory | None = None,
) -> tuple[PrivacyObjectWindow, PrivacyReadArchiveWindow]:
    """Every physical request is inventoried, including failed and unowned writes.

    Events are already reconstructed from server-selected, current-authorized M1
    pages. The actual parent seals and all 180 native chains are independently
    required by the reader/Worker guard, rather than by this decoder's inputs.
    """
    ledger = ledger or build_operation_ledger(
        events, snapshot, binding.runtime, all_task_ids, environment
    )
    if (
        ledger.events is not events
        or ledger.snapshot is not snapshot
        or ledger.runtime != binding.runtime
        or ledger.all_task_ids != all_task_ids
        or ledger.environment != environment
        or binding.task_id not in all_task_ids
    ):
        raise InvalidMutation("Operation ledger cannot cross its original source window")
    violations, gaps = set(ledger.violations), set(ledger.gaps)
    starts, ends = ledger.starts_by_task.get(binding.task_id, {}), ledger.ends
    sdk_starts, sdk_ends = ledger.sdk_by_task.get(binding.task_id, {}), ledger.sdk_ends
    fences, streams, auths = ledger.fences, ledger.streams, ledger.auths
    physical, inventory_refs = ledger.physical, ledger.inventory_refs
    closing_objects, sdk_by_m1 = ledger.closing_objects, ledger.sdk_by_m1
    sdk_by_key = ledger.sdk_by_key
    # Current exact original private Evidence is selected from typed original
    # case references, not from metadata written by a requester or log line.
    private_by_key: dict[str, Any] = {}
    for identity, digest in known_case_evidence(contents, binding, delivery_authorizations).items():
        evidence = await artifacts.get_evidence(subject, identity)
        if evidence.checksum != digest:
            raise InvalidMutation("Private original case Evidence changed")
        if evidence.source_kind not in PRIVATE_KINDS:
            continue
        meta = evidence.verification_details
        key = meta.get("object_key")
        if key is None and evidence.source_kind == "model_send_authorization_v1":
            key = (
                f"{environment}/tenants/{binding.runtime.scope.tenant_id}/model-authorizations/"
                f"{meta.get('call_id')}/{meta.get('attempt')}/{meta.get('fence')}/"
                f"{meta.get('body_checksum')}.bin"
            )
        if isinstance(key, str):
            if key in private_by_key and private_by_key[key] != evidence:
                raise InvalidMutation("Competing original private object authorities")
            private_by_key[key] = evidence
    operations = []
    allocations = []
    case_physical_keys = set()
    for identity, event in starts.items():
        end = ends.get(identity)
        if end is None:
            continue
        original_access = _original_access(
            identity,
            event,
            end,
            binding.runtime.scope,
            binding.task_id,
            sdk_by_m1.get(identity, ()),
            fences.get(identity, {}),
            violations,
            gaps,
        )
        if original_access is not None:
            operations.append(original_access)
    opmap = {row.operation_id: row for row in operations}
    for identity, event in sdk_starts.items():
        p = event.payload
        end = sdk_ends.get(identity)
        if end is None:
            continue
        request = json.loads(str(p.get("request_json")))
        operation = p.get("operation")
        key = request.get("Key")
        if not isinstance(key, str):
            if operation not in {"head_bucket", "create_bucket", "list_objects_v2"}:
                gaps.add("physical_native_object_key_unavailable")
            continue
        if not key.startswith(f"{environment}/tenants/{binding.runtime.scope.tenant_id}/"):
            violations.add("physical_operation_tenant_prefix_differs")
        m1 = _uuid(p.get("m1_operation_id"))
        original = opmap.get(m1) if m1 else None
        prefix = ledger.activity_prefixes.get(identity) if original is None else None
        activity_checksum = (
            prefix.native_activity_checksum if prefix else native_activity_checksum(event)
        )
        envelope = (
            original.original_authorization
            if original
            else prefix.envelope
            if prefix is not None
            else _envelope(auths.get(str(p.get("activity_authorization_checksum"))))
        )
        # The sealed Activity already contains the complete ordered original.
        # Keeping only its verified position avoids copying a growing IAM history per object.
        inline = None if prefix is not None else envelope
        if operation in {"get_object", "head_object"}:
            read_raw = b""
            if operation == "get_object":
                read_raw = _read_original_stream(streams.get(identity, ()), end, violations, gaps)
            if original is None:
                read_evidence = private_by_key.get(key)
                if read_evidence is None or envelope is None:
                    gaps.add("private_object_read_authority_unavailable")
                    continue
                actor, readback_id = private_read_actor(
                    event,
                    end,
                    prefix,
                    envelope,
                    binding.runtime.scope,
                    read_evidence.id,
                    key,
                    activity_checksum,
                    sdk_by_key.get(key, ()),
                    sdk_ends,
                )
                if actor is None:
                    if "private_evidence_read" in p or "private_evidence_read" in end.payload:
                        violations.add("private_read_native_authorization_differs")
                    else:
                        gaps.add("private_read_original_actor_unavailable")
                    continue
                authority = PrivateRuntimeObjectAuthority(
                    evidence_id=read_evidence.id,
                    evidence_checksum=read_evidence.checksum,
                    source_kind=read_evidence.source_kind,
                    source=read_evidence.source,
                    actor_id=read_evidence.actor_id,
                    object_key=key,
                    metadata_json=json.dumps(read_evidence.verification_details, sort_keys=True),
                    original_authorization=inline,
                    activity_authorization_position=prefix.position if prefix else None,
                )
                metadata_stamp = payload_checksum(read_evidence.verification_details)
                response = json.loads(str(end.payload.get("response_json")))
                completed = (
                    end.payload.get("outcome") == "response"
                    and response.get("ResponseMetadata", {}).get("HTTPStatusCode") == 200
                )
                operations.append(
                    PrivacyOriginalAccess(
                        operation_id=identity,
                        actor_id=actor,
                        scope=binding.runtime.scope,
                        owner_task_id=binding.task_id,
                        phase="business",
                        operation="private_runtime_read",
                        resource_id=read_evidence.id,
                        source_checksum=_digest(read_raw)
                        if operation == "get_object"
                        else payload_checksum(response),
                        object_key_checksums=(_digest(key.encode()),),
                        outcome="completed" if completed else "unknown",
                        before_source_checksum=metadata_stamp,
                        after_source_checksum=metadata_stamp,
                        native_operation_source=event.archives[0],
                        original_authorization=inline,
                        private_authority=authority,
                        private_method=operation,
                        private_readback_operation_id=readback_id,
                        native_activity_checksum=activity_checksum,
                        read_body_checksum=_digest(read_raw) if operation == "get_object" else None,
                        read_body_bytes=len(read_raw) if operation == "get_object" else None,
                    )
                )
            continue
        if operation == "delete_object":
            continue  # retained physical inventory still reconciles below
        if operation not in {"put_object", "copy_object"}:
            gaps.add("physical_object_operation_unsupported")
            continue
        raw = event.raw
        if len(raw) != p.get("request_body_size") or _digest(raw) != p.get("request_body_sha256"):
            violations.add("physical_write_original_body_differs")
        if operation == "copy_object":
            from urllib.parse import unquote

            source_key: str | None
            copy_source = request.get("CopySource")
            if isinstance(copy_source, str):
                source_key = (
                    unquote(copy_source)
                    .removeprefix(str(request.get("Bucket")) + "/")
                    .removeprefix("/")
                )
            elif isinstance(copy_source, dict):
                source_key = copy_source.get("Key")
            else:
                source_key = None
            prior_writes = [
                candidate
                for _, candidate in (
                    sdk_by_key.get(source_key, ()) if source_key is not None else ()
                )
                if candidate.sequence < event.sequence
                and candidate.payload.get("operation") == "put_object"
                and json.loads(str(candidate.payload.get("request_json"))).get("Key") == source_key
                and _uuid(candidate.payload.get("m1_operation_id")) == m1
            ]
            if not prior_writes:
                gaps.add("native_copy_original_source_bytes_unavailable")
            else:
                prior_writes.sort(key=lambda candidate: candidate.sequence)
                source = prior_writes[-1]
                source_id = _uuid(source.payload.get("physical_operation_id"))
                source_end = sdk_ends.get(source_id) if source_id is not None else None
                if source_end is None or source_end.payload.get("outcome") != "response":
                    gaps.add("native_copy_original_source_outcome_unavailable")
                else:
                    raw = source.raw
        write_authority: PrivateRuntimeObjectAuthority | None = None
        write_evidence = private_by_key.get(key)
        purpose: Literal["artifact_upload", "model_input", "model_output", "decision"]
        if original is not None:
            actor = original.actor_id
            resource = original.resource_id
            purpose = "artifact_upload"
        elif write_evidence is not None and envelope is not None:
            actor = write_evidence.actor_id
            resource = write_evidence.id
            purpose = (
                "model_input"
                if write_evidence.source_kind.startswith("model_input")
                else "model_output"
                if write_evidence.source_kind.startswith("model_")
                else "decision"
            )
            write_authority = PrivateRuntimeObjectAuthority(
                evidence_id=write_evidence.id,
                evidence_checksum=write_evidence.checksum,
                source_kind=write_evidence.source_kind,
                source=write_evidence.source,
                actor_id=write_evidence.actor_id,
                object_key=key,
                metadata_json=json.dumps(write_evidence.verification_details, sort_keys=True),
                original_authorization=inline,
                activity_authorization_position=prefix.position if prefix else None,
            )
        else:
            gaps.add("physical_write_original_authority_unavailable")
            continue
        response = json.loads(str(end.payload.get("response_json")))
        success = end.payload.get("outcome") == "response" and response.get(
            "ResponseMetadata", {}
        ).get("HTTPStatusCode") in {200, 201, 204}
        present = key in physical["closing"]
        observed = closing_objects.get(key)
        if present and observed is None:
            gaps.add("physical_closing_original_object_bytes_unavailable")
        if observed is not None and observed.raw != raw:
            violations.add("physical_closing_original_object_differs_from_write")
        later_deletes = []
        for candidate_id, candidate in sdk_by_key.get(key, ()):
            if (
                candidate.sequence > event.sequence
                and candidate.payload.get("operation") == "delete_object"
                and json.loads(str(candidate.payload.get("request_json"))).get("Key") == key
            ):
                result = sdk_ends.get(candidate_id)
                if result is not None and result.payload.get("outcome") == "response":
                    later_deletes.append(candidate)
        state: Literal["written", "orphan", "failed", "removed"] = (
            "removed"
            if success and not present and later_deletes
            else "written"
            if success and present
            else "orphan"
            if present
            else "failed"
        )
        if state in {"written", "orphan"}:
            case_physical_keys.add(_digest(key.encode()))
        if success and not present and state != "removed":
            violations.add("successful_write_missing_from_physical_closing")
        allocations.append(
            PrivacyObjectAllocation(
                allocation_id=uuid5(identity, "allocation"),
                operation_id=identity,
                m1_operation_id=m1,
                resource_id=resource,
                actor_id=actor,
                scope=binding.runtime.scope,
                owner_task_id=binding.task_id,
                phase="business",
                object_key_checksum=_digest(key.encode()),
                purpose=purpose,
                state=state,
                expected_checksum=_digest(raw),
                observed_checksum=_digest(observed.raw) if observed is not None else None,
                observed_size=len(observed.raw) if observed is not None else None,
                native_operation_source=event.archives[0],
                native_activity_checksum=native_activity_checksum(event),
                original_authorization=inline,
                private_authority=write_authority,
            )
        )
    opening = snapshot.manifest.opening
    closing = snapshot.manifest.closing
    inventory_pages = tuple(dict.fromkeys(inventory_refs))
    shared = dict(
        binding=binding,
        opening=opening,
        closing=closing,
        archives=ledger.case_archives(binding.task_id),
        violations=tuple(sorted(violations)),
        unavailable_codes=tuple(sorted(gaps)),
        native_inventory_archives=(
            inventory_pages if len(inventory_pages) <= 64 else snapshot.manifest.indexes
        ),
        verifier_checksum=privacy_witness_verifier_checksum(),
        registration_source_checksum=ledger.registration_checksum,
    )
    obj = dict(
        **shared,
        native_operation_ids=tuple(
            identity
            for identity, event in sdk_starts.items()
            if _uuid(event.payload.get("task_id")) == binding.task_id
            and event.payload.get("operation") in {"put_object", "copy_object"}
        ),
        physical_object_key_checksums=tuple(sorted(case_physical_keys)),
        allocations=tuple(allocations),
        core_contents_json=contents.model_dump_json(),
        delivery_authorizations_json=delivery_authorizations.model_dump_json()
        if delivery_authorizations is not None
        else None,
    )
    access = dict(
        **shared,
        native_operation_ids=tuple(
            list(starts)
            + [
                identity
                for identity, event in sdk_starts.items()
                if event.payload.get("operation") in {"get_object", "head_object"}
                and _uuid(event.payload.get("m1_operation_id")) not in opmap
            ]
        ),
        operations=tuple(operations),
    )

    def build(schema: Any, values: dict[str, Any]) -> Any:
        body = schema.model_construct(**values).model_dump(mode="json", exclude={"source_checksum"})
        return schema.model_validate({**body, "source_checksum": payload_checksum(body)})

    return build(PrivacyObjectWindow, obj), build(PrivacyReadArchiveWindow, access)
