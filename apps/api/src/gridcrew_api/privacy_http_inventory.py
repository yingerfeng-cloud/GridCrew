"""Actual FastAPI route/OpenAPI inventory for a server-owned HTTP observer.

The observation package accepts an injected reader and has no FastAPI dependency.
This reader rebuilds the complete current routing schema on every invocation.
"""

import hashlib
import json
from typing import Any

from gridcrew_observability.privacy_http import MAX_INVENTORY_BYTES, MAX_ROUTES
from gridcrew_observability.privacy_public_health import route_descriptor


def _raw(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def route_inventory(app: Any) -> tuple[dict[str, Any], dict[int, list[dict[str, Any]]]]:
    """Read the actual route table and rebuild schemas, bypassing app.openapi cache."""
    from fastapi.openapi.utils import get_openapi

    flat: list[tuple[Any, str]] = []

    def visit(routes: Any, prefix: str = "", depth: int = 0) -> None:
        if depth > 8:
            raise ValueError("bounded actual route tree required")
        for route in routes:
            if len(flat) >= MAX_ROUTES:
                raise ValueError("actual route inventory exceeds its bound")
            path = getattr(route, "path_format", getattr(route, "path", None))
            if not isinstance(path, str) or not path.startswith("/") or len(path) > 1024:
                raise ValueError("actual route template required")
            full = prefix.rstrip("/") + path
            flat.append((route, full))
            children = getattr(route, "routes", None)
            if children:
                visit(children, prefix.rstrip("/") + getattr(route, "path", path), depth + 1)

    visit(app.routes)
    # get_openapi keys operations by local path/method. Repeated keys would
    # overwrite an earlier actual route (including colliding mounted paths),
    # hiding changes to the route the router may actually select.
    operation_keys: set[tuple[str, str]] = set()
    for route, _ in flat:
        local_path = getattr(route, "path_format", getattr(route, "path", ""))
        for method in getattr(route, "methods", ()) or ():
            key = (local_path, method)
            if key in operation_keys:
                raise ValueError("ambiguous actual route OpenAPI binding")
            operation_keys.add(key)
    document = get_openapi(
        title="GridCrew private route inventory", version="1", routes=[route for route, _ in flat]
    )
    components = document.get("components", {})
    rows: list[dict[str, Any]] = []
    originals: dict[int, list[dict[str, Any]]] = {}
    for number, (route, path) in enumerate(flat, 1):
        methods = sorted(getattr(route, "methods", ()) or ())
        local_path = getattr(route, "path_format", getattr(route, "path", ""))
        operations = []
        for method in methods:
            operation = document.get("paths", {}).get(local_path, {}).get(method.lower())
            operations.append(
                {
                    "method": method,
                    "operation_id": operation.get("operationId") if operation else None,
                    "response_schema_checksum": _sha(
                        _raw({"responses": operation.get("responses"), "components": components})
                    )
                    if operation
                    else None,
                }
            )
            if "csrf_token" in getattr(getattr(route, "response_model", None), "model_fields", {}):
                operations[-1]["returns_csrf_token"] = True
            public = route_descriptor(route, operations[-1])
            if public is not None:
                operations[-1]["public_fixed_response"] = public
        row = {
            "ordinal": number,
            "path": path,
            "local_path": local_path,
            "methods": methods,
            "operations": operations,
            "route_kind": type(route).__name__,
        }
        row["member_id"] = _sha(_raw(row))
        rows.append(row)
        originals.setdefault(id(route), []).append(row)
    inventory = {
        "profile": "gridcrew.private-http-routing.v1",
        "routes": rows,
        "components_checksum": _sha(_raw(components)),
    }
    content = _raw(inventory)
    if len(content) > MAX_INVENTORY_BYTES:
        raise ValueError("complete route inventory exceeds its byte bound")
    return {**inventory, "checksum": _sha(content)}, originals
