"""Pure replay of controlled host originals; no source identity or privacy approval.

The protected application reader supplies the complete original tuple list. It
separately verifies native provenance, original/current IAM, Task and scope. This
module checks byte inventories and approved log/OTLP export carriers only.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

from google.protobuf.message import DecodeError
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
    ExportMetricsServiceRequest,
    ExportMetricsServiceResponse,
)
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
    ExportTraceServiceResponse,
)
from opentelemetry.proto.trace.v1.trace_pb2 import (
    SPAN_FLAGS_CONTEXT_HAS_IS_REMOTE_MASK,
    SPAN_FLAGS_CONTEXT_IS_REMOTE_MASK,
)
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.util.instrumentation import InstrumentationScope
from opentelemetry.sdk.version import __version__ as SDK_VERSION

from gridcrew_observability import metric_privacy, privacy
from gridcrew_observability.privacy_http import csrf_response_route
from gridcrew_observability.privacy_infrastructure_replay import replay_infrastructure
from gridcrew_observability.privacy_native_http import replay_native_http
from gridcrew_observability.privacy_public_health import response_proof

NativeRecord = tuple[str, Mapping[str, Any], bytes]
# Match the complete native-window record profile. These are total source
# bounds, independently enforced before replay; individual carrier bounds below
# remain unchanged. Real multi-Task windows exceed the former small-run limit.
MAX_RECORDS = 1048576
MAX_BYTES = 4 * 1024 * 1024 * 1024


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _json(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode()


def _pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("duplicate JSON field")
        result[key] = value
    return result


def _nonfinite(value: str) -> None:
    raise ValueError("nonfinite JSON value")


def _load(raw: bytes, maximum: int = 8388608, *, max_nodes: int = 131072) -> Any:
    if not isinstance(raw, bytes) or len(raw) > maximum:
        raise ValueError("bounded original JSON required")
    value = json.loads(raw, object_pairs_hook=_pairs, parse_constant=_nonfinite)
    stack, nodes = [(value, 0)], 0
    while stack:
        item, depth = stack.pop()
        nodes += 1
        if nodes > max_nodes or depth > 48:
            raise ValueError("JSON shape exceeds source profile")
        if isinstance(item, dict):
            stack.extend((child, depth + 1) for child in item.values())
        elif isinstance(item, list):
            stack.extend((child, depth + 1) for child in item)
    return value


@dataclass(frozen=True, slots=True)
class HostMember:
    face: str
    member_id: str
    source_checksum: str
    native_identity: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class SealedHostReport:
    members: tuple[HostMember, ...]
    identities: tuple[Mapping[str, Any], ...]
    violations: tuple[str, ...]
    unavailable_codes: tuple[str, ...]
    source_checksum: str
    verified_traceparents: tuple[Mapping[str, Any], ...] = ()


class _Report:
    def __init__(self) -> None:
        self.members: dict[tuple[str, str], HostMember] = {}
        self.identities: dict[str, Mapping[str, Any]] = {}
        self.verified_traceparents: tuple[Mapping[str, Any], ...] = ()
        self.violations: set[str] = set()
        self.gaps: set[str] = set()

    def member(self, face: str, identity: Mapping[str, Any], raw: bytes) -> None:
        key = _sha(_json({"face": face, "identity": dict(identity)}))
        member = HostMember(face, key, _sha(raw), dict(identity))
        if (face, key) in self.members:
            self.gaps.add("duplicate_native_member")
        self.members[face, key] = member

    def identity(self, identity: Mapping[str, Any]) -> None:
        self.identities[_sha(_json(dict(identity)))] = dict(identity)

    def result(self, records: Sequence[NativeRecord]) -> SealedHostReport:
        digest = hashlib.sha256()
        for kind, meta, raw in records:
            part = _json([kind, dict(meta), len(raw), _sha(raw)])
            digest.update(len(part).to_bytes(8, "big"))
            digest.update(part)
        return SealedHostReport(
            tuple(self.members[key] for key in sorted(self.members)),
            tuple(self.identities[key] for key in sorted(self.identities)),
            tuple(sorted(self.violations)),
            tuple(sorted(self.gaps)),
            digest.hexdigest(),
            self.verified_traceparents,
        )


def _originals(records: Sequence[NativeRecord]) -> tuple[NativeRecord, ...]:
    if len(records) > MAX_RECORDS:
        raise ValueError("complete native ledger exceeds its record profile")
    total = 0
    for kind, meta, raw in records:
        if not isinstance(kind, str) or not isinstance(meta, Mapping) or not isinstance(raw, bytes):
            raise ValueError("native records require original metadata and bytes")
        total += len(raw)
        if total > MAX_BYTES:
            raise ValueError("complete native ledger exceeds its byte profile")
        _json(dict(meta))
    return tuple(records)


def _attributes(values: Any, report: _Report, *, exception: bool = False) -> dict[str, Any]:
    attributes: dict[str, Any] = {}
    if len(values) > 65536:
        report.gaps.add("otlp_attribute_bound_exceeded")
        return attributes
    for pair in values:
        if pair.key in attributes:
            report.gaps.add("otlp_duplicate_attribute_key")
        selected = pair.value.WhichOneof("value")
        if selected not in {"string_value", "bool_value", "int_value", "double_value"}:
            report.violations.add("otlp_unapproved_attribute_carrier")
            continue
        value = getattr(pair.value, selected)
        if isinstance(value, float) and not math.isfinite(value):
            report.gaps.add("otlp_nonfinite_numeric_value")
        if exception:
            allowed = (pair.key == "exception.type" and privacy.error_type(value) == value) or (
                pair.key == "exception.escaped" and type(value) is bool
            )
        else:
            allowed = privacy.safe_attributes({pair.key: value}) == {pair.key: value}
        attributes[pair.key] = value
        if not allowed and exception:
            report.violations.add("otlp_unapproved_exception_attribute")
    return attributes


def _resource(resource: Any, schema: str, report: _Report) -> None:
    attributes = _attributes(resource.attributes, report)
    safe = privacy.safe_resource(Resource(attributes)).attributes
    if dict(safe) != attributes or schema:
        report.violations.add("otlp_unapproved_resource_carrier")
    if resource.dropped_attributes_count:
        report.gaps.add("otlp_dropped_resource_attributes")


def _scope(scope: Any, schema: str, report: _Report) -> None:
    safe = privacy.safe_instrumentation_scope(InstrumentationScope(scope.name, scope.version))
    if (
        safe is None
        or (safe.name, safe.version or "") != (scope.name, scope.version)
        or scope.attributes
        or schema
    ):
        report.violations.add("otlp_unapproved_instrumentation_carrier")
    if scope.dropped_attributes_count:
        report.gaps.add("otlp_dropped_scope_attributes")


def _safe_attributes(values: Any, report: _Report, *, exception: bool = False) -> dict[str, Any]:
    attrs = _attributes(values, report, exception=exception)
    if not exception and privacy.safe_attributes(attrs) != attrs:
        report.violations.add("otlp_unapproved_span_attribute")
    return attrs


def _trace(request: Any, report: _Report) -> None:
    count = sum(
        len(group.spans) for resource in request.resource_spans for group in resource.scope_spans
    )
    if count > 65536:
        report.gaps.add("otlp_span_bound_exceeded")
        return
    for resource in request.resource_spans:
        _resource(resource.resource, resource.schema_url, report)
        for group in resource.scope_spans:
            _scope(group.scope, group.schema_url, report)
            for span in group.spans:
                projected_names = {
                    privacy.safe_span_name(span.name),
                    privacy.safe_span_name("RunWorkflow:__unregistered__"),
                }
                if span.name not in projected_names or span.trace_state or span.status.message:
                    report.violations.add("otlp_unapproved_span_text_carrier")
                attributes = _safe_attributes(span.attributes, report)
                if (
                    len(span.trace_id) != 16
                    or not any(span.trace_id)
                    or len(span.span_id) != 8
                    or not any(span.span_id)
                    or (span.parent_span_id and len(span.parent_span_id) != 8)
                    or span.end_time_unix_nano < span.start_time_unix_nano
                    or span.kind not in range(6)
                    or span.status.code not in range(3)
                ):
                    report.gaps.add("otlp_span_native_identity_or_time_invalid")
                if (
                    len(span.trace_id) == 16
                    and any(span.trace_id)
                    and len(span.span_id) == 8
                    and any(span.span_id)
                ):
                    report.identity(
                        {
                            "family": "published_traceparent",
                            "traceparent": f"00-{span.trace_id.hex()}-{span.span_id.hex()}-01",
                            "source_checksum": _sha(span.SerializeToString(deterministic=True)),
                            **{
                                key: attributes[key]
                                for key in (
                                    "temporalNamespace",
                                    "temporalWorkflowID",
                                    "temporalRunID",
                                )
                                if key in attributes
                            },
                            "task_ids": sorted(
                                {
                                    value
                                    for key, value in attributes.items()
                                    if key.rsplit(".", 1)[-1] == "task_id"
                                    and isinstance(value, str)
                                }
                            ),
                        }
                    )
                # The locked 1.44 encoder encodes parent-remote presence here,
                # not the current span's sampled bit. Sampling is independently
                # checked using the original ALWAYS_ON synchronous processor.
                if span.flags not in {
                    SPAN_FLAGS_CONTEXT_HAS_IS_REMOTE_MASK,
                    SPAN_FLAGS_CONTEXT_HAS_IS_REMOTE_MASK | SPAN_FLAGS_CONTEXT_IS_REMOTE_MASK,
                }:
                    report.gaps.add("otlp_span_native_flags_unrecognized")
                if (
                    span.dropped_attributes_count
                    or span.dropped_events_count
                    or span.dropped_links_count
                ):
                    report.gaps.add("otlp_dropped_span_members")
                for event in span.events:
                    if event.name != "exception":
                        report.violations.add("otlp_unapproved_event_carrier")
                    _safe_attributes(event.attributes, report, exception=True)
                    if event.dropped_attributes_count:
                        report.gaps.add("otlp_dropped_event_attributes")
                for link in span.links:
                    _safe_attributes(link.attributes, report)
                    if link.trace_state:
                        report.violations.add("otlp_unapproved_link_trace_state")
                    if len(link.trace_id) != 16 or len(link.span_id) != 8:
                        report.gaps.add("otlp_link_native_identity_invalid")
                    if link.dropped_attributes_count:
                        report.gaps.add("otlp_dropped_link_attributes")


def _metric_attributes(values: Any, spec: Any, report: _Report, *, subset: bool = False) -> None:
    # Decode without applying span attribute names: metrics have their own finite catalog.
    attrs = _attributes(values, report)
    if (
        not set(attrs) <= set(spec.labels)
        or (not subset and set(attrs) != set(spec.labels))
        or any(
            type(value) not in {str, int} or value not in spec.labels[key]
            for key, value in attrs.items()
            if key in spec.labels
        )
    ):
        report.violations.add("otlp_unapproved_metric_labels")


def _metrics(request: Any, report: _Report) -> None:
    catalog = metric_privacy._catalog()
    resources = set()
    for resource in request.resource_metrics:
        _resource(resource.resource, resource.schema_url, report)
        resource_key = resource.resource.SerializeToString(deterministic=True)
        if resource_key in resources:
            report.gaps.add("otlp_duplicate_metric_resource")
        resources.add(resource_key)
        scopes = set()
        for group in resource.scope_metrics:
            _scope(group.scope, group.schema_url, report)
            scope_key = group.scope.SerializeToString(deterministic=True)
            if scope_key in scopes:
                report.gaps.add("otlp_duplicate_metric_scope")
            scopes.add(scope_key)
            names = set()
            for metric in group.metrics:
                spec = catalog.get(metric.name)
                if metric.name in names:
                    report.gaps.add("otlp_duplicate_metric_name")
                names.add(metric.name)
                if spec is None:
                    report.violations.add("otlp_unapproved_metric_name")
                    continue
                if (
                    metric.unit != spec.unit
                    or metric.description != spec.description
                    or metric.metadata
                ):
                    report.violations.add("otlp_unapproved_metric_metadata")
                selected = metric.WhichOneof("data")
                valid = (
                    (
                        spec.kind in {"counter", "up_down_counter"}
                        and selected == "sum"
                        and metric.sum.is_monotonic == (spec.kind == "counter")
                    )
                    or (spec.kind == "gauge" and selected == "gauge")
                    or (
                        spec.kind == "histogram"
                        and selected in {"histogram", "exponential_histogram"}
                    )
                )
                if not valid:
                    report.gaps.add("otlp_metric_kind_unrecognized")
                    continue
                data = getattr(metric, selected)
                if len(data.data_points) > 65536:
                    report.gaps.add("otlp_metric_point_bound_exceeded")
                    continue
                for point in data.data_points:
                    _metric_attributes(point.attributes, spec, report)
                    for exemplar in point.exemplars:
                        _metric_attributes(exemplar.filtered_attributes, spec, report, subset=True)
                        if (exemplar.trace_id and len(exemplar.trace_id) != 16) or (
                            exemplar.span_id and len(exemplar.span_id) != 8
                        ):
                            report.gaps.add("otlp_metric_exemplar_identity_invalid")


def _protobuf(raw: bytes, schema: Any, report: _Report) -> Any | None:
    if len(raw) > 4194304:
        report.gaps.add("otlp_protobuf_bound_exceeded")
        return None
    try:
        value = schema.FromString(raw)
        known = schema()
        known.CopyFrom(value)
        known.DiscardUnknownFields()
        if known.SerializeToString(deterministic=True) != value.SerializeToString(
            deterministic=True
        ):
            report.gaps.add("otlp_unknown_protobuf_fields")
        if value.SerializeToString(deterministic=True) != raw:
            report.gaps.add("otlp_ambiguous_or_noncanonical_wire")
        return value
    except DecodeError:
        report.gaps.add("otlp_original_protobuf_invalid")
        return None


_WINDOW_KEYS = (
    "publisher_instance",
    "receiver_instance",
    "window_id",
    "run_id",
    "plan_checksum",
    "scope_checksum",
)
_OTLP_STAGES = {"opening", "request", "physical_response", "response", "rpc_error", "closing"}


def _indexable_native_key(key: object) -> bool:
    if type(key) is tuple:
        return all(type(value) in (str, int, bool, type(None)) for value in key)
    return type(key) in (str, int, bool, type(None))


def _native_lookup[T](
    rows: Sequence[T],
    key_of: Callable[[T], object],
    key: object,
    cache: dict[tuple[str, int], tuple[object, dict[object, list[Any]] | None]],
    kind: str,
) -> list[T]:
    """Index one immutable replay input without dropping duplicate or malformed rows."""
    slot = kind, id(rows)
    saved = cache.get(slot)
    if saved is None or saved[0] is not rows:
        buckets: dict[object, list[Any]] = {}
        index: dict[object, list[Any]] | None = buckets
        try:
            for row in rows:
                row_key = key_of(row)
                if not _indexable_native_key(row_key):
                    index = None
                    break
                buckets.setdefault(row_key, []).append(row)
        except (AttributeError, TypeError, IndexError):
            index = None
        saved = rows, index
        cache[slot] = saved
    current = saved[1]
    if current is None or not _indexable_native_key(key):
        return [row for row in rows if key_of(row) == key]
    return cast(list[T], list(current.get(key, ())))


def _otlp(records: Sequence[NativeRecord], report: _Report) -> None:
    # Scope indexes to this complete original replay, never another read or IAM context.
    lookup_cache: dict[tuple[str, int], tuple[object, dict[object, list[Any]] | None]] = {}
    groups: dict[tuple[Any, ...], list[NativeRecord]] = defaultdict(list)
    receiver_documents = []
    receiver_requests = []
    for kind, row, raw in records:
        if kind == "otlp_receiver":
            try:
                value = _load(raw, 67108864, max_nodes=1048576)
                if not isinstance(value, dict):
                    raise ValueError
                receiver_documents.append(value)
            except (ValueError, UnicodeError, RecursionError):
                report.gaps.add("otlp_receiver_original_invalid")
            continue
        if kind == "otlp_receiver_request":
            receiver_requests.append((row, raw))
            continue
        stage = kind.removeprefix("otlp_") if kind.startswith("otlp_") else kind
        belongs = (
            kind.startswith("otlp_") or row.get("profile") == "gridcrew.private-otlp-window.v1"
        )
        if belongs and stage in _OTLP_STAGES:
            key = tuple(row.get(k) for k in _WINDOW_KEYS)
            if not all(isinstance(value, str) and value for value in key):
                report.gaps.add("otlp_window_native_identity_missing")
                continue
            groups[key].append((stage, row, raw))
        elif belongs or kind == "gap":
            report.gaps.add("otlp_unknown_or_gap_native_event")
    if not groups:
        report.gaps.add("otlp_window_originals_unavailable")
    used_receivers = set()
    used_receiver_requests = set()
    for key, events in groups.items():
        identity = dict(zip(_WINDOW_KEYS, key, strict=True))
        report.identity({"family": "otlp", **identity})
        opens = [row for stage, row, _ in events if stage == "opening"]
        closes = [row for stage, row, _ in events if stage == "closing"]
        if len(opens) != 1 or len(closes) != 1:
            report.gaps.add("otlp_original_opening_or_closing_missing")
            continue
        opening, closing = opens[0], closes[0]
        if closing.get("gaps"):
            report.gaps.add("otlp_native_producer_reported_gap")
        trace = closing.get("trace_processor")
        if (
            not isinstance(trace, dict)
            or trace.get("profile") != "synchronous_no_batch_queue"
            or any(
                type(trace.get(k)) is not int or trace[k] != 0
                for k in ("active_spans", "unsampled_spans", "dropped_items", "failed_exports")
            )
            or trace.get("flush_completed") is not True
            or trace.get("shutdown_completed") is not True
        ):
            report.gaps.add("trace_native_drain_original_unavailable")
        _metric_lifecycle(records, identity, report)
        by_stage = {stage: [e for e in events if e[0] == stage] for stage in _OTLP_STAGES}
        if by_stage["rpc_error"]:
            report.gaps.add("otlp_physical_rpc_failed_or_unknown")
        sequences = [row.get("sequence") for _, row, _ in by_stage["request"]]
        first = opening.get("opening_sequence")
        last = closing.get("closing_sequence")
        if (
            type(first) is not int
            or type(last) is not int
            or sequences != list(range(first + 1, last + 1))
        ):
            report.gaps.add("otlp_physical_sequence_incomplete")
            continue
        declared = closing.get("attempts")
        actual_responses = [row for _, row, _ in by_stage["response"]]
        if declared != actual_responses:
            report.gaps.add("otlp_closing_attempt_inventory_differs")
        received = [
            doc
            for doc in receiver_documents
            if doc.get("instance", doc.get("receiver_instance")) == identity["receiver_instance"]
        ]
        if len(received) != 1:
            report.gaps.add("otlp_independent_receiver_closing_unavailable")
            receiver = None
        else:
            receiver = received[0]
            used_receivers.add(id(receiver))
            if (
                receiver.get("receiver_drained") is not True
                or receiver.get("failed_requests") != 0
                or receiver.get("rejected_requests") != 0
                or type(receiver.get("failed_requests")) is not int
                or type(receiver.get("rejected_requests")) is not int
            ):
                report.gaps.add("otlp_receiver_failed_or_not_drained")
            if receiver.get("profile") == "gridcrew.local-otlp-receive.v1":
                all_batches: Any = receiver.get("batches")
                if (
                    receiver.get("receiver_closed") is not True
                    or not isinstance(all_batches, list)
                    or [batch.get("sequence") for batch in all_batches] != list(range(1, last + 1))
                    or receiver.get("received_bytes") != closing.get("closing_bytes")
                    or sum(batch.get("bytes", 0) for batch in all_batches)
                    != receiver.get("received_bytes")
                ):
                    report.gaps.add("otlp_receiver_epoch_or_tail_not_closed")
            elif any(receiver.get(k) != opening.get(k) for k in _WINDOW_KEYS[:4]) or (
                receiver.get("opening_sequence") != first
                or receiver.get("closing_sequence") != last
                or receiver.get("closing_bytes") != closing.get("closing_bytes")
            ):
                report.gaps.add("otlp_receiver_closed_window_binding_differs")
        request_total = response_total = 0
        for _, row, raw in by_stage["request"]:
            sequence, kind = row.get("sequence"), row["kind"]
            if kind not in {"traces", "metrics"}:
                report.gaps.add("otlp_physical_kind_unknown")
                continue
            if not raw:
                report.gaps.add("otlp_physical_request_empty")
            if row.get("request_bytes") != len(raw) or row.get("request_sha256") != _sha(raw):
                report.gaps.add("otlp_physical_request_bytes_differ")
            request_total += len(raw)
            matching = _native_lookup(
                receiver_requests,
                lambda entry: (
                    entry[0].get("receiver_instance", entry[0].get("instance")),
                    entry[0].get("sequence"),
                ),
                (identity["receiver_instance"], sequence),
                lookup_cache,
                "receiver_requests",
            )
            if len(matching) != 1:
                report.gaps.add("otlp_independent_receiver_bytes_unavailable")
            else:
                meta, original = matching[0]
                used_receiver_requests.add(id(meta))
                if (
                    original != raw
                    or meta.get("kind") != kind
                    or meta.get("bytes") != len(raw)
                    or meta.get("sha256") != _sha(raw)
                ):
                    report.gaps.add("otlp_sender_receiver_originals_differ")
            if receiver is not None:
                batches: Any = receiver.get("batches", receiver.get("requests", ()))
                basis = _native_lookup(
                    batches,
                    lambda batch: batch.get("sequence"),
                    sequence,
                    lookup_cache,
                    "receiver_inventory",
                )
                if len(basis) != 1 or (
                    basis[0].get("kind"),
                    basis[0].get("bytes", basis[0].get("request_bytes")),
                    basis[0].get("sha256", basis[0].get("request_sha256")),
                ) != (kind, len(raw), _sha(raw)):
                    report.gaps.add("otlp_receiver_inventory_differs")
            request = _protobuf(
                raw,
                ExportTraceServiceRequest if kind == "traces" else ExportMetricsServiceRequest,
                report,
            )
            if request is not None:
                (_trace if kind == "traces" else _metrics)(request, report)
            physical = [
                (m, r)
                for _, m, r in _native_lookup(
                    by_stage["physical_response"],
                    lambda entry: entry[1].get("sequence"),
                    sequence,
                    lookup_cache,
                    "physical_response",
                )
            ]
            result = [
                m
                for _, m, _ in _native_lookup(
                    by_stage["response"],
                    lambda entry: entry[1].get("sequence"),
                    sequence,
                    lookup_cache,
                    "response",
                )
            ]
            if len(physical) != 1 or len(result) != 1:
                report.gaps.add("otlp_original_physical_response_missing")
                continue
            meta, response_raw = physical[0]
            response_total += len(response_raw)
            if (
                meta.get("kind") != kind
                or meta.get("response_bytes") != len(response_raw)
                or meta.get("response_sha256") != _sha(response_raw)
                or result[0].get("response_sha256") != _sha(response_raw)
            ):
                report.gaps.add("otlp_physical_response_bytes_differ")
            response = _protobuf(
                response_raw,
                ExportTraceServiceResponse if kind == "traces" else ExportMetricsServiceResponse,
                report,
            )
            if response is not None:
                partial = response.partial_success
                if partial.error_message:
                    report.violations.add("otlp_receiver_response_free_text")
                if partial.rejected_spans if kind == "traces" else partial.rejected_data_points:
                    report.gaps.add("otlp_partial_success")
            report.member(
                "telemetry",
                {**identity, "sequence": sequence, "kind": kind, "direction": "request"},
                raw,
            )
            report.member(
                "telemetry",
                {**identity, "sequence": sequence, "kind": kind, "direction": "response"},
                response_raw,
            )
        if (
            closing.get("closing_bytes") != opening.get("opening_bytes", 0) + request_total
            or closing.get("closing_response_bytes")
            != opening.get("opening_response_bytes", 0) + response_total
            or len(by_stage["physical_response"]) != len(sequences)
            or len(by_stage["response"]) != len(sequences)
        ):
            report.gaps.add("otlp_closed_byte_or_response_inventory_differs")
    if any(id(meta) not in used_receiver_requests for meta, _ in receiver_requests):
        report.gaps.add("otlp_unexpected_independent_receive")
    if any(id(doc) not in used_receivers for doc in receiver_documents):
        report.gaps.add("otlp_unexpected_receiver_closing")
    publishers = {(key[0], key[1]) for key in groups}
    for kind, row, _ in records:
        if kind.startswith("metric_reader_") and (
            kind not in {"metric_reader_native", "metric_reader_closing"}
            or (row.get("publisher_instance"), row.get("receiver_instance")) not in publishers
        ):
            report.gaps.add("metric_native_unregistered_or_unknown_source")


def _dependency_log(value: Mapping[str, Any]) -> bool:
    """Replay the actual production formatter for dependency JSON, not a new whitelist."""
    try:
        messages = {event: message for message, event in privacy._STANDARD_EVENTS.items()}
        messages.update(
            {
                "dependency_log": "unmapped",
                "Beginning worker shutdown": "Beginning worker shutdown, will wait ",
                "temporal_workflow_activation_failed": "Failed activation on workflow ",
            }
        )
        if value.get("event") not in messages or not isinstance(value.get("source"), str):
            return False
        level = getattr(logging, str(value.get("level", "")).upper(), 0)
        if type(level) is not int:
            return False
        record = logging.LogRecord(
            value["source"], level, "", 0, messages[value["event"]], (), None
        )
        observed = datetime.fromisoformat(value["timestamp"])
        if observed.tzinfo is None:
            return False
        record.created = observed.timestamp()
        if value.get("exception_observed") is True:
            record.exc_info = (None, value.get("error_type"), None)
        elif "error_type" in value:
            record.error_type = value["error_type"]
        detail = {
            name: value[field]
            for name, field in (
                ("workflow_id", "temporalWorkflowID"),
                ("run_id", "temporalRunID"),
                ("activity_id", "temporalActivityID"),
                ("namespace", "temporalNamespace"),
            )
            if field in value
        }
        if detail:
            record.temporal_activity = detail
        return bool(_load(privacy.PrivacyLogFormatter().format(record).encode()) == value)
    except (TypeError, ValueError, KeyError, OverflowError):
        return False


def _metric_lifecycle(
    records: Sequence[NativeRecord], window: Mapping[str, Any], report: _Report
) -> None:
    """Replay the actual audited SDK reader, including exporter results swallowed by SDK."""
    selected = [
        (kind, row, raw)
        for kind, row, raw in records
        if kind in {"metric_reader_native", "metric_reader_closing"}
        and row.get("publisher_instance") == window["publisher_instance"]
        and row.get("receiver_instance") == window["receiver_instance"]
    ]
    readers: dict[Any, list[NativeRecord]] = defaultdict(list)
    for event in selected:
        readers[event[1].get("reader_instance")].append(event)
    if not readers:
        report.gaps.add("metric_native_drain_original_unavailable")
    operations = {
        "collect",
        "receive",
        "export",
        "exporter_force_flush",
        "exporter_shutdown",
        "force_flush",
        "shutdown",
    }
    for instance, events in readers.items():
        closings = [row for kind, row, _ in events if kind == "metric_reader_closing"]
        if (
            not isinstance(instance, str)
            or not closings
            or events[-1][0] != "metric_reader_closing"
        ):
            report.gaps.add("metric_native_closing_missing_or_late_operation")
            continue
        final = closings[-1]
        if (
            final.get("profile") != "gridcrew.private-metric-reader-native.v1"
            or final.get("sdk_version") != SDK_VERSION
            or any(final.get(key) != window[key] for key in _WINDOW_KEYS)
            or [row.get("native_sequence") for _, row, _ in events]
            != list(range(1, final.get("native_sequence", 0) + 1))
        ):
            report.gaps.add("metric_native_sequence_or_window_differs")
        inflight = dict.fromkeys(operations, 0)
        counts = dict.fromkeys(operations, 0)
        calls: dict[Any, str] = {}
        last_results = {}
        bound = False
        thread_started = thread_ended = False
        originals = []
        for kind, row, raw in events:
            if _load(raw, 262144) != row:
                report.gaps.add("metric_native_original_json_differs")
            originals.append([len(raw), _sha(raw)])
            if any(row.get(key) not in {None, window[key]} for key in _WINDOW_KEYS):
                report.gaps.add("metric_native_foreign_window_event")
            if kind == "metric_reader_closing":
                if row.get("unavailable_codes") or row.get("operation_errors"):
                    report.gaps.add("metric_native_producer_reported_gap")
                continue
            operation, phase = row.get("operation"), row.get("phase")
            if operation in operations:
                call = row.get("call_id")
                if phase == "start":
                    if type(call) is not int or call in calls:
                        report.gaps.add("metric_native_call_identity_differs")
                    calls[call] = operation
                    counts[operation] += 1
                    inflight[operation] += 1
                elif phase == "end":
                    if calls.pop(call, None) != operation:
                        report.gaps.add("metric_native_call_end_without_start")
                    inflight[operation] -= 1
                    values = {
                        key: row[key]
                        for key in ("error_type", "result_bool", "result_name", "returned_none")
                        if key in row
                    }
                    last_results[operation] = values
                    if row.get("error_type"):
                        report.gaps.add("metric_native_operation_failed")
                    if (
                        (
                            operation in {"force_flush", "exporter_force_flush"}
                            and row.get("result_bool") is not True
                        )
                        or (operation == "export" and row.get("result_name") != "SUCCESS")
                        or (
                            operation in {"shutdown", "exporter_shutdown"}
                            and row.get("returned_none") is not True
                        )
                    ):
                        report.gaps.add("metric_native_original_result_not_successful")
                else:
                    report.gaps.add("metric_native_call_phase_unknown")
            elif (
                operation == "binding" and phase == "installed" and row.get("collect_bound") is True
            ):
                bound = True
            elif operation == "reader" and phase == "created":
                pass
            elif operation == "periodic_thread":
                if phase == "start" and not thread_started:
                    thread_started = True
                elif phase == "end" and thread_started and not thread_ended:
                    thread_ended = True
                else:
                    report.gaps.add("metric_native_thread_lifecycle_differs")
            else:
                report.gaps.add("metric_native_event_unrecognized")
            if row.get("inflight") != inflight or any(value < 0 for value in inflight.values()):
                report.gaps.add("metric_native_inflight_replay_differs")
        if (
            calls
            or any(inflight.values())
            or final.get("inflight") != inflight
            or final.get("counts") != counts
            or final.get("last_results") != last_results
            or not bound
            or final.get("collect_bound") is not True
            or final.get("shutdown_returned") is not True
            or counts["shutdown"] != 1
            or counts["exporter_shutdown"] != 1
            or counts["collect"] < 1
            or counts["export"] < 1
            or counts["force_flush"] < 1
            or counts["exporter_force_flush"] < 1
        ):
            report.gaps.add("metric_native_reader_not_closed_or_inventory_differs")
        thread = final.get("periodic_thread")
        if (
            not isinstance(thread, dict)
            or thread.get("alive") is not False
            or thread.get("started") != thread_started
            or thread.get("ended") != thread_ended
            or (thread.get("created") and not (thread_started and thread_ended))
        ):
            report.gaps.add("metric_native_periodic_thread_not_terminated")
        # Root's frozen face is the complete actual publication outlet, not
        # every SDK measurement. This v1 producer has no internal aggregate-drop
        # counter; retain None as an explicit diagnostic, never infer zero.
        if "aggregation_drop_count" not in final or final["aggregation_drop_count"] is not None:
            report.gaps.add("metric_aggregation_observation_shape_invalid")
        report.identity(
            {
                "family": "metric_reader",
                **window,
                "reader_instance": instance,
                "aggregation_drop_count": final.get("aggregation_drop_count"),
                "internal_measurement_coverage": "not_established",
                "face_boundary": "complete_actual_publication_outlet",
            }
        )
        report.member(
            "telemetry",
            {**window, "kind": "metric_reader_lifecycle", "reader_instance": instance},
            _json(originals),
        )


def _logs(records: Sequence[NativeRecord], report: _Report) -> None:
    streams = [
        (kind, meta, raw)
        for kind, meta, raw in records
        if kind in {"process_run_stdout", "process_run_stderr"}
    ]
    if not streams:
        report.gaps.add("sealed_run_log_streams_unavailable")
    for kind, meta, raw in streams:
        identity = {
            "family": "run_log",
            "stream": kind.removeprefix("process_run_"),
            **{
                key: meta[key]
                for key in ("epoch", "epoch_id", "producer_instance_id")
                if key in meta
            },
        }
        if len(identity) == 2:
            report.gaps.add("sealed_log_epoch_identity_unavailable")
        report.member("process_outputs", identity, raw)
        if raw and not raw.endswith(b"\n"):
            report.gaps.add("run_log_last_line_not_terminated")
        for line in raw.splitlines():
            if not line:
                continue
            try:
                value = _load(line, 65536)
                if not isinstance(value, dict):
                    raise ValueError
            except (ValueError, UnicodeError, RecursionError):
                report.gaps.add("run_log_original_not_structured_json")
                continue
            projected = privacy.safe_log_event(value)
            # exception_observed describes the already consumed native exception;
            # re-running safe_log_event cannot recreate the original exc_info object.
            if (
                "exception_observed" in value
                and "error_type" in value
                and type(value["exception_observed"]) is bool
            ):
                projected["exception_observed"] = value["exception_observed"]
            if value != projected and not _dependency_log(value):
                report.violations.add("run_log_unapproved_export_fields")


def _telemetry_report(originals: Sequence[NativeRecord]) -> _Report:
    report = _Report()
    _decode_family("otlp", _otlp, originals, report)
    if not report.gaps and not report.violations:
        report.verified_traceparents = tuple(
            report.identities[k]
            for k in sorted(report.identities)
            if report.identities[k].get("family") == "published_traceparent"
        )
    return report


def decode_sealed_host(records: Sequence[NativeRecord]) -> SealedHostReport:
    originals = _originals(records)
    report = _telemetry_report(originals)
    for name, decoder in (
        ("logs", _logs),
        ("http", _http),
        ("infrastructure", replay_infrastructure),
    ):
        _decode_family(name, decoder, originals, report)
    return report.result(originals)


def decode_sealed_logs(records: Sequence[NativeRecord]) -> SealedHostReport:
    originals = _originals(records)
    report = _Report()
    _decode_family("logs", _logs, originals, report)
    _decode_family("infrastructure", replay_infrastructure, originals, report)
    return report.result(originals)


def decode_sealed_otlp(records: Sequence[NativeRecord]) -> SealedHostReport:
    originals = _originals(records)
    return _telemetry_report(originals).result(originals)


def _check_identity_response(route: Any, body: bytes, status: Any, report: _Report) -> None:
    if not body or not isinstance(route, dict) or not csrf_response_route(route):
        return
    try:
        payload = _load(body)
    except (ValueError, UnicodeError, RecursionError):
        report.gaps.add("http_credential_response_unverifiable")
        return
    token = payload.get("csrf_token") if isinstance(payload, dict) else None
    if isinstance(token, str) and token:
        report.violations.add("http_csrf_token_archived")
    elif type(status) is int and 200 <= status < 300:
        report.gaps.add("http_credential_response_unverifiable")


_HTTP_WINDOW_KINDS = {"http_opening", "http_closing", "http_window_inspection"}
_HTTP_EXCHANGE_KINDS = {
    "http_exchange_start",
    "http_response_start",
    "http_response_chunk",
    "http_response_eof_sent",
    "http_authorization_observation",
    "http_original_authorizations",
    "http_public_fixed_response",
    "http_public_response_headers",
    "http_exchange_end",
}
_HTTP_BINDING_KEYS = {"epoch", "app_instance", "source_checksum", "descriptor_checksum"}
_HTTP_KINDS = _HTTP_WINDOW_KINDS | _HTTP_EXCHANGE_KINDS
# V58's original replay used the same compiled health handlers and wire checks.
# Keep its verifier identity only inside its exact protected original window.
_V58_ARCHIVED_HEALTH_WINDOW = (
    "78dca724-3a75-5c7f-a118-770b36e77f6d",
    "c842b7c9cbc4204307fac38d683b05a27a1e8c9d3766b72d219725a632d282f5",
)
_V58_ARCHIVED_HEALTH_VERIFIER = "5ce71a63b9686bdf99539943039cadb8fb923b8d8129b021a44ffc23fa5968f2"


def _http_identity(opening: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "family": "http",
        "epoch": opening.get("epoch"),
        "app_instance": opening.get("app_instance"),
        **{
            k: opening.get(k)
            for k in (
                "run_id",
                "plan_checksum",
                "scope_checksum",
                "source_checksum",
                "descriptor_checksum",
            )
        },
    }


def _replay_http_exchange(
    exchange: Any,
    selected: Sequence[NativeRecord],
    opening: Mapping[str, Any],
    identity: Mapping[str, Any],
    routes: Sequence[Mapping[str, Any]],
    report: _Report,
) -> int:
    completed = [row for kind, row, _ in selected if kind == "http_exchange_end"]
    responses = [row for kind, row, _ in selected if kind == "http_response_start"]
    eof = [row for kind, row, _ in selected if kind == "http_response_eof_sent"]
    chunks = [(row, raw) for kind, row, raw in selected if kind == "http_response_chunk"]
    captured_body = b"".join(raw for _, raw in chunks)
    if chunks:
        _check_identity_response(
            chunks[0][0].get("route"), captured_body, chunks[0][0].get("status"), report
        )
    if len(completed) != 1 or len(responses) != 1 or len(eof) != 1:
        report.gaps.add("http_response_start_end_or_sent_eof_missing")
        return 0
    end, response = completed[0], responses[0]
    route = end["route"]
    if (
        end.get("gaps")
        or end.get("after_window_closing")
        or end.get("disconnect_observed")
        or end.get("suppress_body")
        or end.get("body_eof") is not True
        or end.get("body_eof_sent") is not True
    ):
        report.gaps.add("http_response_original_incomplete_or_excluded")
    try:
        matches = [r for r in routes if r["member_id"] == route["member_id"]]
        if len(matches) != 1:
            raise ValueError
        original = matches[0]
        ops = [o for o in original["operations"] if o["method"] == route["method"]]
        if (
            len(ops) != 1
            or route
            != {
                "member_id": original["member_id"],
                "path": original["path"],
                "method": route["method"],
                **ops[0],
            }
            or not route["operation_id"]
            or not route["response_schema_checksum"]
            or response.get("route") != route
        ):
            raise ValueError
    except (TypeError, KeyError, ValueError):
        report.gaps.add("http_resolved_response_schema_unbound")
    offset = 0
    for sequence, (chunk, raw) in enumerate(chunks, 1):
        if (
            chunk.get("sequence") != sequence
            or chunk.get("start_offset") != offset
            or chunk.get("end_offset") != offset + len(raw)
            or chunk.get("bytes") != len(raw)
            or chunk.get("sha256") != _sha(raw)
            or chunk.get("route") != route
            or chunk.get("status") != response.get("status")
            or type(chunk.get("more_body")) is not bool
            or chunk.get("more_body") is not (sequence < len(chunks))
        ):
            report.gaps.add("http_response_original_chunk_differs")
        offset += len(raw)
    if (
        not chunks
        or offset != end.get("body_bytes")
        or offset != end.get("archived_bytes")
        or offset != eof[0].get("body_bytes")
        or offset != eof[0].get("archived_bytes")
        or len(chunks) != end.get("chunks")
        or response.get("body_excluded")
        or response.get("status") != end.get("status")
    ):
        report.gaps.add("http_response_body_inventory_differs")
    for stage, row, _ in selected:
        if "run_id" in row and row["run_id"] != opening.get("run_id"):
            report.gaps.add("http_exchange_run_binding_differs")
        if stage in {
            "http_exchange_start",
            "http_exchange_end",
            "http_response_chunk",
        } and any(row.get(k) != opening.get(k) for k in ("plan_checksum", "scope_checksum")):
            report.gaps.add("http_exchange_plan_scope_binding_differs")
    auth = [(row, raw) for kind, row, raw in selected if kind == "http_original_authorizations"]
    observations = [row for kind, row, _ in selected if kind == "http_authorization_observation"]
    public = [(row, raw) for kind, row, raw in selected if kind == "http_public_fixed_response"]
    public_headers = [
        (row, raw) for kind, row, raw in selected if kind == "http_public_response_headers"
    ]
    if len(observations) != 1:
        report.gaps.add("http_original_authorization_source_missing")
    elif len(auth) == 1 and not public and not public_headers:
        meta, raw = auth[0]
        observation = observations[0]
        try:
            envelope = _load(raw, 4194304, max_nodes=524288)
            if (
                meta.get("bytes") != len(raw)
                or meta.get("checksum") != _sha(raw)
                or not isinstance(envelope, dict)
                or not isinstance(envelope.get("checks"), list)
                or len(envelope["checks"]) != observation.get("check_count")
                or observation.get("unavailable_codes")
                or observation.get("envelope_available") is not True
            ):
                raise ValueError
            report.member(
                "read_exports",
                {
                    **identity,
                    "exchange_id": exchange,
                    "kind": "original_authorization",
                    "check_count": observation["check_count"],
                },
                raw,
            )
        except (TypeError, ValueError, UnicodeError, RecursionError):
            report.gaps.add("http_original_authorization_bytes_differ")
    elif not auth and len(public) == 1:
        try:
            observation = observations[0]
            if (
                type(observation.get("check_count")) is not int
                or observation["check_count"] != 0
                or observation.get("envelope_available") is not False
                or observation.get("unavailable_codes") != []
            ):
                raise ValueError("Actual zero-check observer source required")
            if len(public_headers) != 1:
                raise ValueError("Complete original public response headers required")
            header_meta, header_raw = public_headers[0]
            if header_meta != {
                **{key: opening[key] for key in _HTTP_BINDING_KEYS},
                "exchange_id": exchange,
                "run_id": opening["run_id"],
                "route": route,
                "status": response.get("status"),
                "checksum": _sha(header_raw),
                "bytes": len(header_raw),
            }:
                raise ValueError("Actual public response header original differs")
            archived_verifier = (
                _V58_ARCHIVED_HEALTH_VERIFIER
                if (opening["run_id"], opening["plan_checksum"]) == _V58_ARCHIVED_HEALTH_WINDOW
                else None
            )
            proof = response_proof(
                route,
                response.get("status"),
                captured_body,
                header_raw,
                archived_verifier=archived_verifier,
            )
            meta, raw = public[0]
            if raw != b"" or meta != {
                **{key: opening[key] for key in _HTTP_BINDING_KEYS},
                "exchange_id": exchange,
                "run_id": opening["run_id"],
                **proof,
            }:
                raise ValueError("Independent fixed public response original differs")
            report.member(
                "read_exports",
                {**identity, "exchange_id": exchange, "kind": "public_fixed_response"},
                _json(proof),
            )
        except (TypeError, ValueError, KeyError, UnicodeError, RecursionError):
            report.gaps.add("http_public_fixed_response_original_differs")
    else:
        report.gaps.add("http_original_authorization_source_missing")
    report.member(
        "read_exports",
        {**identity, "exchange_id": exchange, "kind": "response_body", "route": route},
        captured_body,
    )
    return offset


def http_exchange_issues(
    opening: Mapping[str, Any], records: Sequence[NativeRecord]
) -> tuple[str, ...]:
    """Replay one finished exchange before dispatch using the closed verifier's checks."""
    report = _Report()
    try:
        if (
            not records
            or records[0][0] != "http_exchange_start"
            or records[-1][0] != "http_exchange_end"
        ):
            return ("http_unexpected_exchange_original",)
        exchange = records[0][1]["exchange_id"]
        if any(
            kind not in _HTTP_EXCHANGE_KINDS or row.get("exchange_id") != exchange
            for kind, row, _ in records
        ):
            return ("http_unexpected_exchange_original",)
        _replay_http_exchange(
            exchange,
            records,
            opening,
            _http_identity(opening),
            opening["route_inventory"]["routes"],
            report,
        )
    except (ValueError, TypeError, KeyError, IndexError, OverflowError, RecursionError):
        return ("http_native_source_shape_invalid",)
    return tuple(sorted(report.gaps | report.violations))


def _http(records: Sequence[NativeRecord], report: _Report) -> None:
    replay_native_http(records, report)
    groups: dict[tuple[Any, Any], list[NativeRecord]] = defaultdict(list)
    for kind, row, raw in records:
        if not kind.startswith("http_"):
            continue
        if kind not in _HTTP_KINDS:
            report.gaps.add("http_unknown_late_or_excluded_source")
        source_key = row.get("epoch"), row.get("app_instance")
        if not all(isinstance(value, str) and value for value in source_key):
            report.gaps.add("http_native_epoch_identity_unavailable")
            continue
        groups[source_key].append((kind, row, raw))
    if not groups:
        report.gaps.add("http_native_window_unavailable")
    for events in groups.values():
        openings = [(row, raw) for kind, row, raw in events if kind == "http_opening"]
        closings = [row for kind, row, _ in events if kind == "http_closing"]
        if len(openings) != 1 or len(closings) != 1:
            report.gaps.add("http_original_opening_or_closing_missing")
            continue
        opening, inventory_raw = openings[0]
        closing = closings[0]
        identity = _http_identity(opening)
        report.identity(identity)
        if any(not isinstance(identity[k], str) or not identity[k] for k in identity) or any(
            closing.get(k) != opening.get(k)
            for k in (*_HTTP_BINDING_KEYS, "run_id", "plan_checksum", "scope_checksum")
        ):
            report.gaps.add("http_window_binding_differs")
        if closing.get("gaps") or closing.get("active_exchange_ids"):
            report.gaps.add("http_native_window_has_gap_or_active_exchange")
        inventory = opening.get("route_inventory")
        try:
            actual_inventory = _load(inventory_raw)
            if (
                not isinstance(inventory, dict)
                or actual_inventory != inventory
                or inventory.get("checksum")
                != _sha(_json({k: v for k, v in inventory.items() if k != "checksum"}))
            ):
                raise ValueError
            routes = inventory["routes"]
            if not isinstance(routes, list) or len(routes) > 2048:
                raise ValueError
            seen_routes, seen_operations = set(), set()
            for ordinal, route in enumerate(routes, 1):
                if (
                    route["ordinal"] != ordinal
                    or route["member_id"] in seen_routes
                    or route["member_id"]
                    != _sha(_json({k: v for k, v in route.items() if k != "member_id"}))
                ):
                    raise ValueError
                seen_routes.add(route["member_id"])
                for operation in route["operations"]:
                    pair = route["path"], operation["method"]
                    if pair in seen_operations or operation["method"] not in route["methods"]:
                        raise ValueError
                    seen_operations.add(pair)
            report.member("read_exports", {**identity, "kind": "route_inventory"}, inventory_raw)
        except (TypeError, ValueError, KeyError, UnicodeError, RecursionError):
            report.gaps.add("http_route_schema_inventory_original_differs")
            continue
        starts = [row for kind, row, _ in events if kind == "http_exchange_start"]
        ends = [row for kind, row, _ in events if kind == "http_exchange_end"]
        first, last = opening.get("opening_sequence"), closing.get("closing_sequence")
        if (
            type(first) is not int
            or type(last) is not int
            or [row.get("sequence") for row in starts] != list(range(first + 1, last + 1))
            or len({row.get("exchange_id") for row in starts}) != len(starts)
        ):
            report.gaps.add("http_exchange_sequence_incomplete")
        if closing.get("exchanges") != [
            {k: v for k, v in row.items() if k not in _HTTP_BINDING_KEYS} for row in ends
        ]:
            report.gaps.add("http_closing_exchange_inventory_differs")
        expected_ids = {row.get("exchange_id") for row in starts}
        if len(ends) != len(starts) or {row.get("exchange_id") for row in ends} != expected_ids:
            report.gaps.add("http_exchange_end_inventory_differs")
        exchanges: dict[Any, list[NativeRecord]] = defaultdict(list)
        for kind, row, raw in events:
            if kind not in _HTTP_WINDOW_KINDS:
                if row.get("exchange_id") not in expected_ids:
                    report.gaps.add("http_unexpected_exchange_original")
                else:
                    exchanges[row["exchange_id"]].append((kind, row, raw))
            if any(row.get(k) != opening.get(k) for k in _HTTP_BINDING_KEYS):
                report.gaps.add("http_source_epoch_or_code_changed")
            if kind == "http_window_inspection" and (
                row.get("gaps")
                or row.get("active_exchange_ids")
                or row.get("observed_sequence") != last
                or row.get("closing_sequence") != last
            ):
                report.gaps.add("http_late_or_changed_window")
        window_bytes = 0
        for start in starts:
            exchange = start.get("exchange_id")
            window_bytes += _replay_http_exchange(
                exchange, exchanges[exchange], opening, identity, routes, report
            )
        if window_bytes != closing.get("response_body_bytes"):
            report.gaps.add("http_complete_window_byte_inventory_differs")


def decode_sealed_http(records: Sequence[NativeRecord]) -> SealedHostReport:
    originals = _originals(records)
    report = _Report()
    _decode_family("http", _http, originals, report)
    return report.result(originals)


def _decode_family(
    name: str, decoder: Any, records: Sequence[NativeRecord], report: _Report
) -> None:
    try:
        decoder(records, report)
    except (ValueError, TypeError, KeyError, IndexError, OverflowError, RecursionError):
        # Never echo original text or turn a malformed source into an empty set.
        report.gaps.add(name + "_native_source_shape_invalid")
