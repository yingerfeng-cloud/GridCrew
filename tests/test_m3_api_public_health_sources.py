"""Actual API ASGI routes and observers, with memory runtime/protocol ports.

No lifespan, listener, SDK client, SQL, provider credential or service is started.
These source tests are not live privacy or M3 acceptance.
"""

from __future__ import annotations

import asyncio
import copy
import json
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from fastapi import FastAPI
from gridcrew_api.app import create_app
from gridcrew_api.privacy_http_inventory import route_inventory
from gridcrew_application.authorization_capture import observe_authorizations
from gridcrew_application.evaluation_privacy_sealed_sources import (
    _has_verified_public_http_response,
)
from gridcrew_config import Settings
from gridcrew_contracts.health import (
    DependencyName,
    DependencyStatus,
    HealthResponse,
    ServiceStatus,
)
from gridcrew_observability import privacy_public_health
from gridcrew_observability.privacy_http import PrivacyHTTP
from gridcrew_observability.privacy_sealed_host import decode_sealed_http
from opentelemetry.trace import NoOpTracer


class Metric:
    def add(self, *_args: Any, **_kwargs: Any) -> None:
        pass

    def record(self, *_args: Any, **_kwargs: Any) -> None:
        pass


def dependencies(problem: str | None = None) -> list[DependencyStatus]:
    rows = [
        DependencyStatus(name=DependencyName.POSTGRESQL, status=ServiceStatus.OK, latency_ms=1.2),
        DependencyStatus(name=DependencyName.TEMPORAL, status=ServiceStatus.OK),
        DependencyStatus(name=DependencyName.S3, status=ServiceStatus.OK, latency_ms=2.3),
        DependencyStatus(
            name=DependencyName.OTEL, status=ServiceStatus.OK, message="OTLP exporter configured"
        ),
        *[
            DependencyStatus(name=name, status=ServiceStatus.OK)
            for name in (
                DependencyName.WORKER_AGENT,
                DependencyName.WORKER_TOOL,
                DependencyName.WORKER_ARTIFACT,
            )
        ],
    ]
    if problem == "storage":
        rows[2] = DependencyStatus(
            name=DependencyName.S3,
            status=ServiceStatus.UNAVAILABLE,
            latency_ms=3,
            message="bucket unavailable",
        )
    elif problem == "worker":
        rows[-1] = DependencyStatus(
            name=DependencyName.WORKER_ARTIFACT,
            status=ServiceStatus.UNAVAILABLE,
            message="required runtime task queue has no recent poller",
        )
    elif problem == "private_message":
        rows[0] = DependencyStatus(
            name=DependencyName.POSTGRESQL,
            status=ServiceStatus.UNAVAILABLE,
            latency_ms=3,
            message="synthetic-private-database-detail",
        )
    return rows


def actual_app(problem: str | None = None, *, maintenance: bool = False) -> FastAPI:
    # Explicit software configuration, never BaseSettings environment/dotenv I/O.
    settings = Settings.model_construct(
        service_name="gridcrew-api", api_maintenance_mode=maintenance
    )

    async def current_dependencies() -> list[DependencyStatus]:
        return dependencies(problem)

    runtime = SimpleNamespace(
        dependencies=current_dependencies,
        observability=SimpleNamespace(
            tracer=NoOpTracer(),
            request_counter=Metric(),
            request_duration_ms=Metric(),
            authorization_counter=Metric(),
        ),
    )
    app = create_app(settings, runtime_override=cast(Any, runtime))
    app.state.runtime = runtime
    return app


def capture(
    app: Any,
    *,
    window: tuple[str, str] | None = None,
) -> tuple[PrivacyHTTP, list[Any]]:
    rows: list[Any] = []
    source = PrivacyHTTP(
        app,
        lambda kind, meta, raw: rows.append((kind, copy.deepcopy(meta), raw)),
        lambda: observe_authorizations(max_checks=8192),
        inventory_reader=route_inventory,
        epoch=str(uuid4()),
        source_checksum="a" * 64,
        descriptor_checksum="b" * 64,
        enabled=True,
    )
    run_id, plan_checksum = window or (str(uuid4()), "c" * 64)
    source.open_window(run_id, plan_checksum, "d" * 64)
    return source, rows


async def exchange(source: PrivacyHTTP, path: str, headers: list[Any] | None = None) -> list[Any]:
    first = True
    sent: list[Any] = []

    async def receive() -> dict[str, Any]:
        nonlocal first
        if first:
            first = False
            return {"type": "http.request", "body": b"", "more_body": False}
        await asyncio.Event().wait()
        raise AssertionError("no synthetic client disconnect is issued")

    async def send(message: dict[str, Any]) -> None:
        sent.append(copy.deepcopy(message))

    await source(
        {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.4"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "root_path": "",
            "headers": headers or [],
            "server": ("127.0.0.1", 8000),
            "client": ("127.0.0.1", 12345),
        },
        receive,
        send,
    )
    source.close_window()
    return sent


@pytest.mark.parametrize(
    ("path", "problem", "status"),
    [
        ("/health/live", None, 200),
        ("/health/ready", None, 200),
        ("/health/ready", "storage", 503),
        ("/health/ready", "worker", 200),
    ],
)
async def test_real_health_routes_have_independent_fixed_proof_without_fabricated_iam(
    path: str, problem: str | None, status: int
) -> None:
    source, rows = capture(actual_app(problem))
    sent = await exchange(source, path)
    assert (
        next(message["status"] for message in sent if message["type"] == "http.response.start")
        == status
    )
    raw = b"".join(
        message.get("body", b"") for message in sent if message["type"] == "http.response.body"
    )
    assert b"".join(raw for kind, _meta, raw in rows if kind == "http_response_chunk") == raw
    assert not any(kind == "http_original_authorizations" for kind, _, _ in rows)
    observation = next(meta for kind, meta, _ in rows if kind == "http_authorization_observation")
    assert observation["check_count"] == 0 and observation["envelope_available"] is False
    assert len([kind for kind, _, _ in rows if kind == "http_public_fixed_response"]) == 1
    headers = next(raw for kind, _, raw in rows if kind == "http_public_response_headers")
    pairs = [(bytes.fromhex(key), bytes.fromhex(value)) for key, value in json.loads(headers)]
    assert pairs == next(
        message["headers"] for message in sent if message["type"] == "http.response.start"
    )
    report = decode_sealed_http(rows)
    assert not report.unavailable_codes and not report.violations
    assert _has_verified_public_http_response(report)
    assert source.last_closed is not None
    assert not source.last_closed["gaps"]


@pytest.mark.parametrize("same_window", [True, False])
async def test_archived_health_verifier_is_limited_to_the_registered_window(
    monkeypatch: pytest.MonkeyPatch, same_window: bool
) -> None:
    run_id = "78dca724-3a75-5c7f-a118-770b36e77f6d"
    plan_checksum = "c842b7c9cbc4204307fac38d683b05a27a1e8c9d3766b72d219725a632d282f5"
    archived = "5ce71a63b9686bdf99539943039cadb8fb923b8d8129b021a44ffc23fa5968f2"
    with monkeypatch.context() as prior:
        prior.setattr(privacy_public_health, "verifier_checksum", lambda: archived)
        source, rows = capture(
            actual_app(), window=(run_id if same_window else str(uuid4()), plan_checksum)
        )
        await exchange(source, "/health/live")
    report = decode_sealed_http(rows)
    assert _has_verified_public_http_response(report) is same_window
    if not same_window:
        assert "http_public_fixed_response_original_differs" in report.unavailable_codes


async def test_request_header_secret_is_retained_in_real_output_but_never_public_proof() -> None:
    source, rows = capture(actual_app())
    sent = await exchange(
        source, "/health/live", [(b"x-request-id", b"synthetic-private-correlation")]
    )
    assert b"synthetic-private-correlation" in b"".join(
        message.get("body", b"") for message in sent
    )
    assert not any(kind == "http_public_fixed_response" for kind, _, _ in rows)
    report = decode_sealed_http(rows)
    assert report.unavailable_codes and not _has_verified_public_http_response(report)


async def test_dependency_private_message_is_not_classified_as_fixed_public_content() -> None:
    source, rows = capture(actual_app("private_message"))
    sent = await exchange(source, "/health/ready")
    assert b"synthetic-private-database-detail" in b"".join(
        message.get("body", b"") for message in sent
    )
    assert decode_sealed_http(rows).unavailable_codes
    assert not any(kind == "http_public_fixed_response" for kind, _, _ in rows)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("X-Unregistered-Secret", "synthetic-private-header"),
        ("X-Request-ID", "11111111-1111-4111-8111-111111111111"),
        ("Content-Length", "1"),
        ("Content-Type", "text/plain"),
    ],
)
async def test_actual_health_middleware_unknown_response_header_cannot_borrow_public_proof(
    name: str, value: str
) -> None:
    app = actual_app()

    @app.middleware("http")
    async def extra_header(request: Any, call_next: Any) -> Any:
        response = await call_next(request)
        response.headers[name] = value
        return response

    source, rows = capture(app)
    sent = await exchange(source, "/health/live")
    start = next(message for message in sent if message["type"] == "http.response.start")
    assert (name.lower().encode(), value.encode()) in start["headers"]
    report = decode_sealed_http(rows)
    assert report.unavailable_codes and not _has_verified_public_http_response(report)


@pytest.mark.parametrize("path", ["/openapi.json", "/auth/login"])
async def test_other_public_or_sensitive_routes_do_not_receive_fixed_read_exception(
    path: str,
) -> None:
    source, rows = capture(actual_app(maintenance=True))
    await exchange(source, path)
    assert not any(kind == "http_public_fixed_response" for kind, _, _ in rows)
    assert decode_sealed_http(rows).unavailable_codes


@pytest.mark.parametrize(
    "damage", ["missing", "source_pin", "body_pin", "check_count", "headers_missing", "headers_pin"]
)
async def test_replay_independently_rejects_changed_or_missing_public_original(damage: str) -> None:
    source, rows = capture(actual_app())
    await exchange(source, "/health/live")
    if damage in {"missing", "headers_missing"}:
        excluded = (
            "http_public_fixed_response" if damage == "missing" else "http_public_response_headers"
        )
        rows[:] = [row for row in rows if row[0] != excluded]
    else:
        for kind, meta, _ in rows:
            if kind == "http_public_fixed_response":
                if damage == "source_pin":
                    meta["verifier_checksum"] = "0" * 64
                elif damage == "body_pin":
                    meta["body_checksum"] = "0" * 64
                elif damage == "headers_pin":
                    meta["header_checksum"] = "0" * 64
            elif damage == "check_count" and kind == "http_authorization_observation":
                meta["check_count"] = 1
    report = decode_sealed_http(rows)
    assert report.unavailable_codes and not _has_verified_public_http_response(report)


async def test_health_path_with_another_handler_has_no_server_owned_marker() -> None:
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)

    async def different() -> HealthResponse:
        raise AssertionError("only inventory is inspected")

    app.get("/health/live", response_model=HealthResponse)(different)
    inventory, _ = route_inventory(app)
    assert "public_fixed_response" not in inventory["routes"][0]["operations"][0]


@pytest.mark.parametrize(
    "damage", ["extra_field", "duplicate_field", "status", "service", "nonfinite"]
)
async def test_public_body_verifier_rejects_extra_ambiguous_or_nonfixed_wire(damage: str) -> None:
    source, rows = capture(actual_app())
    await exchange(source, "/health/live")
    route = next(meta["route"] for kind, meta, _ in rows if kind == "http_public_fixed_response")
    raw = b"".join(raw for kind, _meta, raw in rows if kind == "http_response_chunk")
    value = json.loads(raw)
    headers = next(raw for kind, _, raw in rows if kind == "http_public_response_headers")
    if damage == "duplicate_field":
        raw = raw[:-1] + b',"service":"gridcrew-api"}'
    elif damage == "nonfinite":
        raw = raw[:-1] + b',"extra":NaN}'
    else:
        if damage == "extra_field":
            value["private"] = "synthetic-private-body"
        elif damage == "service":
            value["service"] = "synthetic-private-service"
        else:
            value["status"] = "unavailable"
        raw = json.dumps(value).encode()
    with pytest.raises(ValueError):
        privacy_public_health.response_proof(route, 200, raw, headers)
