"""Two source-pinned API infrastructure responses, never public business reads.

This pure adapter has no FastAPI/application import or credential lookup. The
actual API inventory compiles the marker from its real handler; replay checks
the installed code, exact raw body and schema-bound route independently.
"""

from __future__ import annotations

import hashlib
import json
import marshal
import math
import re
from functools import lru_cache
from importlib.util import find_spec
from pathlib import Path
from types import CodeType
from typing import Any
from uuid import UUID

PROFILE = "gridcrew.public-fixed-api-health.v1"
MAX_BYTES = 32768
PATHS = {"/health/live": "live", "/health/ready": "ready"}
RESOURCES = (
    ("gridcrew_observability", "privacy_public_health.py"),
    ("gridcrew_observability", "privacy_http.py"),
    ("gridcrew_observability", "privacy_sealed_host.py"),
    ("gridcrew_api", "app.py"),
    ("gridcrew_api", "runtime.py"),
    ("gridcrew_api", "privacy_http_inventory.py"),
    ("gridcrew_contracts", "health.py"),
    ("gridcrew_contracts", "base.py"),
    ("gridcrew_application", "authorization_capture.py"),
    ("gridcrew_application", "evaluation_privacy_sealed_sources.py"),
    ("gridcrew_application", "evaluation_privacy_operations_replay.py"),
    ("gridcrew_persistence", "database.py"),
    ("gridcrew_object_store", "s3.py"),
    ("gridcrew_temporal_workflows", "worker_profiles.py"),
)
DEPENDENCIES = (
    "postgresql",
    "temporal",
    "s3",
    "otel",
    "worker_agent",
    "worker_tool",
    "worker_artifact",
)


def _raw(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _source(package: str, name: str) -> bytes:
    # Top-level metadata lookup does not import gridcrew_api.__init__/FastAPI.
    spec = find_spec(package)
    roots = tuple(spec.submodule_search_locations or ()) if spec is not None else ()
    if len(roots) != 1:
        raise ValueError("One installed public health source root required")
    path = Path(roots[0]) / name
    if path.is_symlink() or not path.is_file():
        raise ValueError("Regular installed public health source required")
    raw = path.read_bytes()
    if len(raw) > 4194304:
        raise ValueError("Bounded installed public health source required")
    return raw


def verifier_checksum() -> str:
    digest = hashlib.sha256(b"gridcrew.public-fixed-api-health.v1\0")
    for package, name in RESOURCES:
        raw = _source(package, name)
        digest.update(package.encode() + b"/" + name.encode() + b"\0" + raw)
    return digest.hexdigest()


def _code_checksum(code: CodeType) -> str:
    # Portable across clone paths; full bytecode/locations/qualname remain bound.
    return _sha(marshal.dumps(code.replace(co_filename="gridcrew_api/app.py")))


@lru_cache(maxsize=8)
def _handlers(source: bytes) -> dict[str, str]:
    root = compile(source, "gridcrew_api/app.py", "exec")
    result: dict[str, str] = {}

    def visit(code: CodeType) -> None:
        for child in code.co_consts:
            if isinstance(child, CodeType):
                for path, name in PATHS.items():
                    if child.co_qualname == "_register_routes.<locals>." + name:
                        result[path] = _code_checksum(child)
                visit(child)

    visit(root)
    if set(result) != set(PATHS):
        raise ValueError("Exact installed public health handlers required")
    return result


def route_descriptor(route: Any, operation: dict[str, Any]) -> dict[str, Any] | None:
    """Called by the real route inventory, never by a header/client descriptor."""
    path = getattr(route, "path_format", None)
    if path not in PATHS or operation.get("method") != "GET":
        return None
    endpoint = getattr(route, "endpoint", None)
    code = getattr(endpoint, "__code__", None)
    model = getattr(route, "response_model", None)
    if (
        type(route).__name__ != "APIRoute"
        or set(getattr(route, "methods", ())) != {"GET"}
        or getattr(endpoint, "__module__", None) != "gridcrew_api.app"
        or not isinstance(code, CodeType)
        or getattr(model, "__module__", None) != "gridcrew_contracts.health"
        or getattr(model, "__qualname__", None) != "HealthResponse"
        or getattr(getattr(route, "dependant", None), "dependencies", None) != []
        or getattr(route, "dependencies", None) != []
    ):
        return None
    expected = _handlers(_source("gridcrew_api", "app.py"))[path]
    if _code_checksum(code) != expected:
        return None
    return {
        "profile": PROFILE,
        "path": path,
        "handler_checksum": expected,
        "verifier_checksum": verifier_checksum(),
        "response_schema_checksum": operation["response_schema_checksum"],
    }


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate public health body field")
        result[key] = value
    return result


def _nonfinite(_value: str) -> None:
    raise ValueError("Nonfinite public health body number")


def response_proof(
    route: Any,
    status: Any,
    raw: bytes,
    headers: bytes,
    *,
    archived_verifier: str | None = None,
) -> dict[str, Any]:
    """Only the complete fixed two-route health wire language may lack IAM."""
    if (
        not isinstance(route, dict)
        or route.get("path") not in PATHS
        or route.get("method") != "GET"
    ):
        raise ValueError("Only two actual API GET health routes are public fixed responses")
    path = route["path"]
    marker = route.get("public_fixed_response")
    expected = {
        "profile": PROFILE,
        "path": path,
        "handler_checksum": _handlers(_source("gridcrew_api", "app.py"))[path],
        "verifier_checksum": archived_verifier or verifier_checksum(),
        "response_schema_checksum": route.get("response_schema_checksum"),
    }
    if marker != expected or not re.fullmatch(
        "[0-9a-f]{64}", str(expected["response_schema_checksum"])
    ):
        raise ValueError("Actual installed public health source/schema marker required")
    if not isinstance(raw, bytes) or not 1 <= len(raw) <= MAX_BYTES:
        raise ValueError("Complete bounded public health body required")
    value = json.loads(raw, object_pairs_hook=_pairs, parse_constant=_nonfinite)
    fields = {
        "status",
        "service",
        "version",
        "dependencies",
        "correlation_id",
        "trace_id",
        "request_id",
    }
    if (
        not isinstance(value, dict)
        or set(value) != fields
        or value["service"] != "gridcrew-api"
        or value["version"] != "0.0.0"
    ):
        raise ValueError("Exact public API health body fields required")
    for name in ("correlation_id", "request_id"):
        if (
            not isinstance(value[name], str)
            or str(UUID(value[name])) != value[name]
            or not UUID(value[name]).int
        ):
            raise ValueError("Bounded canonical health correlation identifier required")
    if not isinstance(value["trace_id"], str) or not re.fullmatch(
        "[0-9a-f]{32}", value["trace_id"]
    ):
        raise ValueError("Actual health trace identifier required")
    if not isinstance(headers, bytes) or not 1 <= len(headers) <= 16384:
        raise ValueError("Complete bounded actual health response headers required")
    original = json.loads(headers, object_pairs_hook=_pairs, parse_constant=_nonfinite)
    if not isinstance(original, list) or len(original) != 5:
        raise ValueError("Only five actual fixed health response headers are public")
    actual: dict[str, str] = {}
    for pair in original:
        if (
            not isinstance(pair, list)
            or len(pair) != 2
            or any(not isinstance(item, str) for item in pair)
        ):
            raise ValueError("Exact original ASGI header bytes required")
        key, item = (bytes.fromhex(part).decode("ascii") for part in pair)
        key = key.lower()
        if key in actual:
            raise ValueError("Duplicate public health response header")
        actual[key] = item
    if actual != {
        "content-length": str(len(raw)),
        "content-type": "application/json",
        "x-correlation-id": value["correlation_id"],
        "x-request-id": value["request_id"],
        "x-trace-id": value["trace_id"],
    }:
        raise ValueError("Actual health headers differ from the fixed body and identifiers")
    dependencies = value["dependencies"]
    if path == "/health/live":
        if (
            type(status) is not int
            or status != 200
            or value["status"] != "ok"
            or dependencies != []
        ):
            raise ValueError("Exact live infrastructure response required")
    else:
        if not isinstance(dependencies, list) or [
            item.get("name") for item in dependencies if isinstance(item, dict)
        ] != list(DEPENDENCIES):
            raise ValueError("Exact complete native dependency inventory required")
        for item in dependencies:
            if set(item) != {"name", "status", "latency_ms", "message"}:
                raise ValueError("Unknown dependency body field")
            name, state, latency, message = (
                item[key] for key in ("name", "status", "latency_ms", "message")
            )
            messages = {
                "postgresql": {None}
                if state == "ok"
                else {"connection failed", "unexpected probe result"},
                "temporal": {None}
                if state == "ok"
                else {"connection failed", "health check failed"},
                "s3": {None} if state == "ok" else {"bucket unavailable"},
                "otel": {"OTLP exporter configured"},
            }.get(
                name,
                {None}
                if state == "ok"
                else {"Temporal unavailable", "required runtime task queue has no recent poller"},
            )
            if (
                state not in ({"ok"} if name == "otel" else {"ok", "unavailable"})
                or message not in messages
            ):
                raise ValueError("Only fixed infrastructure dependency values are public")
            if name in {"postgresql", "s3"}:
                if type(latency) not in {int, float} or not math.isfinite(latency) or latency < 0:
                    raise ValueError("Actual finite infrastructure latency required")
            elif latency is not None:
                raise ValueError("Unexpected dependency latency")
        overall = (
            "unavailable"
            if any(
                item["status"] == "unavailable" and item["name"] in {"postgresql", "temporal", "s3"}
                for item in dependencies
            )
            else "degraded"
            if any(item["status"] != "ok" for item in dependencies)
            else "ok"
        )
        if (
            type(status) is not int
            or status != (503 if overall == "unavailable" else 200)
            or value["status"] != overall
        ):
            raise ValueError("Health status differs from its actual dependency aggregation")
    return {
        "profile": PROFILE,
        "verifier_checksum": expected["verifier_checksum"],
        "body_bytes": len(raw),
        "body_checksum": _sha(raw),
        "header_bytes": len(headers),
        "header_checksum": _sha(headers),
        "route": route,
        "status": status,
    }
