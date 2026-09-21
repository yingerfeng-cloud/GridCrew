"""Bounded, allowlisted Prometheus exposition query for the M1 operations view."""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from urllib.request import Request, urlopen

METRIC_PREFIXES = (
    "gridcrew_http_server_",
    "gridcrew_authorization_",
    "gridcrew_artifact_",
    "gridcrew_events_",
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
    url: str, *, timeout_seconds: float = 3.0
) -> tuple[PrometheusSample, ...]:
    request = Request(url, headers={"Accept": "text/plain"})  # noqa: S310 - trusted deployment URL
    with urlopen(request, timeout=timeout_seconds) as response:  # noqa: S310
        payload = response.read(1024 * 1024 + 1)
    if len(payload) > 1024 * 1024:
        raise ValueError("metrics response exceeds the one MiB safety limit")
    return parse_gridcrew_metrics(payload.decode("utf-8"))


def parse_gridcrew_metrics(payload: str) -> tuple[PrometheusSample, ...]:
    samples: list[PrometheusSample] = []
    for line in payload.splitlines():
        if not line or line.startswith("#"):
            continue
        match = _SAMPLE.fullmatch(line.strip())
        if match is None:
            continue
        name = match.group("name")
        if not name.startswith(METRIC_PREFIXES):
            continue
        value = float(match.group("value"))
        if not math.isfinite(value):
            continue
        labels = _parse_labels(match.group("labels") or "")
        samples.append(PrometheusSample(name=name, labels=labels, value=value))
        if len(samples) >= 500:
            break
    return tuple(samples)


def _parse_labels(value: str) -> dict[str, str]:
    labels: dict[str, str] = {}
    for match in _LABEL.finditer(value):
        name = match.group("name")
        if name not in SAFE_LABELS:
            continue
        labels[name] = json.loads(f'"{match.group("value")}"')
    return labels
