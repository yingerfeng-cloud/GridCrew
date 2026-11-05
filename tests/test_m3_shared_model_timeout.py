"""Connection setup and response share the original native window; no real provider I/O."""

import asyncio
from datetime import datetime

import httpx
import pytest
from gridcrew_contracts.model_execution import ModelNativeSendWindow
from gridcrew_model_gateway.http_transport import (
    HttpModelTransport,
    ModelTimeoutKind,
    ModelTimeoutPhase,
)
from gridcrew_model_gateway.transport_receipt import normalize_transport_receipt

from tests.fixtures.m3_model_sending import prepared_exchange


def native_budget(monkeypatch: pytest.MonkeyPatch, available: float) -> None:
    # Declared native verifier port, matching the existing synthetic send fixture.
    def remaining(self: ModelNativeSendWindow, deadline: datetime, now: datetime) -> float:
        return available

    monkeypatch.setattr(ModelNativeSendWindow, "transport_seconds", remaining)


@pytest.mark.parametrize("available", [60.0, 52.009486, 15.0, 0.05])
async def test_httpx_receives_one_shared_window_for_connection_and_response(
    monkeypatch: pytest.MonkeyPatch, available: float
) -> None:
    prepared, send = prepared_exchange()
    native_budget(monkeypatch, available)
    calls = 0

    async def network(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert request.extensions["timeout"] == {
            "connect": available,
            "read": available,
            "write": available,
            "pool": available,
        }
        return httpx.Response(200, stream=httpx.ByteStream(b'{"synthetic":"unchanged raw bytes"}'))

    captured = await HttpModelTransport(transport=httpx.MockTransport(network)).exchange(
        prepared, send
    )
    assert calls == 1
    assert captured.context.http_status == 200 and captured.context.transport_error is None
    assert captured.context.request == prepared.request and captured.context.send == send
    assert captured.body == b'{"synthetic":"unchanged raw bytes"}'


async def test_overall_native_deadline_still_cancels_connection_without_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prepared, send = prepared_exchange()
    native_budget(monkeypatch, 0.02)
    calls = 0
    facts: list[tuple[str, str, float, float, float]] = []

    async def stalled_connection(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        await asyncio.sleep(1)
        raise AssertionError("the original overall window must cancel this connection")

    def observe(
        kind: ModelTimeoutKind,
        phase: ModelTimeoutPhase,
        window: float,
        connect: float,
        elapsed: float,
    ) -> None:
        facts.append((kind, phase, window, connect, elapsed))

    captured = await HttpModelTransport(
        transport=httpx.MockTransport(stalled_connection), observer=observe
    ).exchange(prepared, send)
    receipt = normalize_transport_receipt(captured.context, captured.body)
    assert calls == 1 and len(facts) == 1
    assert facts[0][:4] == ("overall", "request", 0.02, 0.02)
    assert captured.context.transport_error == "timeout" and captured.body == b""
    assert receipt.outcome == "unknown" and receipt.cost.status == "unknown"
    assert receipt.response is None and receipt.usage.input_tokens is None
