"""Process connection ownership, isolation and real local TLS; no external model calls."""

import asyncio
import ipaddress
import ssl
import threading
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import httpcore
import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from gridcrew_model_gateway.http_transport import ModelTransportInputError
from gridcrew_worker_agent import model_connections as connections
from gridcrew_worker_agent.cognition import CognitiveActivities
from opentelemetry import trace
from pydantic import SecretStr

from tests.fixtures.m3_model_sending import prepared_exchange
from tests.test_m3_openai_provider import exchange

PROXY = "http://127.0.0.1:15236"


class ResponseBody(httpx.AsyncByteStream):
    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield b"{}"


class CountedPool(httpx.MockTransport):
    def __init__(self, handler: Any) -> None:
        super().__init__(handler)
        self.closes = 0

    async def aclose(self) -> None:
        self.closes += 1
        await super().aclose()


@pytest.mark.parametrize(
    ("events", "expected", "progress"),
    [
        (["connection.connect_tcp.started"], "loopback_tcp", None),
        (["CONNECT", "http11.send_request_body.complete"], "proxy_tunnel", None),
        (["CONNECT", "proxy.start_tls.started"], "provider_tls", None),
        (["POST"], "provider_http", "headers_started"),
        (["POST", "http11.send_request_headers.complete"], "provider_http", "headers_written"),
        (
            [
                "POST",
                "http11.send_request_headers.complete",
                "http11.send_request_body.started",
                "http11.send_request_body.failed",
                "http11.receive_response_headers.started",
            ],
            "provider_http",
            "body_started",
        ),
    ],
)
async def test_connection_stage_is_specific_to_the_failed_exchange(
    monkeypatch: pytest.MonkeyPatch, events: list[str], expected: str, progress: str | None
) -> None:
    from gridcrew_observability.privacy import safe_attributes

    span = Mock()
    monkeypatch.setattr(trace, "get_current_span", lambda: span)

    async def fail(request: httpx.Request) -> httpx.Response:
        observe = request.extensions["trace"]
        for event in events:
            if event in {"CONNECT", "POST"}:
                await observe(
                    "http11.send_request_headers.started",
                    {
                        "request": httpcore.Request(
                            event, "https://example.invalid", headers=[(b"secret", b"private")]
                        )
                    },
                )
            else:
                await observe(event, {"server_hostname": "private"})
        raise httpx.ConnectError("sensitive exception details")

    pool = connections._BorrowedConnectionPool(CountedPool(fail))
    request = httpx.Request("POST", "https://example.invalid")
    with pytest.raises(httpx.ConnectError):
        await pool.handle_async_request(request)
    assert "trace" not in request.extensions
    attributes = {"gridcrew.model.connection.phase": expected}
    if progress is not None:
        attributes["gridcrew.model.connection.request_progress"] = progress
    assert dict(entry.args for entry in span.set_attribute.call_args_list) == attributes
    assert safe_attributes(attributes) == attributes
    assert safe_attributes(dict.fromkeys(attributes, "arbitrary-private-host")) == {}


async def test_two_distinct_exchanges_reuse_pool_without_sharing_credentials_or_cookies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests: list[httpx.Request] = []
    constructors: list[dict[str, Any]] = []

    async def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, stream=ResponseBody(), headers={"set-cookie": "private=first"})

    pool = CountedPool(handle)

    def construct(**kwargs: Any) -> CountedPool:
        constructors.append(kwargs)
        return pool

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", construct)
    adapter = connections.WorkerHttpModelTransport(
        openai_proxy_url=PROXY, estimated_inputs_enabled=True
    )
    assert not constructors
    first, first_send = exchange()
    second, second_send = exchange()
    assert first_send.call_id != second_send.call_id
    second = replace(second, credential=SecretStr("software-rotated-credential"))
    results = [
        await adapter.exchange(first, first_send),
        await adapter.exchange(second, second_send),
    ]
    assert len(constructors) == 1 and pool.closes == 0
    assert constructors[0] == {
        "retries": 0,
        "verify": True,
        "trust_env": False,
        "proxy": PROXY,
        "limits": httpx.Limits(
            max_connections=2, max_keepalive_connections=2, keepalive_expiry=120
        ),
    }
    assert len(requests) == 2 and all(request.method == "POST" for request in requests)
    assert requests[0].headers["authorization"] == "Bearer software-openai-credential"
    assert requests[1].headers["authorization"] == "Bearer software-rotated-credential"
    assert all("cookie" not in request.headers for request in requests)
    assert [result.context.send for result in results] == [first_send, second_send]
    await adapter.aclose()
    await adapter.aclose()
    assert pool.closes == 1
    with pytest.raises(ModelTransportInputError, match="worker_model_transport_closed"):
        await adapter.exchange(second, second_send)
    assert len(requests) == 2


@pytest.mark.parametrize(
    ("error", "exported"),
    [
        (httpx.ConnectError, "ConnectError"),
        (httpx.WriteError, "WriteError"),
        (httpx.ReadError, "ReadError"),
        (httpx.ProxyError, "ProxyError"),
        (httpx.RemoteProtocolError, "RemoteProtocolError"),
        (httpx.UnsupportedProtocol, "ConnectionError"),
    ],
)
async def test_failure_remains_unknown_and_never_retries_or_exports_exception_text(
    monkeypatch: pytest.MonkeyPatch, error: type[httpx.RequestError], exported: str
) -> None:
    from gridcrew_observability.privacy import error_type

    requests = 0
    span = Mock()
    span.is_recording.return_value = True
    monkeypatch.setattr(trace, "get_current_span", lambda: span)

    async def handle(request: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        raise error("software-secret-request-body", request=request)

    pool = CountedPool(handle)
    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **_: pool)
    adapter = connections.WorkerHttpModelTransport(
        openai_proxy_url=PROXY, estimated_inputs_enabled=True
    )
    prepared, send = exchange()
    captured = await adapter.exchange(prepared, send)
    assert requests == 1 and captured.context.transport_error == "connection_lost"
    assert captured.context.http_status is None and not captured.body
    span.add_event.assert_called_once_with(
        "exception",
        {
            "exception.type": exported,
            "exception.escaped": False,
        },
    )
    assert error_type(exported) == exported
    assert "software-secret" not in str(span.add_event.call_args)
    await adapter.aclose()
    assert pool.closes == 1


async def test_cancellation_still_propagates_and_diagnostics_cannot_change_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    span = Mock()
    span.is_recording.side_effect = asyncio.CancelledError
    monkeypatch.setattr(trace, "get_current_span", lambda: span)
    attempts = 0

    async def handle(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise httpx.ConnectError("software-only", request=request)
        raise asyncio.CancelledError

    pool = CountedPool(handle)
    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **_: pool)
    adapter = connections.WorkerHttpModelTransport(
        openai_proxy_url=PROXY, estimated_inputs_enabled=True
    )
    prepared, send = exchange()
    assert (await adapter.exchange(prepared, send)).context.transport_error == "connection_lost"
    other, other_send = exchange()
    with pytest.raises(asyncio.CancelledError):
        await adapter.exchange(other, other_send)
    assert attempts == 2
    await adapter.aclose()


@pytest.mark.parametrize("primary", [True, False])
async def test_domestic_route_keeps_original_direct_one_shot_transport(
    monkeypatch: pytest.MonkeyPatch, primary: bool
) -> None:
    constructors: list[dict[str, Any]] = []
    pool = CountedPool(lambda _: httpx.Response(200, stream=ResponseBody()))

    def construct(**kwargs: Any) -> CountedPool:
        constructors.append(kwargs)
        return pool

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", construct)
    adapter = connections.WorkerHttpModelTransport(openai_proxy_url=PROXY)
    prepared, send = prepared_exchange(primary=primary)
    assert (await adapter.exchange(prepared, send)).context.http_status == 200
    assert constructors == [{"retries": 0, "verify": True, "trust_env": False}]
    assert pool.closes == 1 and not adapter._pools
    await adapter.aclose()


async def test_activity_transport_cleanup_is_once_and_cleanup_failure_propagates() -> None:
    closer = AsyncMock(side_effect=RuntimeError("closed-pool"))
    activities = CognitiveActivities(Mock(), journal=Mock(), close_transport=closer)
    with pytest.raises(RuntimeError, match="closed-pool"):
        await activities.aclose()
    await activities.aclose()
    closer.assert_awaited_once()


async def test_real_tls_pool_survives_two_client_scopes_and_closes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(datetime.now(UTC) - timedelta(minutes=1))
        .not_valid_after(datetime.now(UTC) + timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = tmp_path / "local-cert.pem", tmp_path / "local-key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    key_path.chmod(0o600)
    connections_accepted: list[object] = []
    payloads: list[bytes] = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def setup(self) -> None:
            super().setup()
            connections_accepted.append(self.connection)

        def do_POST(self) -> None:
            payload = self.rfile.read(int(self.headers["Content-Length"]))
            payloads.append(payload)
            if payload == b"disconnect":
                self.close_connection = True
                return
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_path, key_path)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    pool = httpx.AsyncHTTPTransport(
        verify=ssl.create_default_context(cafile=str(cert_path)), retries=0
    )
    try:
        for value in (b"first", b"second"):
            async with httpx.AsyncClient(
                transport=connections._BorrowedConnectionPool(pool), trust_env=False
            ) as client:
                response = await client.post(
                    f"https://127.0.0.1:{server.server_port}/", content=value
                )
                assert response.status_code == 200 and response.content == b"{}"
        assert payloads == [b"first", b"second"] and len(connections_accepted) == 1
        span = Mock()
        monkeypatch.setattr(trace, "get_current_span", lambda: span)
        async with httpx.AsyncClient(
            transport=connections._BorrowedConnectionPool(pool), trust_env=False
        ) as client:
            with pytest.raises(httpx.RemoteProtocolError):
                await client.post(f"https://127.0.0.1:{server.server_port}/", content=b"disconnect")
        assert payloads == [b"first", b"second", b"disconnect"]
        assert dict(entry.args for entry in span.set_attribute.call_args_list) == {
            "gridcrew.model.connection.phase": "provider_http",
            "gridcrew.model.connection.request_progress": "body_written",
        }
        span.add_event.assert_called_once_with(
            "exception", {"exception.type": "RemoteProtocolError", "exception.escaped": False}
        )
    finally:
        await pool.aclose()
        await asyncio.to_thread(server.shutdown)
        server.server_close()
        thread.join(5)
        assert not thread.is_alive()
