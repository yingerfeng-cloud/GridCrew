"""Finite metric export views; rejected observations remain absent, never zero."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal

from opentelemetry.sdk.metrics.export import (
    DataT,
    ExponentialHistogram,
    ExponentialHistogramDataPoint,
    Gauge,
    Histogram,
    HistogramDataPoint,
    Metric,
    MetricExporter,
    MetricExportResult,
    MetricsData,
    NumberDataPoint,
    ResourceMetrics,
    ScopeMetrics,
    Sum,
)
from opentelemetry.util.types import Attributes, AttributeValue

from gridcrew_observability.http_routes import HTTP_ROUTES as HTTP_ROUTES
from gridcrew_observability.privacy import (
    ACTIVITY_OPERATIONS,
    SERVICE_NAMES,
    safe_instrumentation_scope,
    safe_resource,
)

_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})
_RESULTS = frozenset({"success", "client_error", "server_error"})
_PROVIDERS = frozenset({"bailian", "ark", "openai"})
_MODEL_OUTCOMES = frozenset(
    {
        "received",
        "rate_limited",
        "http_error",
        "invalid_response",
        "unknown",
        "cancelled",
        "interrupted",
    }
)
_TOKENS = frozenset({"input", "output", "cached_input", "reasoning_output"})
_COMPONENTS = frozenset({"transport", "native", "projection", "schedule"})
_ALERTS = frozenset(
    {
        "observation_unavailable",
        "dispatch_pending_age",
        "dispatch_unknown",
        "dispatch_quarantined",
        "workflow_failure",
        "activity_retrying",
        "compensation_pending",
        "projection_lag",
        "schedule_delay",
        "schedule_overlap_skip",
        "schedule_missed_catchup",
    }
)
_DISPATCH_STATUSES = frozenset(
    {"pending", "leased", "acknowledged", "rejected", "outcome_unknown", "quarantined"}
)
_RUN_STATUSES = frozenset(
    {"running", "completed", "failed", "timed_out", "canceled", "terminated", "continued_as_new"}
)
_PHASES = frozenset(
    {
        "initializing",
        "staging_result",
        "waiting_input",
        "waiting_approval",
        "committing_approved_result",
        "blocked_no_escalation",
        "blocked_escalation_expired",
        "compensating",
        "compensated",
        "recording_compensation_pending",
        "compensation_pending",
        "compensation_pending_projection_unknown",
        "continuing_as_new",
        "model_step",
        "loading_agent_plan",
        "executing_agent_capability",
        "delivering_agent_result",
        "restoring_agent",
        "previewing_agent_publication",
        "preparing_agent_approval",
        "waiting_agent_approval",
        "opening_agent_input",
        "opening_agent_handoff",
        "waiting_agent_handoff",
        "preparing_agent_revision",
        "preparing_agent_escalation",
        "blocked_escalation_unavailable",
        "recording_agent_review",
        "checkpointing_agent",
        "manual_handled",
    }
)


@dataclass(frozen=True)
class _Instrument:
    unit: str
    description: str
    labels: Mapping[str, frozenset[str] | frozenset[int]]
    kind: Literal["counter", "up_down_counter", "gauge", "histogram"] = "counter"


def _catalog() -> dict[str, _Instrument]:
    http: dict[str, frozenset[str] | frozenset[int]] = {
        "http.method": _METHODS,
        "http.route": HTTP_ROUTES,
        "http.response.status_code": frozenset(range(100, 600)),
        "result": _RESULTS,
    }
    artifact = {
        "operation": frozenset(
            {"upload", "download", "read", "write", "evidence_read", "evidence_write"}
        ),
        "result": _RESULTS,
    }
    activity = {
        "operation": ACTIVITY_OPERATIONS,
        "outcome": frozenset({"completed", "failed", "cancelled"}),
    }
    exchange = {"provider": _PROVIDERS, "outcome": _MODEL_OUTCOMES}
    tokens = {"provider": _PROVIDERS, "token_kind": _TOKENS}
    settlement = {
        "settlement_kind": frozenset({"primary", "additional"}),
        "currency": frozenset({"CNY"}),
    }
    result = {
        "gridcrew.service.starts": _Instrument(
            "{start}", "GridCrew service starts", {"gridcrew.service.name": SERVICE_NAMES}
        ),
        "gridcrew.http.server.requests": _Instrument("{request}", "HTTP requests", http),
        "gridcrew.http.server.duration": _Instrument(
            "ms", "HTTP request duration", http, "histogram"
        ),
        "gridcrew.authorization.decisions": _Instrument(
            "{decision}",
            "Authorization outcomes at the HTTP security boundary",
            {
                "result": frozenset({"allowed", "denied"}),
                "actor_type": frozenset(
                    {"human", "service", "digital_employee", "system", "unknown"}
                ),
            },
        ),
        "gridcrew.artifact.operations": _Instrument(
            "{operation}", "Artifact operation outcomes", artifact
        ),
        "gridcrew.artifact.operation.duration": _Instrument(
            "ms", "Artifact operation duration", artifact, "histogram"
        ),
        "gridcrew.activity.attempts": _Instrument("{attempt}", "", activity),
        "gridcrew.activity.retries": _Instrument(
            "{attempt}", "", {"operation": ACTIVITY_OPERATIONS}
        ),
        "gridcrew.activity.duration": _Instrument("s", "", activity, "histogram"),
        "gridcrew.model.exchange.attempts": _Instrument("{attempt}", "", exchange),
        "gridcrew.model.exchange.duration": _Instrument("s", "", exchange, "histogram"),
        "gridcrew.model.reported.tokens": _Instrument("{token}", "", tokens, "histogram"),
        "gridcrew.model.usage.unknown": _Instrument("{field}", "", tokens),
        "gridcrew.model.reported.cost": _Instrument(
            "",
            "",
            {
                "provider": _PROVIDERS,
                "cost_status": frozenset({"actual", "estimated"}),
                "currency": frozenset({"CNY", "USD"}),
            },
            "histogram",
        ),
        "gridcrew.model.cost.unknown": _Instrument("{exchange}", "", {"provider": _PROVIDERS}),
        "gridcrew.model.budget.refusals": _Instrument(
            "{attempt}", "", {"account_kind": frozenset({"total", "daily", "round", "task"})}
        ),
        "gridcrew.model.budget.settlements": _Instrument("{settlement}", "", settlement),
        "gridcrew.model.confirmed.cost": _Instrument(
            "",
            "Confirmed CNY charges observed after commit; not a billing ledger total",
            settlement,
        ),
        "gridcrew.worker.poll.ready": _Instrument(
            "",
            "Fresh process-owned native queue and dependency readiness (0 or 1)",
            {"worker_role": frozenset({"agent", "tool", "artifact"})},
            "gauge",
        ),
        "gridcrew.worker.poll.observation.age": _Instrument(
            "s",
            "Age of the last actual Worker readiness probe",
            {"worker_role": frozenset({"agent", "tool", "artifact"})},
            "gauge",
        ),
        "gridcrew.events.delivery.outcomes": _Instrument(
            "{event}",
            "Technical event delivery outcomes",
            {"outcome": frozenset({"claimed", "delivered", "retried", "quarantined"})},
        ),
        "gridcrew.events.delivery.failures": _Instrument(
            "{event}",
            "Technical event delivery failures",
            {"outcome": frozenset({"consumer_failure", "publisher_failure"})},
        ),
        "gridcrew.events.replays": _Instrument(
            "{event}", "Controlled technical event replays", {"outcome": frozenset({"accepted"})}
        ),
        "gridcrew.events.delivery.duration": _Instrument(
            "ms",
            "Technical event delivery batch duration",
            {"outcome": frozenset({"completed", "failed"})},
            "histogram",
        ),
        "gridcrew.events.backlog": _Instrument(
            "{event}",
            "Current technical event backlog by delivery state",
            {"status": frozenset({"pending", "leased", "quarantined"})},
            "up_down_counter",
        ),
    }
    dispatch = {
        "transport_kind": frozenset(
            {
                "start",
                "update",
                "signal",
                "schedule_control",
                "evaluation",
                "publication",
                "calibration",
            }
        ),
        "status": _DISPATCH_STATUSES,
    }
    for name, unit, labels in (
        ("dispatch.count", "", dispatch),
        ("dispatch.oldest.age", "s", dispatch),
        ("workflow.runs", "", {"status": _RUN_STATUSES}),
        ("workflow.phase", "", {"phase": _PHASES}),
        ("activity.retrying", "", {}),
        ("compensation.pending", "", {}),
        ("projection.lag.runs", "", {}),
        ("projection.lag.close.age", "s", {}),
        ("projection.lag.sequence", "", {}),
        ("schedule.actions", "", {}),
        ("schedule.overlap.skipped", "", {}),
        ("schedule.catchup.missed", "", {}),
        ("schedule.recent.delay", "s", {}),
        ("observation.available", "", {"component": _COMPONENTS}),
        ("observation.age", "s", {"component": _COMPONENTS}),
        ("alert.active", "", {"alert_code": _ALERTS}),
    ):
        result["gridcrew.m2." + name] = _Instrument(unit, "", labels, "gauge")
    return result


INSTRUMENTS = _catalog()


def _allowed(value: AttributeValue, allowed: frozenset[str] | frozenset[int]) -> bool:
    # bool/int equivalence and user containers must not bypass a finite value set.
    return type(value) in {str, int} and value in allowed


def _attributes(attributes: Attributes, spec: _Instrument) -> dict[str, AttributeValue] | None:
    values = attributes or {}
    if set(values) != set(spec.labels) or any(
        not _allowed(value, spec.labels[key]) for key, value in values.items()
    ):
        return None
    return dict(values)


def _points[T: (NumberDataPoint, HistogramDataPoint, ExponentialHistogramDataPoint)](
    original: Sequence[T], spec: _Instrument
) -> tuple[T, ...]:
    points: list[T] = []
    for point in original:
        attributes = _attributes(point.attributes, spec)
        if attributes is None:
            # Dropping a label would merge distinct original series. Drop the
            # entire invalid point, including its exemplars, instead.
            continue
        exemplars = tuple(
            replace(
                exemplar,
                filtered_attributes={
                    key: value
                    for key, value in (exemplar.filtered_attributes or {}).items()
                    if key in spec.labels and _allowed(value, spec.labels[key])
                },
            )
            for exemplar in point.exemplars
        )
        points.append(replace(point, attributes=attributes, exemplars=exemplars))
    return tuple(points)


def _metric(recorded: Metric) -> Metric | None:
    spec = INSTRUMENTS.get(recorded.name)
    data = recorded.data
    if spec is None or (recorded.unit or "") != spec.unit:
        return None
    if not (
        (spec.kind == "counter" and type(data) is Sum and data.is_monotonic is True)
        or (spec.kind == "up_down_counter" and type(data) is Sum and data.is_monotonic is False)
        or (spec.kind == "gauge" and type(data) is Gauge)
        or (spec.kind == "histogram" and type(data) in {Histogram, ExponentialHistogram})
    ):
        return None
    projected: DataT
    if isinstance(data, (Sum, Gauge)):
        projected = replace(data, data_points=_points(data.data_points, spec))
    elif isinstance(data, Histogram):
        projected = replace(data, data_points=_points(data.data_points, spec))
    else:
        projected = replace(data, data_points=_points(data.data_points, spec))
    if not projected.data_points:
        return None
    return replace(
        recorded,
        unit=spec.unit,
        description=spec.description,
        data=projected,
    )


def safe_metrics_data(recorded: MetricsData) -> MetricsData:
    """Project all export carriers without mutating SDK measurements or aggregating them."""
    resources = [(row, safe_resource(row.resource)) for row in recorded.resource_metrics]
    resource_counts = Counter(resource for _, resource in resources)
    result = []
    for row, resource in resources:
        # The locked OTLP encoder keys by Resource/Scope and overwrites duplicate
        # keys. Reject ambiguous projections instead of silently choosing a series.
        if resource_counts[resource] != 1:
            continue
        scopes = [(scope, safe_instrumentation_scope(scope.scope)) for scope in row.scope_metrics]
        scope_counts = Counter(scope for _, scope in scopes)
        safe_scopes = []
        for original, scope in scopes:
            if scope is None or scope_counts[scope] != 1:
                continue
            # Distinct original instrument metadata can collapse after replacing
            # unit/description. Do not relabel these as one instrument.
            instrument_counts = Counter(metric.name for metric in original.metrics)
            metrics = tuple(
                value
                for metric in original.metrics
                if instrument_counts[metric.name] == 1 and (value := _metric(metric)) is not None
            )
            if metrics:
                safe_scopes.append(ScopeMetrics(scope=scope, metrics=metrics, schema_url=""))
        if safe_scopes:
            result.append(
                ResourceMetrics(resource=resource, scope_metrics=tuple(safe_scopes), schema_url="")
            )
    return MetricsData(resource_metrics=tuple(result))


class PrivacyMetricExporter(MetricExporter):
    """Keep the configured SDK/exporter behavior, applying only the outbound view."""

    def __init__(self, exporter: MetricExporter) -> None:
        super().__init__(
            preferred_temporality=exporter._preferred_temporality,
            preferred_aggregation=exporter._preferred_aggregation,
        )
        self._exporter = exporter

    def export(
        self, metrics_data: MetricsData, timeout_millis: float = 10_000, **kwargs: Any
    ) -> MetricExportResult:
        return self._exporter.export(
            safe_metrics_data(metrics_data), timeout_millis=timeout_millis, **kwargs
        )

    def force_flush(self, timeout_millis: float = 10_000) -> bool:
        return self._exporter.force_flush(timeout_millis=timeout_millis)

    def shutdown(self, timeout_millis: float = 30_000, **kwargs: Any) -> None:
        self._exporter.shutdown(timeout_millis=timeout_millis, **kwargs)
