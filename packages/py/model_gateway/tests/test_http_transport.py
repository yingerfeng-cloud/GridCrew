"""Real httpx adapter with explicit in-process transport replacement; no provider traffic."""

import asyncio
import hashlib
import json
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from gridcrew_model_gateway.http_transport import (
    MAX_RESPONSE_BYTES,
    HttpModelTransport,
    ModelTransportInputError,
    encode_chat_payload,
)
from gridcrew_model_gateway.transport_receipt import normalize_transport_receipt
from pydantic import SecretStr

from tests.fixtures.m3_model_sending import prepared_exchange


class BodyStream(httpx.AsyncByteStream):
    def __init__(self, chunks: list[bytes]) -> None:
        self.chunks, self.closed, self.reads = chunks, False, 0

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self.chunks:
            self.reads += 1
            yield chunk

    async def aclose(self) -> None:
        self.closed = True


@pytest.mark.parametrize("primary", [True, False])
async def test_fixed_provider_envelope_has_one_non_streaming_non_thinking_request(
    primary: bool,
) -> None:
    prepared, send = prepared_exchange(primary=primary)
    calls: list[httpx.Request] = []
    stream = BodyStream([b'{"id":"actual-software-reply"}'])

    async def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, stream=stream, headers={"x-request-id": "software-request"})

    adapter = HttpModelTransport(transport=httpx.MockTransport(handle))
    adapter.validate(prepared)
    captured = await adapter.exchange(prepared, send)
    assert len(calls) == 1 and calls[0].method == "POST" and stream.closed
    assert str(calls[0].url) == prepared.target.base_url + "/chat/completions"
    assert calls[0].headers["authorization"] == "Bearer software-only-credential"
    assert calls[0].headers["accept-encoding"] == "identity"
    body = json.loads(calls[0].content)
    assert body["model"] == prepared.target.model and body["stream"] is False
    assert body["max_completion_tokens"] == prepared.request.max_output_tokens - (
        10 if primary else 0
    )
    assert body["response_format"] == {"type": "json_object"}
    assert (
        body.get("enable_thinking") is False
        if primary
        else body["thinking"] == {"type": "disabled"}
    )
    assert not {"tools", "tool_choice", "max_tokens", "n", "enable_search"}.intersection(body)
    assert captured.context.send == send and captured.body == b'{"id":"actual-software-reply"}'
    assert (
        captured.context.http_status == 200
        and captured.context.provider_request_id == "software-request"
    )
    assert "software-only-credential" not in repr(prepared)
    assert prepared.messages_json.decode() not in repr(prepared)


@pytest.mark.parametrize("status", [301, 307, 401, 429, 503])
async def test_http_errors_and_redirects_never_trigger_a_second_request(status: int) -> None:
    prepared, send = prepared_exchange()
    calls = 0

    async def handle(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            status, stream=BodyStream([b"{}"]), headers={"location": "https://other.invalid/"}
        )

    result = await HttpModelTransport(transport=httpx.MockTransport(handle)).exchange(
        prepared, send
    )
    receipt = normalize_transport_receipt(result.context, result.body)
    assert calls == 1 and receipt.outcome == "failed" and receipt.cost.status == "unknown"
    assert result.context.http_status == status


@pytest.mark.parametrize(
    "error", [httpx.ConnectError, httpx.ReadError, httpx.WriteError, httpx.ReadTimeout]
)
async def test_network_failure_is_unknown_without_echoing_credentials_or_automatic_retry(
    error: type[httpx.RequestError],
) -> None:
    prepared, send = prepared_exchange()
    calls = 0

    async def handle(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise error("software-only-credential private-prompt", request=request)

    result = await HttpModelTransport(transport=httpx.MockTransport(handle)).exchange(
        prepared, send
    )
    receipt = normalize_transport_receipt(result.context, result.body)
    assert calls == 1 and receipt.outcome == "unknown" and not result.body
    assert receipt.cost.status == "unknown" and receipt.usage.input_tokens is None
    assert "software-only-credential" not in repr(result)


@pytest.mark.parametrize(
    "mode", ["advertised", "streamed", "compressed", "truncated", "bad_length"]
)
async def test_unbounded_or_incomplete_response_is_closed_and_kept_unknown(mode: str) -> None:
    prepared, send = prepared_exchange()
    stream = BodyStream([b"{}"])
    headers = {}
    if mode == "advertised":
        headers["content-length"] = str(MAX_RESPONSE_BYTES + 1)
    elif mode == "streamed":
        stream = BodyStream([b"x" * 8192] * 40)
    elif mode == "compressed":
        headers["content-encoding"] = "gzip"
    elif mode == "bad_length":
        headers["content-length"] = "9" * 5000
    else:
        headers["content-length"] = "3"

    def handle(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=stream, headers=headers)

    result = await HttpModelTransport(transport=httpx.MockTransport(handle)).exchange(
        prepared, send
    )
    assert stream.closed and stream.reads < 40
    assert result.context.transport_error == "response_rejected" and result.body == b""
    assert normalize_transport_receipt(result.context, result.body).outcome == "unknown"


@pytest.mark.parametrize("mode", ["url", "model", "profile", "credential_ref", "binding"])
async def test_exact_send_descriptor_is_enforced_before_any_http(mode: str) -> None:
    prepared, send = prepared_exchange()
    if mode == "binding":
        send = send.model_copy(update={"request_hash": "f" * 64})
    else:
        field, value = {
            "url": ("base_url", "https://dashscope.aliyuncs.com.evil.invalid/compatible-mode/v1"),
            "model": ("model", "qwen3.7-plus"),
            "profile": ("provider_profile", "ark_cn_chat_v3"),
            "credential_ref": ("credential_ref", "env:GRIDCREW_M3_ARK_API_KEY"),
        }[mode]
        prepared = replace(prepared, target=prepared.target.model_copy(update={field: value}))
        prepared = replace(
            prepared,
            token_count=prepared.token_count.model_copy(update={"target": prepared.target}),
        )

    def forbidden(_: httpx.Request) -> httpx.Response:
        raise AssertionError("invalid send must never reach HTTP")

    with pytest.raises(ModelTransportInputError):
        await HttpModelTransport(transport=httpx.MockTransport(forbidden)).exchange(prepared, send)


@pytest.mark.parametrize(
    "mode", ["role", "extra", "duplicate", "bytes", "secret", "tokens", "deadline"]
)
def test_malformed_input_is_rejected_without_payload_in_exception(mode: str) -> None:
    prepared, _ = prepared_exchange()
    if mode == "secret":
        prepared = replace(prepared, credential=SecretStr("private-key\r\nInjected: value"))
    elif mode == "tokens":
        prepared = replace(
            prepared,
            token_count=prepared.token_count.model_copy(update={"input_token_upper_bound": 8001}),
        )
    elif mode == "deadline":
        prepared = replace(
            prepared,
            request=prepared.request.model_copy(
                update={"deadline": datetime.now(UTC) - timedelta(seconds=1)}
            ),
        )
    else:
        raw = {
            "role": b'[{"role":[],"content":"private-prompt"},{}]',
            "extra": b'[{"role":"system","content":"private-prompt","tools":[]},{}]',
            "duplicate": b'[{"role":"system","role":"user","content":"private-prompt"},{}]',
            "bytes": b"private-prompt" * 10000,
        }[mode]
        prepared = replace(
            prepared,
            messages_json=raw,
            token_count=prepared.token_count.model_copy(
                update={"messages_checksum": hashlib.sha256(raw).hexdigest()}
            ),
        )
    with pytest.raises(ModelTransportInputError) as caught:
        HttpModelTransport().validate(prepared)
    assert "private-prompt" not in str(caught.value) and "private-key" not in str(caught.value)


async def test_transport_preserves_cancellation_for_the_journaled_sender_to_record() -> None:
    prepared, send = prepared_exchange()

    async def handle(_: httpx.Request) -> httpx.Response:
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await HttpModelTransport(transport=httpx.MockTransport(handle)).exchange(prepared, send)


async def test_total_deadline_ends_a_stalled_transport_without_implicit_retry() -> None:
    prepared, send = prepared_exchange()
    prepared = replace(
        prepared,
        request=prepared.request.model_copy(
            update={"deadline": datetime.now(UTC) + timedelta(milliseconds=30)}
        ),
    )
    calls = 0

    async def handle(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        await asyncio.Event().wait()
        raise AssertionError("stalled request must end at its total deadline")

    result = await HttpModelTransport(transport=httpx.MockTransport(handle)).exchange(
        prepared, send
    )
    assert calls == 1 and result.context.transport_error == "timeout" and not result.body


async def test_partial_response_failure_closes_stream_and_cannot_be_parsed_as_complete() -> None:
    prepared, send = prepared_exchange()

    class InterruptedBody(BodyStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield b'{"id":"partial-private-response"'
            raise httpx.ReadError("private response disconnected")

    stream = InterruptedBody([])

    def handle(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=stream)

    result = await HttpModelTransport(transport=httpx.MockTransport(handle)).exchange(
        prepared, send
    )
    assert stream.closed and result.context.transport_error == "connection_lost"
    assert not result.body and result.context.http_status is None


@pytest.mark.parametrize(
    "field", ["request_hash", "messages_checksum", "target", "includes_chat_framing"]
)
def test_token_count_cannot_be_reused_for_other_messages_model_or_request(field: str) -> None:
    prepared, _ = prepared_exchange()
    value: object = "f" * 64
    if field == "target":
        value = prepared.target.model_copy(update={"model": "another-model"})
    elif field == "includes_chat_framing":
        value = False
    prepared = replace(prepared, token_count=prepared.token_count.model_copy(update={field: value}))
    with pytest.raises(ModelTransportInputError, match="token_count_differs"):
        HttpModelTransport().validate(prepared)


@pytest.mark.parametrize(
    "field",
    [
        "missing",
        "payload_checksum",
        "messages_checksum",
        "token_count_checksum",
        "call_id",
        "attempt",
        "fence",
    ],
)
async def test_actual_http_requires_its_exact_persisted_input_binding(field: str) -> None:
    prepared, send = prepared_exchange()
    assert prepared.input_binding is not None
    if field == "missing":
        binding = None
    else:
        value: object = "f" * 64
        if field == "call_id":
            from uuid import uuid4

            value = uuid4()
        elif field in {"attempt", "fence"}:
            value = 2
        binding = prepared.input_binding.model_copy(update={field: value})
    prepared = replace(prepared, input_binding=binding)

    def forbidden(_: httpx.Request) -> httpx.Response:
        raise AssertionError("mismatched input proof must never reach HTTP")

    with pytest.raises(ModelTransportInputError, match="persisted_input"):
        await HttpModelTransport(transport=httpx.MockTransport(forbidden)).exchange(prepared, send)


def test_input_encoder_never_reads_a_provider_credential(monkeypatch: pytest.MonkeyPatch) -> None:
    prepared, _ = prepared_exchange()

    def forbidden(_: SecretStr) -> str:
        raise AssertionError("pure payload encoding must never read an API key")

    monkeypatch.setattr(SecretStr, "get_secret_value", forbidden)
    body = encode_chat_payload(
        prepared.request, prepared.target, prepared.messages_json, prepared.token_count
    )
    assert "software-only-credential" not in body.decode()
