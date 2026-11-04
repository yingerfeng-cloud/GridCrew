"""Passive timeout facts from real httpx mock exchanges; no provider traffic."""

import asyncio
import json
import math
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from gridcrew_model_gateway import http_transport
from gridcrew_model_gateway.http_transport import (
    HttpModelTransport,
    ModelTimeoutKind,
    ModelTimeoutPhase,
)
from gridcrew_model_gateway.transport_receipt import normalize_transport_receipt

from tests.fixtures.m3_model_sending import prepared_exchange

CANARY = "private-key-private-prompt-private-provider-error"
Observation = tuple[ModelTimeoutKind, ModelTimeoutPhase, float, float, float]


class CompleteBody(httpx.AsyncByteStream):
    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield b"{}"


class TimeoutBody(httpx.AsyncByteStream):
    def __init__(self, *, stall: bool = False) -> None:
        self.closed = False
        self.stall = stall

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield CANARY.encode()
        if self.stall:
            await asyncio.Event().wait()
        raise httpx.ReadTimeout(CANARY)

    async def aclose(self) -> None:
        self.closed = True


@pytest.mark.parametrize(
    ("error", "kind"),
    [
        (httpx.ConnectTimeout, "connect"),
        (httpx.PoolTimeout, "pool"),
        (httpx.ReadTimeout, "read"),
        (httpx.WriteTimeout, "write"),
        (httpx.TimeoutException, "other"),
        (TimeoutError, "other"),
    ],
)
async def test_request_timeout_subtypes_keep_the_same_unknown_result_and_only_safe_facts(
    error: type[Exception], kind: ModelTimeoutKind
) -> None:
    prepared, send = prepared_exchange()
    observations: list[Observation] = []
    extensions: list[dict[str, float]] = []

    async def handle(request: httpx.Request) -> httpx.Response:
        extensions.append(request.extensions["timeout"])
        raise error(CANARY)

    captured = await HttpModelTransport(
        transport=httpx.MockTransport(handle), observer=lambda *args: observations.append(args)
    ).exchange(prepared, send)
    assert len(extensions) == len(observations) == 1
    actual_kind, phase, window, connect, elapsed = observations[0]
    assert (actual_kind, phase) == (kind, "request")
    assert extensions[0] == {"connect": connect, "read": window, "write": window, "pool": window}
    assert 0 < window <= 60 and connect == min(15.0, window)
    assert elapsed >= 0 and math.isfinite(elapsed)
    assert all(type(value) is float for value in (window, connect, elapsed))
    assert all(type(value) in {str, float} for value in observations[0])
    encoded = json.dumps(observations)
    assert CANARY not in encoded and prepared.credential.get_secret_value() not in encoded
    assert (
        prepared.target.base_url not in encoded and prepared.messages_json.decode() not in encoded
    )
    assert captured.context.transport_error == "timeout" and not captured.body
    assert captured.context.send == send and captured.context.request == prepared.request
    receipt = normalize_transport_receipt(captured.context, captured.body)
    assert receipt.outcome == "unknown" and receipt.error is not None
    assert receipt.error.reason_code == "model.timeout" and receipt.cost.status == "unknown"


@pytest.mark.parametrize("body", [False, True])
async def test_actual_overall_deadline_is_distinct_and_closes_any_response(body: bool) -> None:
    prepared, send = prepared_exchange()
    prepared = replace(
        prepared,
        request=prepared.request.model_copy(
            update={"deadline": datetime.now(UTC) + timedelta(milliseconds=80)}
        ),
    )
    observations: list[Observation] = []
    stream = TimeoutBody(stall=True)
    calls = 0

    async def handle(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if body:
            return httpx.Response(200, stream=stream)
        await asyncio.Event().wait()
        raise AssertionError("The original total deadline must end the exchange")

    result = await HttpModelTransport(
        transport=httpx.MockTransport(handle), observer=lambda *args: observations.append(args)
    ).exchange(prepared, send)
    assert calls == len(observations) == 1
    kind, phase, window, connect, elapsed = observations[0]
    assert (kind, phase) == ("overall", "body" if body else "request")
    assert 0 < window <= 0.08 and connect == window and elapsed >= window
    assert result.context.transport_error == "timeout" and not result.body
    assert stream.closed is body


async def test_partial_body_read_timeout_has_body_phase_and_closes_stream() -> None:
    prepared, send = prepared_exchange()
    observations: list[Observation] = []
    stream = TimeoutBody()

    def handle(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=stream)

    result = await HttpModelTransport(
        transport=httpx.MockTransport(handle), observer=lambda *args: observations.append(args)
    ).exchange(prepared, send)
    assert stream.closed and len(observations) == 1
    assert observations[0][:2] == ("read", "body")
    assert CANARY not in json.dumps(observations)
    assert result.context.http_status is None and not result.body


async def test_headers_phase_is_recorded_only_after_a_real_response_was_entered() -> None:
    prepared, send = prepared_exchange()
    observations: list[Observation] = []
    stream = TimeoutBody()

    class TimeoutHeaders(httpx.Headers):
        def __getitem__(self, key: str) -> str:
            if key == "content-length":
                raise TimeoutError(CANARY)
            return super().__getitem__(key)

    def handle(_: httpx.Request) -> httpx.Response:
        response = httpx.Response(200, stream=stream)
        response.headers = TimeoutHeaders(response.headers)
        return response

    result = await HttpModelTransport(
        transport=httpx.MockTransport(handle), observer=lambda *args: observations.append(args)
    ).exchange(prepared, send)
    assert stream.closed and len(observations) == 1
    assert observations[0][:2] == ("other", "headers")
    assert result.context.transport_error == "timeout" and not result.body


async def test_initializing_phase_never_claims_request_entry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prepared, send = prepared_exchange()
    observations: list[Observation] = []

    def unavailable(*_: object) -> httpx.AsyncHTTPTransport:
        raise TimeoutError(CANARY)

    monkeypatch.setattr(http_transport, "create_model_http_transport", unavailable)
    result = await HttpModelTransport(observer=lambda *args: observations.append(args)).exchange(
        prepared, send
    )
    assert len(observations) == 1 and observations[0][:2] == ("other", "initializing")
    assert result.context.transport_error == "timeout"


@pytest.mark.parametrize("error", [Exception, BaseException, asyncio.CancelledError])
async def test_observer_baseexception_cannot_replace_original_timeout_result(
    error: type[BaseException],
) -> None:
    prepared, send = prepared_exchange()
    observed = 0

    def observer(*_: object) -> None:
        nonlocal observed
        observed += 1
        raise error(CANARY)

    def handle(_: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout(CANARY)

    result = await HttpModelTransport(
        transport=httpx.MockTransport(handle), observer=observer
    ).exchange(prepared, send)
    assert observed == 1 and result.context.transport_error == "timeout"
    assert normalize_transport_receipt(result.context, result.body).outcome == "unknown"


@pytest.mark.parametrize("mode", ["success", "network", "rejected", "cancelled"])
async def test_success_non_timeout_and_business_cancellation_never_emit_timeout(mode: str) -> None:
    prepared, send = prepared_exchange()
    observations: list[Observation] = []
    cancelled = asyncio.CancelledError(CANARY)

    def handle(_: httpx.Request) -> httpx.Response:
        if mode == "network":
            raise httpx.ConnectError(CANARY)
        if mode == "cancelled":
            raise cancelled
        headers = {"content-encoding": "gzip"} if mode == "rejected" else {}
        return httpx.Response(200, stream=CompleteBody(), headers=headers)

    adapter = HttpModelTransport(
        transport=httpx.MockTransport(handle), observer=lambda *args: observations.append(args)
    )
    if mode == "cancelled":
        with pytest.raises(asyncio.CancelledError) as caught:
            await adapter.exchange(prepared, send)
        assert caught.value is cancelled
    else:
        result = await adapter.exchange(prepared, send)
        assert (result.context.http_status == 200) is (mode == "success")
    assert observations == []


async def test_default_none_keeps_timeout_handling_and_one_request() -> None:
    prepared, send = prepared_exchange()
    calls = 0

    def handle(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.PoolTimeout(CANARY)

    result = await HttpModelTransport(transport=httpx.MockTransport(handle)).exchange(
        prepared, send
    )
    assert calls == 1 and result.context.transport_error == "timeout"


async def test_external_business_cancellation_closes_body_without_timeout_observation() -> None:
    prepared, send = prepared_exchange()
    observations: list[Observation] = []
    entered = asyncio.Event()

    class CancelledBody(TimeoutBody):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            entered.set()
            await asyncio.Event().wait()
            yield b"unreachable"

    stream = CancelledBody()

    def handle(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=stream)

    adapter = HttpModelTransport(
        transport=httpx.MockTransport(handle), observer=lambda *args: observations.append(args)
    )
    task = asyncio.create_task(adapter.exchange(prepared, send))
    await entered.wait()
    task.cancel(CANARY)
    with pytest.raises(asyncio.CancelledError) as caught:
        await task
    assert caught.value.args == (CANARY,)
    assert stream.closed and observations == []


async def test_concurrent_exchanges_keep_their_own_phase_and_cleanup() -> None:
    prepared, send = prepared_exchange()
    observations: list[Observation] = []
    body_entered, second_entered = asyncio.Event(), asyncio.Event()

    class ConcurrentBody(TimeoutBody):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            body_entered.set()
            await second_entered.wait()
            yield CANARY.encode()
            raise httpx.ReadTimeout(CANARY)

    stream = ConcurrentBody()
    calls = 0

    async def handle(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(200, stream=stream)
        await body_entered.wait()
        second_entered.set()
        raise httpx.ConnectTimeout(CANARY)

    adapter = HttpModelTransport(
        transport=httpx.MockTransport(handle), observer=lambda *args: observations.append(args)
    )
    results = await asyncio.gather(
        adapter.exchange(prepared, send), adapter.exchange(prepared, send)
    )
    assert calls == len(observations) == 2 and stream.closed
    assert {row[:2] for row in observations} == {("read", "body"), ("connect", "request")}
    assert all(result.context.transport_error == "timeout" for result in results)
