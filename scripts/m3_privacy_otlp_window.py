"""Authenticated live OTLP prefix controls for the existing owned receiver.

Import performs no I/O. Only the prepared launcher installs these handlers on
its existing receiver; the old receiver mode and bootstrap sources stay intact.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import threading
from collections.abc import Mapping
from typing import Any, Protocol
from uuid import UUID

import grpc  # type: ignore[import-untyped]

PREFIX = "x-gridcrew-otlp-"
SERVICE = "gridcrew.private.sources.v1.OtlpWindow"
# Same finite envelope as the independent receiver manifest; requests stay 4 KiB.
MAX_CONTROL_RESPONSE_BYTES = 16 * 1024 * 1024


class OwnedReceiver(Protocol):
    token: str
    instance: str

    def receive(self, kind: str, raw: bytes, context: Any) -> Any: ...
    def store_window(self, phase: str, document: dict[str, Any]) -> None: ...


class OwnedOtlpWindows:
    """Wrap actual Receiver.receive; data and prefix controls share one lock."""

    def __init__(self, receiver: OwnedReceiver, publisher_instance: str) -> None:
        self.receiver = receiver
        self.publisher = str(UUID(publisher_instance))
        if not UUID(self.publisher).int:
            raise ValueError("The actual publisher instance is required")
        self.lock = threading.RLock()
        self.window: dict[str, Any] | None = None
        self.closed: dict[str, Any] | None = None
        self.sequence = self.bytes = 0
        self.failures = self.rejected = 0
        self.requests: list[dict[str, Any]] = []
        self.poison: set[str] = set()

    def _authenticate(self, context: Any) -> None:
        pairs = [
            (k, v) for k, v in context.invocation_metadata() if k == "x-gridcrew-local-telemetry"
        ]
        if (
            len(pairs) != 1
            or not isinstance(pairs[0][1], str)
            or not secrets.compare_digest(pairs[0][1], self.receiver.token)
        ):
            self.rejected += 1
            self.poison.add("receiver_control_authentication_failed")
            context.abort(grpc.StatusCode.UNAUTHENTICATED, "Owned source channel required")
            raise ValueError("Receiver authentication did not terminate")

    def control(self, action: str, raw: bytes, context: Any) -> bytes:
        with self.lock:
            self._authenticate(context)
            try:
                if not 1 <= len(raw) <= 4096:
                    raise ValueError("Bounded native prefix control required")
                document = json.loads(raw)
                if not isinstance(document, dict):
                    raise ValueError("Exact native prefix identity required")
                identity = {
                    key: document[key]
                    for key in (
                        "window_id",
                        "run_id",
                        "publisher_instance",
                        "receiver_instance",
                        "opening_sequence",
                        "opening_bytes",
                    )
                }
                for key in ("window_id", "run_id", "publisher_instance", "receiver_instance"):
                    if str(UUID(identity[key])) != identity[key] or not UUID(identity[key]).int:
                        raise ValueError("Exact native UUID required")
                if (
                    identity["publisher_instance"] != self.publisher
                    or identity["receiver_instance"] != self.receiver.instance
                    or type(identity["opening_sequence"]) is not int
                    or type(identity["opening_bytes"]) is not int
                ):
                    raise ValueError("The original native publisher/receiver binding is required")
                if action == "Open":
                    if (
                        self.poison
                        or self.failures
                        or self.rejected
                        or self.window is not None
                        or (identity["opening_sequence"], identity["opening_bytes"])
                        != (self.sequence, self.bytes)
                        or (self.closed and self.closed["window_id"] == identity["window_id"])
                    ):
                        raise ValueError("Fresh drained native prefix required")
                    self.receiver.store_window("opening", identity)
                    self.window = identity
                    self.requests = []
                    return json.dumps(identity, sort_keys=True).encode()
                if action == "Inspect":
                    if self.closed is None or any(self.closed[k] != v for k, v in identity.items()):
                        raise ValueError("The original receiver closing is required")
                    result = {
                        **self.closed,
                        "failed_requests": self.failures,
                        "rejected_requests": self.rejected,
                        "unavailable_codes": sorted(self.poison),
                    }
                    return json.dumps(result, sort_keys=True).encode()
                if action != "Close" or self.window != identity:
                    raise ValueError("The original still-open native prefix is required")
                # Every physical receive finishes its original durable write while
                # holding this lock. No inflight serializer or receiver task remains.
                closed = {
                    **identity,
                    "closing_sequence": self.sequence,
                    "closing_bytes": self.bytes,
                    "requests": list(self.requests),
                    "failed_requests": self.failures,
                    "rejected_requests": self.rejected,
                    "receiver_drained": True,
                    "unavailable_codes": sorted(self.poison),
                }
                self.receiver.store_window("closing", closed)
                self.closed = closed
                self.window = None
                return json.dumps(self.closed, sort_keys=True).encode()
            except OSError:
                self.failures += 1
                self.poison.add("receiver_boundary_original_write_failed")
                raise
            except (ValueError, TypeError, KeyError):
                self.rejected += 1
                context.abort(
                    grpc.StatusCode.FAILED_PRECONDITION, "Original source prefix required"
                )
                raise ValueError("Receiver control did not terminate") from None

    def receive(self, kind: str, raw: bytes, context: Any) -> Any:
        with self.lock:
            self._authenticate(context)
            try:
                pairs = [
                    (k.removeprefix(PREFIX), v)
                    for k, v in context.invocation_metadata()
                    if k.startswith(PREFIX)
                ]
                metadata = dict(pairs)
                if len(metadata) != len(pairs) or self.window is None:
                    raise ValueError("One actual native prefix required")
                digest = hashlib.sha256(raw).hexdigest()
                expected = {
                    "publisher": self.publisher,
                    "receiver": self.receiver.instance,
                    "window": self.window["window_id"],
                    "run": self.window["run_id"],
                    "sequence": str(self.sequence + 1),
                    "sha256": digest,
                }
                if metadata != expected:
                    raise ValueError("Native physical export differs from its window or sequence")
                # This is the existing bounded protobuf decoder + fsync original
                # receiver path. A failed write is never acknowledged.
                response = self.receiver.receive(kind, raw, context)
                self.sequence += 1
                self.bytes += len(raw)
                self.requests.append(
                    {
                        "sequence": self.sequence,
                        "kind": kind,
                        "request_bytes": len(raw),
                        "request_sha256": digest,
                    }
                )
                context.set_trailing_metadata(
                    tuple((PREFIX + key, value) for key, value in expected.items() if key != "run")
                )
                return response
            except BaseException:
                self.failures += 1
                self.poison.add("physical_export_failed_or_unbound")
                raise

    def handlers(self) -> Any:
        return grpc.method_handlers_generic_handler(
            SERVICE,
            {
                name: grpc.unary_unary_rpc_method_handler(
                    lambda raw, context, selected=name: self.control(selected, raw, context),
                    request_deserializer=lambda raw: raw,
                    response_serializer=lambda raw: raw,
                )
                for name in ("Open", "Close", "Inspect")
            },
        )

    def finish_capture(self) -> dict[str, Any]:
        """Persist final counters after the actual gRPC server has been drained.

        This retains rejected/late controls and exports after a clean per-window
        closing. The earlier closing original remains immutable.
        """
        with self.lock:
            unavailable = set(self.poison)
            if self.window is not None:
                unavailable.add("receiver_window_still_open")
            result = {
                "profile": "gridcrew.private-otlp-capture-closing.v1",
                "window_id": self.receiver.instance,
                "receiver_instance": self.receiver.instance,
                "publisher_instance": self.publisher,
                "last_window": self.closed,
                "sequence": self.sequence,
                "received_bytes": self.bytes,
                "failed_requests": self.failures,
                "rejected_requests": self.rejected,
                "unavailable_codes": sorted(unavailable),
                "scope_completeness_claimed": False,
            }
            self.receiver.store_window("capture", result)
            return result


class OwnedOtlpControlClient:
    """Only an already owned loopback channel and private pipe nonce are accepted."""

    def __init__(self, channel: Any, token: str) -> None:
        if len(token) != 64 or any(c not in "0123456789abcdef" for c in token):
            raise ValueError("The original private receiver nonce is required")
        self._channel, self._token = channel, token

    def _control(self, action: str, window: Mapping[str, object]) -> dict[str, object]:
        identity = {
            key: window[key]
            for key in (
                "window_id",
                "run_id",
                "publisher_instance",
                "receiver_instance",
                "opening_sequence",
                "opening_bytes",
            )
        }
        method = self._channel.unary_unary(f"/{SERVICE}/{action}")
        raw = method(
            json.dumps(identity, sort_keys=True).encode(),
            metadata=(("x-gridcrew-local-telemetry", self._token),),
            timeout=3,
        )
        if len(raw) > MAX_CONTROL_RESPONSE_BYTES:
            raise ValueError("The original receiver prefix exceeds its profile")
        result = json.loads(raw)
        if not isinstance(result, dict) or any(result.get(k) != v for k, v in identity.items()):
            raise ValueError("Actual receiver boundary differs from the native publisher")
        return result

    def open(self, window: Mapping[str, object]) -> dict[str, object]:
        return self._control("Open", window)

    def close(self, window: Mapping[str, object]) -> dict[str, object]:
        return self._control("Close", window)

    def inspect(self, window: Mapping[str, object]) -> dict[str, object]:
        return self._control("Inspect", window)
