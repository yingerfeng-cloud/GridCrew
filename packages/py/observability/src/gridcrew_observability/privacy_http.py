"""Private ASGI response/original-authorization observation, never a privacy verdict.

No server, credential, file or database is opened. The controlled host provides
actual app/startup identities, a durable bounded sink and a non-invasive observer.
Original ASGI messages, authorization decisions and exceptions are not replaced.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from gridcrew_observability.privacy_public_health import MAX_BYTES, response_proof

Sink = Callable[[str, dict[str, Any], bytes], None]
InventoryReader = Callable[[Any], tuple[dict[str, Any], dict[int, list[dict[str, Any]]]]]
MAX_ROUTES = 2048
MAX_INVENTORY_BYTES = 8 * 1024 * 1024
MAX_BODY_BYTES = 8 * 1024 * 1024
MAX_WINDOW_BYTES = 128 * 1024 * 1024
MAX_CHUNKS = 8192
MAX_EXCHANGES = 4096
MAX_AUTH_BYTES = 4 * 1024 * 1024
_EXCHANGE: ContextVar[str | None] = ContextVar("gridcrew_native_http_exchange", default=None)
_SECRET_SEGMENTS = frozenset(
    {
        "auth",
        "oauth",
        "oidc",
        "login",
        "logout",
        "callback",
        "session",
        "sessions",
        "token",
        "tokens",
        "credential",
        "credentials",
        "secret",
        "secrets",
        "password",
        "passwords",
    }
)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def current_native_http_exchange() -> str | None:
    """The observer's server-generated identity for this executing ASGI request."""
    return _EXCHANGE.get()


def csrf_response_route(route: Mapping[str, Any]) -> bool:
    """Older inventories omit the response-model marker on these two identity operations."""
    return route.get("returns_csrf_token") is True or (route.get("method"), route.get("path")) in (
        ("GET", "/api/v1/me"),
        ("PUT", "/api/v1/me/selected-tenant"),
    )


def _raw(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _checksum(value: str) -> None:
    if len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
        raise ValueError("exact source/descriptor/scope/plan checksum required")


class PrivacyHTTP:
    def __init__(
        self,
        app: Any,
        sink: Sink,
        auth_observer_factory: Callable[[], Any],
        *,
        inventory_reader: InventoryReader,
        epoch: str,
        source_checksum: str,
        descriptor_checksum: str,
        enabled: bool = False,
        sensitive_routes: tuple[tuple[str, str], ...] = (),
    ) -> None:
        if enabled is not True:
            raise ValueError("HTTP original observation is disabled")
        if not callable(inventory_reader):
            raise ValueError("server-owned actual routing inventory reader required")
        if str(UUID(epoch)) != epoch or not UUID(epoch).int:
            raise ValueError("actual startup epoch required")
        _checksum(source_checksum)
        _checksum(descriptor_checksum)
        self.app, self.sink, self.auth_factory = app, sink, auth_observer_factory
        self.inventory_reader = inventory_reader
        self.binding = {
            "epoch": epoch,
            "app_instance": str(uuid4()),
            "source_checksum": source_checksum,
            "descriptor_checksum": descriptor_checksum,
        }
        self.sensitive_routes = frozenset(sensitive_routes)
        self.lock = threading.RLock()
        self.window: dict[str, Any] | None = None
        self.last_closed: dict[str, Any] | None = None
        self.inventory: dict[str, Any] | None = None
        self.routes: dict[int, list[dict[str, Any]]] = {}
        self.gaps: set[str] = set()
        self.active: dict[str, dict[str, Any]] = {}
        self.exchanges: list[dict[str, Any]] = []
        self.total_bytes = self.sequence = 0
        self.runs: set[str] = set()

    def _emit(self, kind: str, row: dict[str, Any], raw: bytes = b"") -> bool:
        try:
            self.sink(kind, {**self.binding, **row}, raw)
            return True
        except Exception:
            with self.lock:
                self.gaps.add("sink_failed")
            return False

    def _same_routes(self) -> bool:
        try:
            current, originals = self.inventory_reader(self.app)
            valid = current == self.inventory and set(originals) == set(self.routes)
        except Exception:
            valid = False
        if not valid:
            self.gaps.add("routing_inventory_changed_or_unavailable")
        return valid

    def open_window(self, run_id: str, plan_checksum: str, scope_checksum: str) -> dict[str, Any]:
        with self.lock:
            if self.window is not None or self.active or run_id in self.runs:
                raise ValueError("fresh quiescent HTTP Run window required")
            if str(UUID(run_id)) != run_id or not UUID(run_id).int:
                raise ValueError("actual Run required")
            _checksum(plan_checksum)
            _checksum(scope_checksum)
            self.inventory, self.routes = self.inventory_reader(self.app)
            self.runs.add(run_id)
            self.gaps, self.exchanges, self.total_bytes = set(), [], 0
            self.window = {
                **self.binding,
                "run_id": run_id,
                "plan_checksum": plan_checksum,
                "scope_checksum": scope_checksum,
                "opened_at": _now(),
                "route_inventory": self.inventory,
                "sensitive_routes": sorted(self.sensitive_routes),
                "opening_sequence": self.sequence,
            }
            if not self._emit("http_opening", self.window, _raw(self.inventory)):
                raise ValueError("durable actual route inventory required before dispatch")
            return dict(self.window)

    def close_window(self) -> dict[str, Any]:
        with self.lock:
            if self.window is None:
                raise ValueError("actual HTTP opening required")
            self._same_routes()
            if self.active:
                self.gaps.add("http_exchanges_still_active")
            result = {
                **self.window,
                "closed_at": _now(),
                "closing_sequence": self.sequence,
                "response_body_bytes": self.total_bytes,
                "exchanges": list(self.exchanges),
                "active_exchange_ids": sorted(self.active),
                "gaps": sorted(self.gaps),
                "response_capture_consistent": not self.gaps,
                "scope_completeness_claimed": False,
                "independent_requirements": [
                    "route_inventory_and_startup_provenance",
                    "original_scope_and_response_authorization",
                    "M1_current_IAM_reread",
                    "client_delivery_and_all_source_privacy_verifier",
                ],
            }
            if not self._emit("http_closing", result):
                result["gaps"] = sorted(self.gaps)
                result["response_capture_consistent"] = False
            self.window = None
            self.last_closed = dict(result)
            return result

    def inspect_window(self, run_id: str) -> dict[str, Any]:
        """Recheck the latest closed window; the durable closing is never rewritten.

        Late exchanges invalidate its current consistency. A previous window is
        unavailable after another opening; it cannot be treated as a fresh proof.
        """
        with self.lock:
            if (
                self.window is not None
                or self.last_closed is None
                or self.last_closed["run_id"] != run_id
            ):
                raise ValueError("latest closed HTTP Run window required")
            self._same_routes()
            result = {
                **self.binding,
                "run_id": run_id,
                "closing_sequence": self.last_closed["closing_sequence"],
                "observed_sequence": self.sequence,
                "active_exchange_ids": sorted(self.active),
                "gaps": sorted(self.gaps),
                "response_capture_consistent": not self.gaps and not self.active,
                "scope_completeness_claimed": False,
            }
            if not self._emit("http_window_inspection", result):
                result["gaps"] = sorted(self.gaps)
                result["response_capture_consistent"] = False
            return result

    def _resolve(self, scope: dict[str, Any], row: dict[str, Any]) -> bool:
        choices = self.routes.get(id(scope.get("route")), [])
        method = scope.get("method")
        matches = [r for r in choices if method in r["methods"]]
        if len(matches) != 1:
            row["gaps"].add("resolved_route_unbound")
            return False
        route = matches[0]
        actual_route = scope["route"]
        actual_path = getattr(actual_route, "path_format", getattr(actual_route, "path", None))
        if (
            actual_path != route["local_path"]
            or sorted(getattr(actual_route, "methods", ()) or ()) != route["methods"]
        ):
            row["gaps"].add("resolved_route_changed")
            row["suppress_body"] = True
            return False
        operation = next(o for o in route["operations"] if o["method"] == method)
        resolved = {
            "member_id": route["member_id"],
            "path": route["path"],
            "method": method,
            **operation,
        }
        if row.get("route") is not None and row["route"] != resolved:
            row["gaps"].add("resolved_route_changed")
        row["route"] = resolved
        if operation["operation_id"] is None or operation["response_schema_checksum"] is None:
            row["gaps"].add("route_response_schema_unavailable")
        segments = set(re.split(r"[/_.-]+", route["path"].lower()))
        if (
            csrf_response_route(resolved)
            or segments & _SECRET_SEGMENTS
            or (route["path"], method) in self.sensitive_routes
        ):
            row["suppress_body"] = True
            row["gaps"].add("credential_route_body_excluded")
        return True

    def _begin_exchange(self) -> dict[str, Any] | None:
        # Opening/closing and physical exchange registration share this lock:
        # close cannot seal an exchange between its binding lookup and registration.
        with self.lock:
            window = self.window
            after_closing = window is None and self.last_closed is not None
            if after_closing:
                window = self.last_closed
                self.gaps.add("http_after_window_closing")
            if window is None:
                return None
            self.sequence += 1
            exchange = str(uuid4())
            row: dict[str, Any] = {
                "exchange_id": exchange,
                "sequence": self.sequence,
                "run_id": window["run_id"],
                "plan_checksum": window["plan_checksum"],
                "scope_checksum": window["scope_checksum"],
                "after_window_closing": after_closing,
                "started_at": _now(),
                "status": None,
                "route": None,
                "body_bytes": 0,
                "archived_bytes": 0,
                "chunks": 0,
                "body_eof": False,
                "body_eof_sent": False,
                "disconnect_observed": False,
                "suppress_body": False,
                "gaps": set(),
            }
            if after_closing:
                row["gaps"].add("http_after_window_closing")
                self._emit(
                    "http_late_exchange",
                    {
                        "exchange_id": exchange,
                        "run_id": row["run_id"],
                        "closing_sequence": window["closing_sequence"],
                        "observed_sequence": self.sequence,
                        "gap": "http_after_window_closing",
                    },
                )
            if len(self.exchanges) + len(self.active) >= MAX_EXCHANGES:
                row["gaps"].add("exchange_bound_reached")
                row["suppress_body"] = True
            if not self._same_routes():
                row["gaps"].add("routing_inventory_changed_or_unavailable")
                row["suppress_body"] = True
            self.active[exchange] = row
            return row

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            if self.window is not None and scope.get("type") != "lifespan":
                self.gaps.add("non_http_exchange_unobserved")
            await self.app(scope, receive, send)
            return
        row = self._begin_exchange()
        if row is None:
            # Pre-opening startup traffic has no Run proof identity.
            await self.app(scope, receive, send)
            return
        exchange = row["exchange_id"]
        public_body: list[bytes] = []
        public_headers: bytes | None = None
        correlations = [
            value for key, value in scope.get("headers", ()) if key.lower() == b"x-request-id"
        ]
        if len(correlations) > 16 or any(
            not isinstance(v, bytes) or len(v) > 1024 for v in correlations
        ):
            row["gaps"].add("client_correlation_bound_reached")
        elif correlations:
            row["client_correlation_checksum"] = _sha(_raw([_sha(v) for v in correlations]))
        self._emit("http_exchange_start", {k: v for k, v in row.items() if k != "gaps"})

        async def observed_receive() -> dict[str, Any]:
            message: dict[str, Any] = await receive()
            if message.get("type") == "http.disconnect":
                row["disconnect_observed"] = True
                if not row["body_eof_sent"]:
                    row["gaps"].add("client_disconnect")
                self._emit(
                    "http_disconnect_observed",
                    {
                        "exchange_id": exchange,
                        "run_id": row["run_id"],
                        "after_response_eof_sent": row["body_eof_sent"],
                    },
                )
            return message

        async def observed_send(message: dict[str, Any]) -> None:
            nonlocal public_headers
            kind = message.get("type")
            resolved = self._resolve(scope, row)
            if kind == "http.response.start":
                if not self._same_routes():
                    row["gaps"].add("routing_inventory_changed_or_unavailable")
                    row["suppress_body"] = True
                if row["status"] is not None:
                    row["gaps"].add("duplicate_response_start")
                status = message.get("status")
                row["status"] = status if type(status) is int and 100 <= status <= 599 else None
                if row["status"] is None:
                    row["gaps"].add("response_status_invalid")
                headers = message.get("headers", ())
                locations = [v for k, v in headers if k.lower() == b"location"]
                # The normal create-Run 202 response points to this exact owned
                # Run. Redirects, credentials and every other Location stay opaque.
                run_location = (
                    row["status"] == 202
                    and (row.get("route") or {}).get("path")
                    == "/api/v1/employee-releases/{release_id}/evaluation-runs"
                    and (row.get("route") or {}).get("method") == "POST"
                    and locations == [f"/api/v1/evaluation-runs/{row['run_id']}".encode()]
                )
                if any(k.lower() == b"set-cookie" for k, _ in headers) or (
                    locations and not run_location
                ):
                    row["suppress_body"] = True
                    row["gaps"].add("credential_response_body_excluded")
                if (row.get("route") or {}).get("public_fixed_response") is not None and not row[
                    "suppress_body"
                ]:
                    try:
                        original = [
                            [key.hex(), value.hex()] for key, value in message.get("headers", ())
                        ]
                        raw_headers = _raw(original)
                        if len(raw_headers) > 16384:
                            raise ValueError("Public response header bound")
                        public_headers = raw_headers
                    except (ValueError, TypeError, AttributeError):
                        row["gaps"].add("public_response_headers_unavailable")
                self._emit(
                    "http_response_start",
                    {
                        "exchange_id": exchange,
                        "status": row["status"],
                        "route": row["route"],
                        "body_excluded": row["suppress_body"],
                    },
                )
            elif kind == "http.response.body":
                raw = message.get("body", b"")
                if not isinstance(raw, bytes):
                    row["gaps"].add("response_body_type_invalid")
                else:
                    if (row.get("route") or {}).get("public_fixed_response") is not None:
                        if row["body_bytes"] + len(raw) <= MAX_BYTES:
                            public_body.append(raw)
                        else:
                            row["gaps"].add("public_fixed_response_bound_reached")
                    start = row["body_bytes"]
                    row["body_bytes"] += len(raw)
                    row["chunks"] += 1
                    with self.lock:
                        self.total_bytes += len(raw)
                        within = (
                            row["body_bytes"] <= MAX_BODY_BYTES
                            and self.total_bytes <= MAX_WINDOW_BYTES
                            and row["chunks"] <= MAX_CHUNKS
                        )
                    if not within:
                        row["gaps"].add("response_capture_bound_reached")
                    if row["body_eof"] or row["status"] is None:
                        row["gaps"].add("response_protocol_unbound")
                    metadata = {
                        "exchange_id": exchange,
                        "run_id": row["run_id"],
                        "plan_checksum": row["plan_checksum"],
                        "scope_checksum": row["scope_checksum"],
                        "route": row["route"],
                        "status": row["status"],
                        "sequence": row["chunks"],
                        "start_offset": start,
                        "end_offset": row["body_bytes"],
                        "bytes": len(raw),
                        "more_body": message.get("more_body", False),
                    }
                    if resolved and within and not row["suppress_body"]:
                        metadata["sha256"] = _sha(raw)
                        if self._emit("http_response_chunk", metadata, raw):
                            row["archived_bytes"] += len(raw)
                        else:
                            row["gaps"].add("response_chunk_not_archived")
                    else:
                        self._emit("http_response_body_excluded", metadata)
                    if message.get("more_body", False) is False:
                        row["body_eof"] = True
            else:
                row["gaps"].add("response_extension_or_unknown_message")
            try:
                await send(message)
            except BaseException:
                row["gaps"].add("ASGI_send_failed")
                raise
            if kind == "http.response.body" and message.get("more_body", False) is False:
                # ASGI downstream acceptance is a separate event from the
                # attempted final body archived above; it is not client delivery.
                row["body_eof_sent"] = True
                self._emit(
                    "http_response_eof_sent",
                    {
                        "exchange_id": exchange,
                        "run_id": row["run_id"],
                        "body_bytes": row["body_bytes"],
                        "archived_bytes": row["archived_bytes"],
                    },
                )

        observer: Any = None
        manager: Any = None
        error: BaseException | None = None
        entered = False
        token = _EXCHANGE.set(exchange)
        try:
            try:
                manager = self.auth_factory()
                observer = manager.__enter__()
                entered = True
            except Exception:
                row["gaps"].add("authorization_observer_enter_failed")
            await self.app(scope, observed_receive, observed_send)
        except BaseException as failure:
            error = failure
            row["gaps"].add("ASGI_application_exception")
            row["exception_type"] = type(failure).__name__[:128]
        finally:
            _EXCHANGE.reset(token)
            if entered:
                try:
                    check_count = observer.check_count
                    # The actual capture cannot construct an empty IAM envelope.
                    # A zero-check health response uses separate source proof;
                    # it must not call envelope() and manufacture an IAM gap.
                    envelope = observer.envelope() if check_count else None
                    unavailable_codes = sorted(observer.unavailable_codes)
                    if (
                        type(check_count) is not int
                        or not 0 <= check_count <= 8192
                        or len(unavailable_codes) > 32
                        or any(
                            not isinstance(code, str)
                            or not re.fullmatch(r"[a-z][a-z0-9_.]{0,127}", code)
                            for code in unavailable_codes
                        )
                    ):
                        raise ValueError("actual bounded authorization observation required")
                    self._emit(
                        "http_authorization_observation",
                        {
                            "exchange_id": exchange,
                            "check_count": check_count,
                            "unavailable_codes": unavailable_codes,
                            "envelope_available": envelope is not None,
                        },
                    )
                    if unavailable_codes:
                        row["gaps"].add("authorization_observation_incomplete")
                    if envelope is None:
                        if (
                            check_count != 0
                            or unavailable_codes
                            or row["gaps"]
                            or error is not None
                        ):
                            raise ValueError("actual authorization envelope unavailable")
                        if public_headers is None:
                            raise ValueError("Original public response headers unavailable")
                        if not self._emit(
                            "http_public_response_headers",
                            {
                                "exchange_id": exchange,
                                "run_id": row["run_id"],
                                "route": row["route"],
                                "status": row["status"],
                                "checksum": _sha(public_headers),
                                "bytes": len(public_headers),
                            },
                            public_headers,
                        ):
                            raise ValueError("Durable public response headers required")
                        proof = response_proof(
                            row["route"], row["status"], b"".join(public_body), public_headers
                        )
                        if not row["body_eof_sent"] or proof["body_bytes"] != row["archived_bytes"]:
                            raise ValueError("Complete fixed public response original required")
                        if not self._emit(
                            "http_public_fixed_response",
                            {"exchange_id": exchange, "run_id": row["run_id"], **proof},
                        ):
                            row["gaps"].add("public_fixed_response_original_unavailable")
                    else:
                        document = envelope.model_dump(mode="json")
                        raw = _raw(document)
                        if (
                            len(raw) > MAX_AUTH_BYTES
                            or len(document.get("checks", ())) != check_count
                        ):
                            raise ValueError("bounded actual authorization observer required")
                        if not self._emit(
                            "http_original_authorizations",
                            {
                                "exchange_id": exchange,
                                "run_id": row["run_id"],
                                "checksum": _sha(raw),
                                "bytes": len(raw),
                            },
                            raw,
                        ):
                            row["gaps"].add("authorization_original_not_archived")
                except Exception:
                    row["gaps"].add("authorization_original_unavailable")
                try:
                    manager.__exit__(
                        type(error) if error else None,
                        error,
                        error.__traceback__ if error else None,
                    )
                except Exception:
                    row["gaps"].add("authorization_observer_exit_failed")
            if (
                not row["body_eof"]
                or not row["body_eof_sent"]
                or row["body_bytes"] != row["archived_bytes"]
            ):
                row["gaps"].add("response_body_incomplete_or_excluded")
            self._resolve(scope, row)
            with self.lock:
                self._same_routes()
                self.gaps.update(row["gaps"])
                row["gaps"] = sorted(row["gaps"])
                row["finished_at"] = _now()
                self.active.pop(exchange, None)
                if len(self.exchanges) < MAX_EXCHANGES:
                    self.exchanges.append(dict(row))
                self._emit("http_exchange_end", row)
        if error is not None:
            raise error
