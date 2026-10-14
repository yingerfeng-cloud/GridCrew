"""Bounded single-request Chinese chat adapters; no implicit SDK, proxy, retry or redirect."""

import asyncio
import hashlib
import json
import re
from datetime import UTC, datetime

import httpx
from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.json_values import JsonShapeError, decode_json
from gridcrew_contracts.model_observations import ModelSendSnapshot, ModelWireContext
from gridcrew_contracts.model_sending import (
    CapturedModelExchange,
    ModelInputTokenCount,
    PreparedModelExchange,
)
from gridcrew_contracts.model_targets import ModelTargetDescriptor

MAX_RESPONSE_BYTES = 262144


class ModelTransportInputError(ValueError):
    """Only constant reasons; never echo request bytes, validation inputs or credentials."""


def _body(prepared: PreparedModelExchange) -> bytes:
    if datetime.now(UTC) >= prepared.request.deadline:
        raise ModelTransportInputError("bounded_current_request_required")
    secret = prepared.credential.get_secret_value()
    if not secret or len(secret) > 8192 or any(ord(c) < 33 or ord(c) > 126 for c in secret):
        raise ModelTransportInputError("invalid_bound_credential")
    return encode_chat_payload(
        prepared.request, prepared.target, prepared.messages_json, prepared.token_count
    )


def encode_chat_payload(
    request: ModelCallRequest,
    target: ModelTargetDescriptor,
    messages_json: bytes,
    token_count: ModelInputTokenCount,
) -> bytes:
    """Pure exact body encoding, also usable for historical input proof without reading a key."""
    r, t, count = request, target, token_count
    if (
        count.request_hash != r.request_hash
        or count.target != t
        or count.messages_checksum != hashlib.sha256(messages_json).hexdigest()
        or count.includes_chat_framing is not True
    ):
        raise ModelTransportInputError("token_count_differs_from_exact_messages_or_target")
    primary = t.target_key == "bailian.cn.flash.20260715"
    if primary:
        endpoint_allowed = t.base_url == "https://dashscope.aliyuncs.com/compatible-mode/v1" or (
            re.fullmatch(
                r"https://[a-zA-Z0-9-]+\.cn-beijing\.maas\.aliyuncs\.com/compatible-mode/v1",
                t.base_url,
            )
            is not None
        )
        expected = (
            "bailian_cn_chat_v1",
            "qwen3.7-flash-2026-07-15",
            "env:GRIDCREW_M3_BAILIAN_API_KEY",
        )
    else:
        endpoint_allowed = t.base_url == "https://ark.cn-beijing.volces.com/api/v3"
        expected = ("ark_cn_chat_v3", "doubao-seed-2-1-lite-260915", "env:GRIDCREW_M3_ARK_API_KEY")
    if not endpoint_allowed or (t.provider_profile, t.model, t.credential_ref) != expected:
        raise ModelTransportInputError("approved_exact_model_endpoint_required")
    if (
        type(count.input_token_upper_bound) is not int
        or not 1 <= count.input_token_upper_bound <= r.max_input_tokens <= 8000
        or not (11 if primary else 1) <= r.max_output_tokens <= 2000
    ):
        raise ModelTransportInputError("bounded_current_request_required")
    try:
        messages = decode_json(messages_json, max_bytes=65536)
    except (JsonShapeError, TypeError):
        raise ModelTransportInputError("bounded_messages_required") from None
    if not isinstance(messages, list) or not 2 <= len(messages) <= 32:
        raise ModelTransportInputError("bounded_messages_required")
    for index, message in enumerate(messages):
        if (
            not isinstance(message, dict)
            or set(message) != {"role", "content"}
            or not isinstance(message["role"], str)
            or message["role"] not in ({"system"} if index == 0 else {"user", "assistant"})
            or not isinstance(message["content"], str)
            or not message["content"]
        ):
            raise ModelTransportInputError("text_only_partitioned_messages_required")
    # Bailian documents up to ten tokens above the requested output cap. Reserve that margin.
    body: dict[str, object] = {
        "model": t.model,
        "messages": messages,
        "stream": False,
        "max_completion_tokens": r.max_output_tokens - (10 if primary else 0),
        "response_format": {"type": "json_object"},
    }
    body.update({"enable_thinking": False} if primary else {"thinking": {"type": "disabled"}})
    return json.dumps(body, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


class _ResponseRejected(Exception):
    pass


class HttpModelTransport:
    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        # Injection is for adapter tests only; production owns its non-retrying TLS transport.
        self._transport = transport

    def validate(self, prepared: PreparedModelExchange) -> None:
        _body(prepared)

    async def exchange(
        self, prepared: PreparedModelExchange, send: ModelSendSnapshot
    ) -> CapturedModelExchange:
        body = _body(prepared)
        request = prepared.request
        binding = prepared.input_binding
        count_bytes = prepared.token_count.model_dump_json().encode()
        if (
            binding is None
            or (
                binding.tenant_id,
                binding.call_id,
                binding.attempt,
                binding.fence,
                binding.request_hash,
            )
            != (send.tenant_id, send.call_id, send.attempt, send.fence, request.request_hash)
            or binding.messages_checksum != hashlib.sha256(prepared.messages_json).hexdigest()
            or binding.payload_checksum != hashlib.sha256(body).hexdigest()
            or binding.token_count_checksum != hashlib.sha256(count_bytes).hexdigest()
        ):
            raise ModelTransportInputError("persisted_input_differs_from_actual_send")
        if (
            send.target != prepared.target
            or send.request_hash != request.request_hash
            or send.tenant_id != request.context.scope.tenant_id
            or send.sent_at > datetime.now(UTC)
        ):
            raise ModelTransportInputError("persisted_exact_send_required")
        remaining = min(60.0, (request.deadline - datetime.now(UTC)).total_seconds())
        if remaining <= 0:
            raise ModelTransportInputError("bounded_current_request_required")
        failure = "connection_lost"
        try:
            async with asyncio.timeout(remaining):
                async with httpx.AsyncClient(
                    transport=self._transport
                    or httpx.AsyncHTTPTransport(retries=0, verify=True, trust_env=False),
                    timeout=httpx.Timeout(remaining, connect=min(5.0, remaining)),
                    follow_redirects=False,
                    trust_env=False,
                ) as client:
                    async with client.stream(
                        "POST",
                        prepared.target.base_url + "/chat/completions",
                        headers={
                            "Authorization": "Bearer " + prepared.credential.get_secret_value(),
                            "Content-Type": "application/json",
                            "Accept": "application/json",
                            "Accept-Encoding": "identity",
                        },
                        content=body,
                    ) as response:
                        length = response.headers.get("content-length")
                        if (
                            response.headers.get("content-encoding", "identity").lower()
                            != "identity"
                            or (
                                length is not None
                                and (
                                    len(length) > 8
                                    or not length.isdecimal()
                                    or int(length) > MAX_RESPONSE_BYTES
                                )
                            )
                            or not 200 <= response.status_code <= 599
                        ):
                            raise _ResponseRejected
                        raw = bytearray()
                        async for chunk in response.aiter_raw(chunk_size=8192):
                            if len(raw) + len(chunk) > MAX_RESPONSE_BYTES:
                                raise _ResponseRejected
                            raw.extend(chunk)
                        if length is not None and len(raw) != int(length):
                            raise _ResponseRejected
                        received = datetime.now(UTC)
                        request_id = response.headers.get("x-request-id")
                        if request_id is not None and (
                            not 1 <= len(request_id) <= 256 or not request_id.isprintable()
                        ):
                            request_id = None
                        return CapturedModelExchange(
                            ModelWireContext(
                                request=request,
                                send=send,
                                observed_at=received,
                                http_status=response.status_code,
                                received_at=received,
                                provider_request_id=request_id,
                            ),
                            bytes(raw),
                        )
        except (TimeoutError, httpx.TimeoutException):
            failure = "timeout"
        except _ResponseRejected:
            failure = "response_rejected"
        except httpx.HTTPError:
            pass
        return CapturedModelExchange(
            ModelWireContext.model_validate(
                {
                    "request": request,
                    "send": send,
                    "observed_at": datetime.now(UTC),
                    "transport_error": failure,
                }
            ),
            b"",
        )
