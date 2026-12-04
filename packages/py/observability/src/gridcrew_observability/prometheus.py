"""Bounded, allowlisted Prometheus exposition query for the M1 operations view."""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from urllib.request import Request, urlopen

from gridcrew_observability.model import EXCHANGE_OUTCOMES, MODEL_PROVIDERS, TOKEN_KINDS

METRIC_PREFIXES = (
    "gridcrew_http_server_",
    "gridcrew_authorization_",
    "gridcrew_artifact_",
    "gridcrew_events_",
    "gridcrew_worker_poll_",
    "gridcrew_activity_",
    "gridcrew_model_",
    "gridcrew_m2_",
)
SAFE_LABELS = frozenset(
    {
        "actor_type",
        "deployment_environment_name",
        "http_method",
        "http_response_status_code",
        "http_route",
        "operation",
        "outcome",
        "result",
        "service_name",
        "status",
        "worker_role",
        "transport_kind",
        "phase",
        "component",
        "alert_code",
    }
)
M2_LABEL_VALUES = {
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
    "status": frozenset(
        {
            "pending",
            "leased",
            "acknowledged",
            "rejected",
            "outcome_unknown",
            "quarantined",
            "running",
            "completed",
            "failed",
            "timed_out",
            "canceled",
            "terminated",
            "continued_as_new",
        }
    ),
    "phase": frozenset(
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
    ),
    "component": frozenset({"transport", "native", "projection", "schedule"}),
    "alert_code": frozenset(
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
    ),
}
M2_SAMPLE_LABELS = {
    "dispatch_count": frozenset({"transport_kind", "status"}),
    "dispatch_oldest_age_seconds": frozenset({"transport_kind", "status"}),
    "workflow_runs": frozenset({"status"}),
    "workflow_phase": frozenset({"phase"}),
    "activity_retrying": frozenset(),
    "compensation_pending": frozenset(),
    "projection_lag_runs": frozenset(),
    "projection_lag_close_age_seconds": frozenset(),
    "projection_lag_sequence": frozenset(),
    "schedule_actions": frozenset(),
    "schedule_overlap_skipped": frozenset(),
    "schedule_catchup_missed": frozenset(),
    "schedule_recent_delay_seconds": frozenset(),
    "observation_available": frozenset({"component"}),
    "observation_age_seconds": frozenset({"component"}),
    "alert_active": frozenset({"alert_code"}),
}
_M2_RESOURCE_LABELS = frozenset(
    {
        "job",
        "instance",
        "otel_scope_name",
        "otel_scope_schema_url",
        "otel_scope_version",
    }
)
_SAMPLE = re.compile(
    r"^(?P<name>[a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{(?P<labels>.*)\})?\s+"
    r"(?P<value>[-+]?(?:[0-9]*\.?[0-9]+(?:[eE][-+]?[0-9]+)?|Inf|NaN))(?:\s+\d+)?$"
)
_LABEL = re.compile(r'(?P<name>[a-zA-Z_][a-zA-Z0-9_]*)="(?P<value>(?:\\.|[^"])*)"')


@dataclass(frozen=True, slots=True)
class PrometheusSample:
    name: str
    labels: dict[str, str]
    value: float


def query_gridcrew_metrics(
    url: str | None, *, timeout_seconds: float = 3.0, include_model: bool = False
) -> tuple[PrometheusSample, ...]:
    if url is None:
        raise ValueError("Metrics query source is not configured")
    request = Request(url, headers={"Accept": "text/plain"})  # noqa: S310 - trusted deployment URL
    with urlopen(request, timeout=timeout_seconds) as response:  # noqa: S310
        payload = response.read(1024 * 1024 + 1)
    if len(payload) > 1024 * 1024:
        raise ValueError("metrics response exceeds the one MiB safety limit")
    return parse_gridcrew_metrics(payload.decode("utf-8"), include_model=include_model)


def parse_gridcrew_metrics(
    payload: str, *, include_model: bool = False
) -> tuple[PrometheusSample, ...]:
    if len(payload.encode("utf-8")) > 1024 * 1024:
        raise ValueError("metrics response exceeds the one MiB safety limit")
    samples: list[PrometheusSample] = []
    families: dict[str, list[PrometheusSample]] = {}
    for line in payload.splitlines():
        if not line or line.startswith("#"):
            continue
        match = _SAMPLE.fullmatch(line.strip())
        if match is None:
            continue
        name = match.group("name")
        if not name.startswith(METRIC_PREFIXES):
            continue
        # The existing HTTP diagnostic action is tenant-scoped. Provider-wide
        # usage/cost samples stay in private operations unless a server-owned
        # caller explicitly chooses this view; no browser parameter is added.
        if name.startswith("gridcrew_model_") and include_model is not True:
            continue
        value = float(match.group("value"))
        if not math.isfinite(value):
            continue
        if name.startswith("gridcrew_m2_"):
            labels = _parse_m2_labels(name, match.group("labels") or "")
            if labels is None or value < 0:
                continue
        elif name.startswith("gridcrew_model_"):
            labels = _parse_model_labels(name, match.group("labels") or "")
            if labels is None or value < 0:
                continue
        else:
            labels = _parse_labels(match.group("labels") or "")
        if name not in families:
            if len(families) >= 64:
                continue
            families[name] = []
        family = families[name]
        if len(family) >= 500:
            continue
        sample = PrometheusSample(name=name, labels=labels, value=value)
        family.append(sample)
        if len(samples) <= 500:
            samples.append(sample)
    if len(samples) <= 500:
        return tuple(samples)
    # A large histogram/HTTP family must not hide all later Worker/retry
    # observations. Keep the same 500-point public bound, fairly across names;
    # no aggregation, invented zero or relabelled execution identifier.
    result: list[PrometheusSample] = []
    for index in range(500):
        for family in families.values():
            if index < len(family):
                result.append(family[index])
                if len(result) == 500:
                    return tuple(result)
    return tuple(result)


def _parse_m2_labels(name: str, raw: str) -> dict[str, str] | None:
    expected = M2_SAMPLE_LABELS.get(name.removeprefix("gridcrew_m2_"))
    if expected is None:
        return None
    matches = list(_LABEL.finditer(raw))
    if ",".join(match.group() for match in matches) != raw:
        return None
    labels: dict[str, str] = {}
    resource: dict[str, str] = {}
    for match in matches:
        key = match.group("name")
        try:
            value = json.loads(f'"{match.group("value")}"')
        except (ValueError, TypeError):
            return None
        if key in resource or key in labels:
            return None
        if key in _M2_RESOURCE_LABELS:
            resource[key] = value
            continue
        if key not in expected or value not in M2_LABEL_VALUES[key]:
            return None
        labels[key] = value
    # Reject the entire point, never strip an ID and relabel it as an aggregate.
    if set(labels) != expected:
        return None
    if name.startswith("gridcrew_m2_dispatch_") and labels["status"] not in {
        "pending",
        "leased",
        "acknowledged",
        "rejected",
        "outcome_unknown",
        "quarantined",
    }:
        return None
    if name == "gridcrew_m2_workflow_runs" and labels["status"] not in {
        "running",
        "completed",
        "failed",
        "timed_out",
        "canceled",
        "terminated",
        "continued_as_new",
    }:
        return None
    if resource:
        # The locked Collector adds resource/scope metadata independently of
        # instrument attributes. Verify its exact schema and preserve service
        # origin; a process-instance UUID never becomes a public series label.
        if (
            set(resource) != _M2_RESOURCE_LABELS
            or resource["job"] not in {"gridcrew-api", "gridcrew-dispatcher"}
            or resource["otel_scope_name"] != "gridcrew"
            or resource["otel_scope_version"] != ""
            or resource["otel_scope_schema_url"] != ""
            or re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", resource["instance"])
            is None
        ):
            return None
        labels["service_name"] = resource["job"]
    return labels


def _parse_model_labels(name: str, raw: str) -> dict[str, str] | None:
    expected = {
        "gridcrew_model_exchange_attempts_total": {"provider", "outcome"},
        "gridcrew_model_usage_unknown_total": {"provider", "token_kind"},
        "gridcrew_model_cost_unknown_total": {"provider"},
        "gridcrew_model_budget_refusals_total": {"account_kind"},
        "gridcrew_model_budget_settlements_total": {"settlement_kind", "currency"},
        "gridcrew_model_confirmed_cost_total": {"settlement_kind", "currency"},
    }.get(name)
    if expected is None:
        for family, fields in (
            ("gridcrew_model_exchange_duration_seconds", {"provider", "outcome"}),
            ("gridcrew_model_reported_tokens", {"provider", "token_kind"}),
            ("gridcrew_model_reported_cost", {"provider", "cost_status", "currency"}),
        ):
            if name in {family + suffix for suffix in ("_sum", "_count", "_bucket")}:
                expected = fields | ({"le"} if name.endswith("_bucket") else set())
                break
    if expected is None:
        return None
    matches = list(_LABEL.finditer(raw))
    if ",".join(match.group() for match in matches) != raw:
        return None
    values = {
        "provider": MODEL_PROVIDERS,
        "outcome": EXCHANGE_OUTCOMES,
        "token_kind": frozenset(TOKEN_KINDS),
        "cost_status": frozenset({"actual", "estimated"}),
        "currency": frozenset({"CNY", "USD"}),
        "account_kind": frozenset({"total", "daily", "round", "task"}),
        "settlement_kind": frozenset({"primary", "additional"}),
    }
    if name in {"gridcrew_model_budget_settlements_total", "gridcrew_model_confirmed_cost_total"}:
        values["currency"] = frozenset({"CNY"})
    labels: dict[str, str] = {}
    resource: dict[str, str] = {}
    for match in matches:
        key = match.group("name")
        try:
            value = json.loads(f'"{match.group("value")}"')
        except ValueError:
            return None
        if key in labels or key in resource:
            return None
        if key in _M2_RESOURCE_LABELS:
            resource[key] = value
        elif key not in expected:
            return None
        elif key == "le":
            if value != "+Inf" and (
                re.fullmatch(r"[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?", value) is None
                or not math.isfinite(float(value))
            ):
                return None
            labels[key] = value
        elif value not in values[key]:
            return None
        else:
            labels[key] = value
    if set(labels) != expected:
        return None
    if resource:
        if (
            set(resource) != _M2_RESOURCE_LABELS
            or resource["job"] != "gridcrew-worker-agent"
            or resource["otel_scope_name"] != "gridcrew"
            or resource["otel_scope_version"] != ""
            or resource["otel_scope_schema_url"] != ""
            or re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", resource["instance"])
            is None
        ):
            return None
        labels["service_name"] = resource["job"]
    return labels


def _parse_labels(value: str) -> dict[str, str]:
    labels: dict[str, str] = {}
    for match in _LABEL.finditer(value):
        name = match.group("name")
        if name not in SAFE_LABELS:
            continue
        decoded = json.loads(f'"{match.group("value")}"')
        if name == "worker_role" and decoded not in {"agent", "tool", "artifact"}:
            continue
        labels[name] = decoded
    return labels
