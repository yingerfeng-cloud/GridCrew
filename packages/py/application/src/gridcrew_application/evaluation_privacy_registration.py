"""Attribute pre-dispatch M1 reads and opening writes to their original Run registration."""

import hashlib
import json
from collections import Counter, defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.evaluation_datasets import (
    EvaluationDatasetSnapshot,
    VerifiedEvaluationFixture,
)
from gridcrew_contracts.evaluation_prior_fault_inputs import (
    CASE_INPUT_PROFILE_V3,
    EvaluationRequestInputV3,
)
from gridcrew_contracts.evaluation_privacy_runtime import RuntimePrivacyBinding
from gridcrew_contracts.evaluation_privacy_witness import PrivacyOriginalAccess
from gridcrew_contracts.evaluation_runs import EvaluationRunReceipt
from gridcrew_domain.assembly import payload_checksum
from pydantic import TypeAdapter

from gridcrew_application.artifacts import (
    ALLOWED_MEDIA_TYPES,
    ArtifactRecord,
    ArtifactUploadRecord,
    EvidenceRecord,
    _final_key_prefix,
    _staging_key,
)
from gridcrew_application.authorization_capture import authorization_evaluator_checksum
from gridcrew_application.evaluation_privacy_operations_replay import (
    OperationLedger,
    _envelope,
    _original_access,
    _read_original_stream,
)
from gridcrew_application.evaluation_privacy_runtime_openings import (
    OPENING_KIND,
    OPENING_SOURCE,
    runtime_opening_evidence_id,
)
from gridcrew_application.evaluation_privacy_witness import _replay
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord
from gridcrew_application.historical_tool_authorization import _snapshots
from gridcrew_application.platform import InvalidMutation

_ARTIFACT = TypeAdapter(ArtifactRecord)
_EVIDENCE = TypeAdapter(EvidenceRecord)
_UPLOAD = TypeAdapter(ArtifactUploadRecord)
_M1_ACTIONS = frozenset(
    {
        "artifact:read",
        "artifact:download",
        "artifact:create",
        "artifact:create_version",
        "evidence:read",
        "evidence:create",
    }
)


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _origin(event: Any) -> tuple[UUID, UUID]:
    return event.producer_instance_id, event.epoch_id


def _inside(event: Any, start: Any, end: Any) -> bool:
    return (
        _origin(event) == _origin(start) == _origin(end)
        and event.purpose == "business"
        and start.sequence < event.sequence < end.sequence
    )


@dataclass
class _Sources:
    record: EvaluationRunReadRecord
    versions: dict[UUID, set[PayloadReference]]
    evidence: dict[UUID, str]
    writes: dict[UUID, tuple[PayloadReference, UUID, int]]
    fixtures: dict[UUID, VerifiedEvaluationFixture]

    def in_scope(self, row: ArtifactRecord | EvidenceRecord) -> bool:
        scope = self.record.snapshot.scope
        return (row.tenant_id, row.organization_id, row.workspace_id) == (
            scope.tenant_id,
            scope.organization_id,
            scope.workspace_id,
        )

    def evidence_matches(self, original: EvidenceRecord, runtime: RuntimePrivacyBinding) -> bool:
        if original.verification_status != "verified":
            return False
        if fixture := self.fixtures.get(original.id):
            details = original.verification_details
            return (
                original.source_kind == "connector_diagnostic_read"
                and original.source == f"connector-source-read:{fixture.source_read_id}"
                and original.checksum == fixture.checksum
                and details.get("source_read_id") == str(fixture.source_read_id)
                and details.get("artifact_id") == str(fixture.artifact.artifact_id)
                and details.get("artifact_version") == fixture.artifact.artifact_version
                and details.get("size_bytes") == fixture.size_bytes
            )
        if original.id in self.evidence:
            return (
                original.source_kind == "user_upload"
                and original.checksum == self.evidence[original.id]
            )
        # This server-issued opening is selected by window, not embedded as an
        # Evidence ID in the Run. Both of its independent source pins are in the Run.
        opening = self.record.snapshot.privacy_opening
        details = original.verification_details
        return bool(
            opening
            and opening.process_roster
            and opening.route_inventory
            and original.id
            == runtime_opening_evidence_id(runtime.scope.tenant_id, runtime.window_id)
            and (original.source_kind, original.source, original.request_id)
            == (OPENING_KIND, OPENING_SOURCE, str(runtime.window_id))
            and original.checksum == payload_checksum(details)
            and details.get("run_id") == str(runtime.run_id)
            and details.get("window_id") == str(runtime.window_id)
            and details.get("plan_checksum") == runtime.source_plan_checksum
            and details.get("snapshot_checksum") == runtime.snapshot_checksum
            and details.get("process_roster") == opening.process_roster.model_dump(mode="json")
            and details.get("route_inventory") == opening.route_inventory.model_dump(mode="json")
        )


def _sources(
    record: EvaluationRunReadRecord, dataset: EvaluationDatasetSnapshot, ends: list[Any]
) -> _Sources:
    snapshot = record.snapshot
    versions: dict[UUID, set[PayloadReference]] = defaultdict(set)
    evidence: dict[UUID, str] = {}
    writes: dict[UUID, tuple[PayloadReference, UUID, int]] = {}
    goals = {str(c.goal_input.artifact_id): c.goal_input for c in snapshot.cases}
    for case in snapshot.cases:
        for pin in (case.goal_input, *case.sources):
            versions[pin.artifact_id].add(pin)
    for fixture in dataset.fixtures:
        pin = fixture.artifact
        versions[pin.artifact_id].add(pin)
    for opening in (snapshot.journal_opening, snapshot.privacy_opening):
        if opening is not None:
            if opening.captured_by != record.receipt.created_by:
                raise InvalidMutation("Registration opening belongs to another requester")
            pin = opening.artifact
            versions[pin.artifact_id].add(pin)
            evidence[opening.upload_evidence_id] = pin.checksum
            writes[pin.artifact_id] = (pin, opening.upload_evidence_id, opening.size_bytes)
    if snapshot.privacy_opening:
        for source in (
            snapshot.privacy_opening.process_roster,
            snapshot.privacy_opening.route_inventory,
        ):
            if source is not None:
                versions[source.artifact.artifact_id].add(source.artifact)
                evidence[source.evidence_id] = source.source_checksum
    # Only typed observations inside byte-identical frozen goal inputs can add
    # older fault archives. A reference in an arbitrary downloaded file cannot.
    for end in ends:
        goal = goals.get(end.payload.get("resource_id"))
        if (
            goal is None
            or end.payload.get("operation") != "artifact_download"
            or end.payload.get("outcome") != "completed"
            or _sha(end.raw) != goal.checksum
        ):
            continue
        doc = json.loads(end.raw)
        if isinstance(doc, dict) and doc.get("profile") == CASE_INPUT_PROFILE_V3:
            for item in EvaluationRequestInputV3.model_validate(doc).prior_observations:
                versions[item.archive.artifact_id].add(item.archive)
                evidence[item.evidence_id] = item.archive.checksum
    return _Sources(
        record, versions, evidence, writes, {f.evidence_id: f for f in dataset.fixtures}
    )


def _matching_permissions(
    raw: bytes, operations: list[Any], record: EvaluationRunReadRecord
) -> bool:
    scope = record.snapshot.scope
    original = _envelope(raw)
    if original is None or original.evaluator_checksum != authorization_evaluator_checksum():
        return False
    snapshots = _snapshots(original)
    run_checks = [
        c
        for c in original.checks
        if (
            c.origin,
            c.action,
            c.resource_type,
            c.resource_id,
            c.tenant_id,
            c.organization_id,
            c.workspace_id,
        )
        == (
            "iam",
            "evaluation:run",
            "evaluation_run",
            record.snapshot.candidate.object_id,
            scope.tenant_id,
            scope.organization_id,
            scope.workspace_id,
        )
    ]
    if not run_checks or not all(
        c.allowed
        and snapshots[c.snapshot_checksum].context.principal_id == record.receipt.created_by
        for c in run_checks
    ):
        return False
    # The HTTP and M1 observers must account for the same checks, with multiplicity.
    # Each check contains its original actor snapshot, action, target and scope.
    http_checks = Counter(
        payload_checksum(c.model_dump(mode="json"))
        for c in original.checks
        if c.origin == "iam" and c.action in _M1_ACTIONS
    )
    storage_checks: Counter[str] = Counter()
    for operation in operations:
        envelope = operation.payload.get("original_authorization") or {}
        storage_checks.update(
            payload_checksum(c)
            for c in envelope.get("checks", ())
            if c.get("origin") == "iam" and c.get("action") in _M1_ACTIONS
        )
    return bool(http_checks) and http_checks == storage_checks


def _registration(
    events: list[Any], record: EvaluationRunReadRecord, runtime: RuntimePrivacyBinding
) -> tuple[Any, Any, EvaluationDatasetSnapshot] | None:
    by_kind: dict[str, list[Any]] = defaultdict(list)
    for event in events:
        by_kind[event.kind].append(event)
    if any(
        len(by_kind[k]) != 1
        for k in (
            "http_exchange_start",
            "http_exchange_end",
            "http_response_eof_sent",
            "evaluation_registration_dataset",
            "http_original_authorizations",
        )
    ):
        return None
    start, end, source = (
        by_kind[k][0]
        for k in ("http_exchange_start", "http_exchange_end", "evaluation_registration_dataset")
    )
    p = end.payload
    route = p.get("route") or {}
    chunks = by_kind["http_response_chunk"]
    # Complete route inventory, response framing and actual HTTP IAM are also
    # replayed by the sealed host verifier. Here the bytes must be this persisted receipt.
    if (
        start.purpose != "business"
        or end.purpose != "business"
        or any(
            not _inside(e, start, end)
            for e in (
                source,
                *chunks,
                by_kind["http_response_eof_sent"][0],
                by_kind["http_original_authorizations"][0],
            )
        )
        or (route.get("operation_id"), route.get("method"), route.get("path"), p.get("status"))
        != (
            "start_candidate_evaluation_run",
            "POST",
            "/api/v1/employee-releases/{release_id}/evaluation-runs",
            202,
        )
        or p.get("gaps") != []
        or p.get("body_eof_sent") is not True
        or p.get("after_window_closing") is not False
        or (
            p.get("run_id"),
            source.payload.get("evaluation_run_id"),
            p.get("plan_checksum"),
            p.get("scope_checksum"),
        )
        != (
            str(runtime.run_id),
            str(runtime.run_id),
            runtime.source_plan_checksum,
            payload_checksum(runtime.scope.model_dump(mode="json")),
        )
        or not chunks
        or EvaluationRunReceipt.model_validate_json(b"".join(c.raw for c in chunks))
        != record.receipt
    ):
        return None
    if not _matching_permissions(
        by_kind["http_original_authorizations"][0].raw, by_kind["m1_operation_end"], record
    ):
        return None
    dataset = EvaluationDatasetSnapshot.model_validate_json(source.raw)
    scope, pin = record.snapshot.scope, record.snapshot.dataset
    if (dataset.dataset_id, dataset.version, payload_checksum(dataset.model_dump(mode="json"))) != (
        pin.dataset_id,
        pin.version,
        pin.checksum,
    ) or (dataset.tenant_id, dataset.organization_id, dataset.workspace_id) != (
        scope.tenant_id,
        scope.organization_id,
        scope.workspace_id,
    ):
        return None
    return start, end, dataset


def _verify_operation(
    ledger: OperationLedger,
    identity: UUID,
    start: Any,
    end: Any,
    sources: _Sources,
    bucket: str | None,
) -> set[UUID] | None:
    p, q, scope = start.payload, end.payload, ledger.runtime.scope
    if (
        any(
            p.get(field) is not None
            for field in (
                "task_id",
                "namespace",
                "workflow_id",
                "run_id",
                "activity_id",
                "activity_attempt",
            )
        )
        or p.get("tenant_id") != str(scope.tenant_id)
        or p.get("phase") != "business"
        or p.get("operation_id") != q.get("operation_id")
        or q.get("outcome") != "completed"
    ):
        return None
    related, fences = ledger.sdk_by_m1.get(identity, ()), ledger.fences.get(identity, {})
    differences: set[str] = set()
    access = _original_access(
        identity, start, end, scope, None, related, fences, differences, differences
    )
    if (
        access is None
        or differences
        or access.actor_id
        not in {sources.record.receipt.created_by, sources.record.snapshot.execution_principal_id}
    ):
        return None
    operation, target = access.operation, access.resource_id
    if access.actor_id != sources.record.receipt.created_by and operation not in {
        "artifact_read",
        "artifact_download",
    }:
        return None
    if any(_replay(access.original_authorization, access)):
        return None
    envelope = access.original_authorization
    if envelope is None or any(
        c.allowed
        and (
            c.organization_id not in {None, scope.organization_id}
            or c.workspace_id not in {None, scope.workspace_id}
        )
        for c in envelope.checks
    ):
        return None

    result = q.get("result_source") or {}
    digest = _sha(end.raw)
    if (
        result.get("size_bytes") != len(end.raw)
        or result.get("checksum" if operation == "artifact_download" else "document_checksum")
        != digest
    ):
        return None
    if operation == "evidence_read":
        evidence = _EVIDENCE.validate_json(end.raw)
        return (
            set()
            if (
                not related
                and not fences
                and sources.in_scope(evidence)
                and evidence.id == target
                and sources.evidence_matches(evidence, ledger.runtime)
            )
            else None
        )
    pins = sources.versions.get(target, set())
    if not pins:
        return None
    if operation in {"artifact_read", "artifact_create"}:
        artifact = _ARTIFACT.validate_json(end.raw)
        if (
            related
            or fences
            or not sources.in_scope(artifact)
            or artifact.id != target
            or artifact.status != "active"
        ):
            return None
        if operation == "artifact_create" and (
            target not in sources.writes or p.get("resource_id") is not None
        ):
            return None
        if artifact.current_version is None:
            return set() if target in sources.writes else None
        return (
            set() if any(pin.artifact_version == artifact.current_version for pin in pins) else None
        )
    if bucket is None or operation not in {"artifact_download", "artifact_upload"}:
        return None
    if operation == "artifact_download":
        return _download(ledger, start, end, access, pins, bucket)
    if fences or target not in sources.writes:
        return None
    return _upload(ledger, start, end, access, sources, bucket)


def _download(
    ledger: OperationLedger,
    start: Any,
    end: Any,
    access: PrivacyOriginalAccess,
    pins: set[PayloadReference],
    bucket: str,
) -> set[UUID] | None:
    scope, target, digest = access.scope, access.resource_id, access.source_checksum
    fences = ledger.fences.get(access.operation_id, {})
    if set(fences) != {"before_object_read", "after_object_read"}:
        return None
    before, after = fences["before_object_read"], fences["after_object_read"]
    if (
        before.raw != after.raw
        or before.sequence >= after.sequence
        or any(
            not _inside(e, start, end)
            or e.payload.get("http_exchange_id") != start.payload["http_exchange_id"]
            or e.payload.get("source_checksum") != _sha(e.raw)
            for e in (before, after)
        )
    ):
        return None
    metadata = json.loads(before.raw)
    media = end.payload["result_source"].get("media_type")
    version = metadata.get("version")
    if (
        not any(pin.artifact_version == version and pin.checksum == digest for pin in pins)
        or media not in ALLOWED_MEDIA_TYPES
    ):
        return None
    prefix = _final_key_prefix(ledger.environment, scope.tenant_id, target)
    key = f"{prefix}/{version}/content{ALLOWED_MEDIA_TYPES[media]}"
    expected = dict(
        **scope.model_dump(mode="json"),
        artifact_id=str(target),
        checksum=digest,
        size_bytes=len(end.raw),
        object_key=key,
        media_type=media,
        artifact_status="active",
        storage_status="available",
    )
    if any(metadata.get(k) != v for k, v in expected.items()) or metadata.get("scan_status") in {
        None,
        "blocked",
        "failed",
    }:
        return None
    return _physical(
        ledger,
        start,
        end,
        [("get_object", {"Bucket": bucket, "Key": key}, b"")],
        end.raw,
        before,
        after,
    )


def _upload(
    ledger: OperationLedger,
    start: Any,
    end: Any,
    access: PrivacyOriginalAccess,
    sources: _Sources,
    bucket: str,
) -> set[UUID] | None:
    scope, target = access.scope, access.resource_id
    related = ledger.sdk_by_m1.get(access.operation_id, ())
    upload = _UPLOAD.validate_json(end.raw)
    pin, evidence_id, size = sources.writes[access.resource_id]
    version = upload.artifact_version
    prefix = _final_key_prefix(ledger.environment, scope.tenant_id, target)
    if (
        not sources.in_scope(upload.artifact)
        or not sources.in_scope(upload.evidence)
        or upload.state != "committed"
        or (upload.actor_id, version.created_by, upload.evidence.actor_id) != (access.actor_id,) * 3
        or (
            upload.artifact.id,
            version.artifact_id,
            version.version,
            version.checksum,
            version.size_bytes,
        )
        != (target, target, pin.artifact_version, pin.checksum, size)
        or (upload.evidence.id, upload.evidence.checksum, upload.evidence.source_kind)
        != (evidence_id, pin.checksum, "user_upload")
        or upload.staging_key
        != _staging_key(ledger.environment, scope.tenant_id, upload.operation_id, pin.checksum)
        or version.media_type != "application/json"
        or version.object_key != f"{prefix}/{version.version}/content.json"
    ):
        return None
    final = {"Bucket": bucket, "Key": version.object_key}
    staging = {"Bucket": bucket, "Key": upload.staging_key}
    body = related[0].raw if related else b""
    closing = ledger.closing_objects.get(version.object_key)
    if (
        _sha(body) != pin.checksum
        or len(body) != size
        or closing is None
        or closing.raw != body
        or version.object_key not in ledger.physical["closing"]
        or upload.staging_key in ledger.physical["closing"]
    ):
        return None
    return _physical(
        ledger,
        start,
        end,
        [
            (
                "put_object",
                {
                    **staging,
                    "Metadata": {"sha256": pin.checksum},
                    "ContentType": version.media_type,
                },
                body,
            ),
            ("copy_object", {**final, "CopySource": staging, "MetadataDirective": "COPY"}, b""),
            ("head_object", final, b""),
            ("delete_object", staging, b""),
        ],
        body,
        start,
        end,
    )


def _physical(
    ledger: OperationLedger,
    start: Any,
    end: Any,
    expected: list[tuple[str, dict[str, Any], bytes]],
    content: bytes,
    before: Any,
    after: Any,
) -> set[UUID] | None:
    p = start.payload
    related = ledger.sdk_by_m1.get(UUID(p["operation_id"]), ())
    if len(related) != len(expected):
        return None
    result = set()
    previous = before.sequence
    for call, (method, request, body) in zip(related, expected, strict=True):
        identity = UUID(call.payload["physical_operation_id"])
        response = ledger.sdk_ends.get(identity)
        if response is None or not previous < call.sequence < response.sequence < after.sequence:
            return None
        for event in (call, response):
            if (
                not _inside(event, start, end)
                or event.payload.get("operation") != method
                or any(
                    event.payload.get(k) != p.get(k)
                    for k in (
                        "http_exchange_id",
                        "operation_id",
                        "actor_id",
                        "tenant_id",
                        "task_id",
                        "phase",
                    )
                )
                or event.payload.get("m1_operation_id") != p["operation_id"]
            ):
                return None
        if (
            json.loads(call.payload["request_json"]) != request
            or call.raw != body
            or call.payload.get("request_body_sha256") != _sha(body)
            or call.payload.get("request_body_size") != len(body)
            or response.payload.get("outcome") != "response"
            or response.payload.get("error_type") is not None
        ):
            return None
        reply = json.loads(response.payload["response_json"])
        if reply.get("ResponseMetadata", {}).get("HTTPStatusCode") != (
            204 if method == "delete_object" else 200
        ):
            return None
        if method in {"head_object", "get_object"} and (
            reply.get("ContentLength") != len(content)
            or reply.get("Metadata", {}).get("sha256") != _sha(content)
        ):
            return None
        streams = ledger.streams.get(identity, ())
        if method == "get_object":
            differences: set[str] = set()
            raw = _read_original_stream(
                streams, response, differences, differences, before_sequence=after.sequence
            )
            if differences or raw != content:
                return None
        elif streams:
            return None
        result.add(identity)
        previous = response.sequence
    return result


def registration_operations(
    ledger: OperationLedger,
    record: EvaluationRunReadRecord | None,
    inventories: Mapping[str, list[Any]],
    unavailable: set[str],
) -> tuple[set[UUID], set[UUID], str | None]:
    operations: set[UUID] = set()
    physical: set[UUID] = set()
    if record is None:
        return operations, physical, None
    s, r, runtime = record.snapshot, record.receipt, ledger.runtime
    if (
        s.scope != runtime.scope
        or s.run_id != r.run_id
        or r.run_id != runtime.run_id
        or r.checksum != payload_checksum(s.model_dump(mode="json"))
        or runtime.snapshot_checksum
        != payload_checksum(
            s.model_dump(mode="json", exclude={"privacy_opening", "journal_opening"})
        )
        or ledger.all_task_ids != frozenset(t.task_id for t in r.tasks)
    ):
        unavailable.add("run_registration_original_binding_unavailable")
        return operations, physical, None
    groups: dict[str, list[Any]] = defaultdict(list)
    for e in ledger.events:
        key = e.payload.get("http_exchange_id") or e.payload.get("exchange_id")
        if key and (
            e.kind.startswith("http_")
            or e.kind
            in {"evaluation_registration_dataset", "m1_operation_start", "m1_operation_end"}
        ):
            groups[str(key)].append(e)
    buckets = {e.payload.get("bucket") for phase in inventories.values() for e in phase}
    bucket = buckets.pop() if len(buckets) == 1 and all(inventories.values()) else None
    exchanges = []
    for key, group in groups.items():
        if not any(
            e.kind == "http_exchange_end"
            and e.payload.get("status") == 202
            and (e.payload.get("route") or {}).get("operation_id")
            == "start_candidate_evaluation_run"
            for e in group
        ):
            continue
        try:
            original = _registration(group, record, runtime)
            if original is None:
                unavailable.add("run_registration_originals_unreconciled")
                continue
            first, last, dataset = original
            ends = [e for e in group if e.kind == "m1_operation_end" and _inside(e, first, last)]
            sources = _sources(record, dataset, ends)
        except (ValueError, TypeError, KeyError, InvalidMutation):
            unavailable.add("run_registration_originals_unreconciled")
            continue
        exchanges.append(key)
        for start in group:
            if start.kind != "m1_operation_start" or not _inside(start, first, last):
                continue
            identity = UUID(start.payload["operation_id"])
            end = ledger.ends.get(identity)
            if end is None or not _inside(end, first, last) or start.sequence >= end.sequence:
                continue
            try:
                checked = _verify_operation(ledger, identity, start, end, sources, bucket)
            except (ValueError, TypeError, KeyError, InvalidMutation):
                checked = None
            if checked is not None:
                operations.add(identity)
                physical.update(checked)
            else:
                unavailable.add("run_registration_operation_original_unverified")
    digest = (
        payload_checksum(
            dict(
                original_window=ledger.snapshot.source_checksum,
                run=r.checksum,
                exchanges=sorted(exchanges),
                operations=sorted(map(str, operations)),
                physical=sorted(map(str, physical)),
            )
        )
        if operations
        else None
    )
    return operations, physical, digest
