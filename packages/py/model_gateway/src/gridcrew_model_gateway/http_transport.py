"""Bounded single-request Chinese chat adapters; no implicit SDK, proxy, retry or redirect."""

import asyncio
import hashlib
import json
import re
from collections.abc import Callable
from datetime import UTC, datetime
from time import monotonic
from typing import Literal, cast

import httpx
from gridcrew_application.model_retry_hints import canonical_retry_after
from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.json_values import JsonShapeError, decode_json
from gridcrew_contracts.model_input_estimates import (
    EstimatedModelInputBinding,
    PreparedEstimatedModelExchange,
)
from gridcrew_contracts.model_observations import (
    ModelResponseRetryHint,
    ModelSendSnapshot,
    ModelWireContext,
)
from gridcrew_contracts.model_sending import (
    CapturedModelExchange,
    ModelInputBinding,
    ModelInputTokenCount,
    PreparedModelExchange,
)
from gridcrew_contracts.model_targets import ModelTargetDescriptor

MAX_RESPONSE_BYTES = 262144
ModelTimeoutKind = Literal["connect", "pool", "read", "write", "overall", "other"]
ModelTimeoutPhase = Literal["initializing", "request", "headers", "body"]
ModelTimeoutObserver = Callable[[ModelTimeoutKind, ModelTimeoutPhase, float, float, float], None]


class ModelTransportInputError(ValueError):
    """Only constant reasons; never echo request bytes, validation inputs or credentials."""


def openai_client_request_id(send: ModelSendSnapshot) -> str:
    """Derive the provider lookup ID from the durable, exact send attempt."""
    identity = (
        f"gridcrew/openai/v1/{send.tenant_id.hex}/{send.call_id.hex}/{send.attempt}/{send.fence}"
    )
    return hashlib.sha256(identity.encode("ascii")).hexdigest()


def _body(
    prepared: PreparedModelExchange | PreparedEstimatedModelExchange,
    *,
    estimated_inputs_enabled: bool = False,
) -> bytes:
    if (
        isinstance(prepared, PreparedEstimatedModelExchange)
        and estimated_inputs_enabled is not True
    ):
        raise ModelTransportInputError("estimated_input_mode_disabled")
    if datetime.now(UTC) >= prepared.request.deadline:
        raise ModelTransportInputError("bounded_current_request_required")
    secret = prepared.credential.get_secret_value()
    if not secret or len(secret) > 8192 or any(ord(c) < 33 or ord(c) > 126 for c in secret):
        raise ModelTransportInputError("invalid_bound_credential")
    if isinstance(prepared, PreparedEstimatedModelExchange):
        from gridcrew_model_gateway.input_estimates import encode_estimated_chat_payload

        return encode_estimated_chat_payload(
            prepared.request,
            prepared.target,
            prepared.messages_json,
            prepared.estimate,
            enabled=estimated_inputs_enabled,
        )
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
    if not isinstance(count, ModelInputTokenCount):
        raise ModelTransportInputError("complete_chat_token_count_required")
    if (
        count.request_hash != r.request_hash
        or count.target != t
        or count.messages_checksum != hashlib.sha256(messages_json).hexdigest()
        or count.includes_chat_framing is not True
    ):
        raise ModelTransportInputError("token_count_differs_from_exact_messages_or_target")
    if (
        type(count.input_token_upper_bound) is not int
        or not 1 <= count.input_token_upper_bound <= r.max_input_tokens
    ):
        raise ModelTransportInputError("bounded_current_request_required")
    return _encode_text_chat_payload(r, t, messages_json)


def _encode_text_chat_payload(
    request: ModelCallRequest,
    target: ModelTargetDescriptor,
    messages_json: bytes,
    *,
    regular_service_tier: bool = False,
) -> bytes:
    """Shared text-only wire shape; callers separately establish their measurement mode."""
    r, t = request, target
    openai_models = {
        "openai.global.terra61.v1": "gpt-6.1-terra",
        "openai.global.terra61.none.v1": "gpt-6.1-terra",
        "openai.global.luna6.v1": "gpt-6-luna",
        "openai.global.sol61.v1": "gpt-6.1-sol",
    }
    openai = t.target_key in openai_models
    if (t.region, t.interface, t.thinking, t.modality) != (
        (
            "global",
            "chat_completions",
            "none"
            if t.target_key in {"openai.global.luna6.v1", "openai.global.terra61.none.v1"}
            else "low",
            "text",
        )
        if openai
        else (
            "cn-beijing",
            "chat_completions",
            "disabled",
            "text",
        )
    ):
        raise ModelTransportInputError("approved_exact_model_endpoint_required")
    primary = t.target_key in {"bailian.cn.flash.20260715", "bailian.cn.qwen38flash.v1"}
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
            "qwen3.8-flash"
            if t.target_key == "bailian.cn.qwen38flash.v1"
            else "qwen3.7-flash-2026-07-15",
            "env:GRIDCREW_M3_BAILIAN_API_KEY",
        )
    elif openai:
        endpoint_allowed = t.base_url == "https://api.openai.com/v1"
        expected = ("openai_global_chat_v1", openai_models[t.target_key], "env:OPENAI_API_KEY")
    elif t.target_key == "ark.cn.lite.260915":
        endpoint_allowed = t.base_url == "https://ark.cn-beijing.volces.com/api/v3"
        expected = ("ark_cn_chat_v3", "doubao-seed-2-1-lite-260915", "env:GRIDCREW_M3_ARK_API_KEY")
    else:
        raise ModelTransportInputError("approved_exact_model_endpoint_required")
    if not endpoint_allowed or (t.provider_profile, t.model, t.credential_ref) != expected:
        raise ModelTransportInputError("approved_exact_model_endpoint_required")
    if (
        type(r.max_input_tokens) is not int
        or not 1 <= r.max_input_tokens <= 8000
        or type(r.max_output_tokens) is not int
        or not (11 if primary else 1) <= r.max_output_tokens <= 4096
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
    from gridcrew_model_gateway.native_output import encode_native_output

    try:
        native = encode_native_output(r, t, cast(list[dict[str, str]], messages))
    except ValueError:
        raise ModelTransportInputError("native_output_projection_invalid") from None
    if native is not None:
        body["messages"], body["response_format"] = native
    if openai:
        body.update(
            {
                "reasoning_effort": t.thinking,
                "store": False,
                "prompt_cache_options": {"mode": "explicit", "ttl": "30m"},
                "service_tier": "default",
            }
        )
    else:
        body.update({"enable_thinking": False} if primary else {"thinking": {"type": "disabled"}})
    if not primary and regular_service_tier:
        body["service_tier"] = "default"
    return json.dumps(body, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


class _ResponseRejected(Exception):
    pass


def validate_openai_proxy_url(value: str | None) -> str | None:
    """Only the explicitly configured, observed loopback HTTP tunnel is allowed."""
    if value is not None and (type(value) is not str or value != "http://127.0.0.1:15236"):
        raise ModelTransportInputError("approved_openai_loopback_http_proxy_required")
    return value


def create_model_http_transport(
    profile: str, openai_proxy_url: str | None
) -> httpx.AsyncHTTPTransport:
    """Preserve legacy direct constructor shape; route only the exact OpenAI profile."""
    proxy_url = validate_openai_proxy_url(openai_proxy_url)
    if profile == "openai_global_chat_v1" and proxy_url is not None:
        return httpx.AsyncHTTPTransport(retries=0, verify=True, trust_env=False, proxy=proxy_url)
    return httpx.AsyncHTTPTransport(retries=0, verify=True, trust_env=False)


class HttpModelTransport:
    def __init__(
        self,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        estimated_inputs_enabled: bool = False,
        openai_proxy_url: str | None = None,
        observer: ModelTimeoutObserver | None = None,
    ) -> None:
        # Injection is for adapter tests only; production owns its non-retrying TLS transport.
        self._transport = transport
        self._estimated_inputs_enabled = estimated_inputs_enabled
        self._openai_proxy_url = validate_openai_proxy_url(openai_proxy_url)
        self._observer = observer

    def validate(self, prepared: PreparedModelExchange | PreparedEstimatedModelExchange) -> None:
        _body(prepared, estimated_inputs_enabled=self._estimated_inputs_enabled)

    async def exchange(
        self,
        prepared: PreparedModelExchange | PreparedEstimatedModelExchange,
        send: ModelSendSnapshot,
    ) -> CapturedModelExchange:
        body = _body(prepared, estimated_inputs_enabled=self._estimated_inputs_enabled)
        request = prepared.request
        binding = prepared.input_binding
        if isinstance(prepared, PreparedEstimatedModelExchange):
            if not isinstance(binding, EstimatedModelInputBinding):
                raise ModelTransportInputError("persisted_input_differs_from_actual_send")
            measurement_bytes = prepared.estimate.model_dump_json().encode()
            measurement_checksum = binding.input_estimate_checksum
        else:
            if not isinstance(binding, ModelInputBinding):
                raise ModelTransportInputError("persisted_input_differs_from_actual_send")
            measurement_bytes = prepared.token_count.model_dump_json().encode()
            measurement_checksum = binding.token_count_checksum
        if (
            (
                binding.tenant_id,
                binding.call_id,
                binding.attempt,
                binding.fence,
                binding.request_hash,
            )
            != (send.tenant_id, send.call_id, send.attempt, send.fence, request.request_hash)
            or binding.messages_checksum != hashlib.sha256(prepared.messages_json).hexdigest()
            or binding.payload_checksum != hashlib.sha256(body).hexdigest()
            or measurement_checksum != hashlib.sha256(measurement_bytes).hexdigest()
        ):
            raise ModelTransportInputError("persisted_input_differs_from_actual_send")
        if (
            send.target != prepared.target
            or send.request_hash != request.request_hash
            or send.tenant_id != request.context.scope.tenant_id
            or send.sent_at > datetime.now(UTC)
        ):
            raise ModelTransportInputError("persisted_exact_send_required")
        now = datetime.now(UTC)
        window = send.native_window
        if request.context.owner_type == "task":
            if window is None or (
                window.tenant_id,
                window.task_id,
                window.binding.run_generation,
            ) != (
                request.context.scope.tenant_id,
                request.context.owner_id,
                request.context.run_generation,
            ):
                raise ModelTransportInputError("actual_native_send_window_required")
            if window.started_at > now:
                raise ModelTransportInputError("actual_native_send_window_required")
        remaining = (
            window.transport_seconds(request.deadline, now)
            if window is not None
            else min(60.0, (request.deadline - now).total_seconds())
        )
        if remaining <= 0:
            raise ModelTransportInputError("bounded_current_request_required")
        failure = "connection_lost"
        # Proxy/TLS setup shares the same original exchange window as the
        # response. A shorter independent connect timer can discard a usable
        # native window before any response arrives. The outer timeout still
        # bounds the entire exchange; this adds neither time nor a retry.
        connect_cap = remaining
        phase: ModelTimeoutPhase = "initializing"
        started = monotonic()
        timeout = asyncio.timeout(remaining)
        try:
            async with timeout:
                async with httpx.AsyncClient(
                    transport=self._transport
                    or create_model_http_transport(
                        prepared.target.provider_profile, self._openai_proxy_url
                    ),
                    timeout=httpx.Timeout(remaining, connect=connect_cap),
                    follow_redirects=False,
                    trust_env=False,
                ) as client:
                    phase = "request"
                    headers = {
                        "Authorization": "Bearer " + prepared.credential.get_secret_value(),
                        "Content-Type": "application/json",
                        "Accept": "application/json",
                        "Accept-Encoding": "identity",
                    }
                    if prepared.target.provider_profile == "openai_global_chat_v1":
                        headers["X-Client-Request-Id"] = openai_client_request_id(send)
                    async with client.stream(
                        "POST",
                        prepared.target.base_url + "/chat/completions",
                        headers=headers,
                        content=body,
                    ) as response:
                        phase = "headers"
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
                        phase = "body"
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
                        retry_hint = None
                        if (
                            prepared.target.provider_profile == "openai_global_chat_v1"
                            and response.status_code == 429
                        ):
                            hints = response.headers.get_list("retry-after")
                            if not hints:
                                retry_hint = ModelResponseRetryHint(status="absent")
                            elif len(hints) == 1 and 1 <= len(hints[0]) <= 128:
                                value = canonical_retry_after(hints[0])
                                retry_hint = (
                                    ModelResponseRetryHint(status="present", value=value)
                                    if value is not None
                                    else ModelResponseRetryHint(status="invalid")
                                )
                            else:
                                retry_hint = ModelResponseRetryHint(status="invalid")
                        return CapturedModelExchange(
                            ModelWireContext(
                                request=request,
                                send=send,
                                observed_at=received,
                                http_status=response.status_code,
                                received_at=received,
                                provider_request_id=request_id,
                                retry_hint=retry_hint,
                            ),
                            bytes(raw),
                        )
        except (TimeoutError, httpx.TimeoutException) as error:
            failure = "timeout"
            kind: ModelTimeoutKind = "other"
            if timeout.expired():
                kind = "overall"
            elif isinstance(error, httpx.ConnectTimeout):
                kind = "connect"
            elif isinstance(error, httpx.PoolTimeout):
                kind = "pool"
            elif isinstance(error, httpx.ReadTimeout):
                kind = "read"
            elif isinstance(error, httpx.WriteTimeout):
                kind = "write"
            if self._observer is not None:
                try:
                    self._observer(
                        kind, phase, remaining, connect_cap, max(0.0, monotonic() - started)
                    )
                except BaseException:  # noqa: S110 -- passive observer must not replace the result.
                    # Passive diagnostics cannot replace a timeout result or cancel business work.
                    pass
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
