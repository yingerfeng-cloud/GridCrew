"""Real loopback gRPC control-volume regression; no model or complete-window claim."""

import hashlib
import json
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import grpc  # type: ignore[import-untyped]
import pytest

from scripts.m3_local_otlp import LocalOtlpSession
from scripts.m3_privacy_otlp_window import (
    MAX_CONTROL_RESPONSE_BYTES,
    SERVICE,
    OwnedOtlpControlClient,
)

pytestmark = pytest.mark.integration
_NONCE = "a" * 64
_IDENTITY = (
    "window_id",
    "run_id",
    "publisher_instance",
    "receiver_instance",
    "opening_sequence",
    "opening_bytes",
)


def _frame(count: int) -> tuple[dict[str, Any], bytes]:
    # Explicit generated metadata tests transport capacity, not receiver provenance.
    body = {
        **{key: str(uuid4()) for key in _IDENTITY[:4]},
        "opening_sequence": 0,
        "opening_bytes": 0,
        "closing_sequence": count,
        "closing_bytes": count,
        "failed_requests": 0,
        "rejected_requests": 0,
        "receiver_drained": True,
        "unavailable_codes": [],
        "requests": [
            {"sequence": i, "kind": "traces", "request_bytes": 1, "request_sha256": "b" * 64}
            for i in range(1, count + 1)
        ],
    }
    return body, json.dumps(body, sort_keys=True).encode()


@contextmanager
def _server(identity: dict[str, Any], raw: bytes) -> Iterator[str]:
    executor = ThreadPoolExecutor(max_workers=2)
    server = grpc.server(executor)

    def receive(request: bytes, context: Any) -> bytes:
        if dict(context.invocation_metadata()).get("x-gridcrew-local-telemetry") != _NONCE:
            context.abort(grpc.StatusCode.UNAUTHENTICATED, "owned probe nonce required")
        assert json.loads(request) == {key: identity[key] for key in _IDENTITY}
        return raw

    server.add_generic_rpc_handlers(
        (
            grpc.method_handlers_generic_handler(
                SERVICE, {"Close": grpc.unary_unary_rpc_method_handler(receive)}
            ),
        )
    )
    port = server.add_insecure_port("127.0.0.1:0")
    assert port
    server.start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        assert server.stop(0).wait(5)
        executor.shutdown(wait=True)


def _session(endpoint: str, body: dict[str, Any], nonce: str = _NONCE) -> LocalOtlpSession:
    # The actual session method creates the real channel; the unused process is an explicit port.
    return LocalOtlpSession(
        directory=Path.cwd(),
        process=cast(Any, None),
        endpoint=endpoint,
        instance=body["receiver_instance"],
        privacy_publisher_instance=UUID(body["publisher_instance"]),
        _private_nonce=nonce,
    )


@pytest.mark.parametrize("count", [17518, 29987, 32768])
def test_complete_large_closing_frame_preserves_all_requests(count: int) -> None:
    body, raw = _frame(count)
    assert len(raw) > 1048576
    if count >= 29987:
        assert len(raw) > 4194304
    with _server(body, raw) as endpoint:
        client = _session(endpoint, body).privacy_window_control()
        try:
            result = client.close(body)
            requests = result["requests"]
            assert isinstance(requests, list) and result == body and len(requests) == count
            assert (
                hashlib.sha256(json.dumps(result, sort_keys=True).encode()).digest()
                == hashlib.sha256(raw).digest()
            )
        finally:
            client._channel.close()


@pytest.mark.parametrize("transport_guard", [True, False])
def test_closing_response_bound_remains_finite_at_both_layers(transport_guard: bool) -> None:
    body, raw = _frame(1)
    raw += b" " * (MAX_CONTROL_RESPONSE_BYTES + 1 - len(raw))
    with _server(body, raw) as endpoint:
        if transport_guard:
            client = _session(endpoint, body).privacy_window_control()
        else:
            client = OwnedOtlpControlClient(
                grpc.insecure_channel(
                    endpoint.removeprefix("http://"),
                    options=(("grpc.max_receive_message_length", MAX_CONTROL_RESPONSE_BYTES * 2),),
                ),
                _NONCE,
            )
        try:
            if transport_guard:
                with pytest.raises(grpc.RpcError) as error:
                    client.close(body)
                assert error.value.code() == grpc.StatusCode.RESOURCE_EXHAUSTED
            else:
                with pytest.raises(ValueError, match="exceeds its profile"):
                    client.close(body)
        finally:
            client._channel.close()


def test_changed_closing_identity_is_rejected() -> None:
    body, _ = _frame(1)
    wrong = {**body, "run_id": str(uuid4())}
    raw = json.dumps(wrong, sort_keys=True).encode()
    with _server(body, raw) as endpoint:
        client = _session(endpoint, body).privacy_window_control()
        try:
            with pytest.raises(ValueError, match="differs from the native publisher"):
                client.close(body)
        finally:
            client._channel.close()


def test_control_channel_nonce_is_required() -> None:
    body, raw = _frame(1)
    with _server(body, raw) as endpoint:
        client = _session(endpoint, body, "b" * 64).privacy_window_control()
        try:
            with pytest.raises(grpc.RpcError) as error:
                client.close(body)
            assert error.value.code() == grpc.StatusCode.UNAUTHENTICATED
        finally:
            client._channel.close()
