"""Only the declared HTTP test port runs; no model or account traffic."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from gridcrew_contracts.model_execution import ModelNativeSendWindow
from gridcrew_model_gateway.http_transport import HttpModelTransport, ModelTransportInputError

from tests.fixtures.m3_model_sending import prepared_exchange


class ResponseStream(httpx.AsyncByteStream):
    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield b"{}"


@pytest.mark.parametrize("change", ["missing", "task", "generation", "future_start"])
async def test_http_rejects_missing_or_foreign_native_window_before_any_POST(change: str) -> None:
    prepared, send = prepared_exchange()
    window = send.native_window
    assert window is not None
    if change == "missing":
        window = None
    elif change == "task":
        window = window.model_copy(update={"task_id": uuid4()})
    elif change == "generation":
        window = window.model_copy(
            update={"binding": window.binding.model_copy(update={"run_generation": 2})}
        )
    else:
        window = window.model_copy(update={"started_at": datetime.now(UTC) + timedelta(seconds=1)})
    send = send.model_copy(update={"native_window": window})
    calls = 0

    async def handle(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise AssertionError("Rejected window must not reach HTTP")

    with pytest.raises(ModelTransportInputError, match="actual_native_send_window_required"):
        await HttpModelTransport(transport=httpx.MockTransport(handle)).exchange(prepared, send)
    assert calls == 0


async def test_http_timeout_uses_native_deadline_and_keeps_archive_time() -> None:
    prepared, send = prepared_exchange()
    assert send.native_window is not None
    now = datetime.now(UTC)
    data = send.native_window.model_dump()
    data.update(
        scheduled_at=now - timedelta(seconds=75),
        started_at=now - timedelta(seconds=70),
        schedule_deadline=now + timedelta(seconds=105),
        start_deadline=now + timedelta(seconds=20),
    )
    # This represents time already consumed after the original send committed.
    send = send.model_copy(update={"native_window": ModelNativeSendWindow.model_validate(data)})
    calls = 0

    async def handle(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        timeout = request.extensions["timeout"]
        assert 5 < timeout["read"] <= 10
        assert timeout["connect"] == 5
        return httpx.Response(200, stream=ResponseStream())

    result = await HttpModelTransport(transport=httpx.MockTransport(handle)).exchange(
        prepared, send
    )
    assert calls == 1 and result.context.http_status == 200


async def test_expired_native_window_never_reaches_HTTP_even_with_later_request_deadline() -> None:
    prepared, send = prepared_exchange()
    assert send.native_window is not None
    window = send.native_window.model_copy(
        update={"start_deadline": datetime.now(UTC) + timedelta(seconds=2)}
    )
    send = send.model_copy(update={"native_window": window})

    async def handle(_: httpx.Request) -> httpx.Response:
        raise AssertionError("A consumed native window cannot reach HTTP")

    with pytest.raises(ModelTransportInputError, match="bounded_current_request_required"):
        await HttpModelTransport(transport=httpx.MockTransport(handle)).exchange(prepared, send)
