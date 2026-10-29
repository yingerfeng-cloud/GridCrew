"""Bounded nonstreaming supplier replies, not authorization, billing or valid Agent decisions."""

import hashlib
from dataclasses import dataclass, field
from typing import Literal

from gridcrew_contracts.gateways import CallCost, TokenUsage
from gridcrew_contracts.json_values import JsonShapeError, decode_json

Profile = Literal["bailian_cn_chat_v1", "ark_cn_chat_v3", "openai_global_chat_v1"]
Disposition = Literal["candidate", "http_error", "malformed", "blocked", "incomplete"]
UsageStatus = Literal["reported", "partial", "missing", "invalid"]


@dataclass(frozen=True, slots=True)
class ChatReplyObservation:
    profile: Profile
    http_status: int
    response_checksum: str
    disposition: Disposition
    reason_code: str
    usage: TokenUsage
    usage_status: UsageStatus
    # All supplier strings are untrusted and excluded from accidental diagnostics.
    actual_model: str | None = field(repr=False)
    completion_id: str | None = field(repr=False)
    provider_request_id: str | None = field(repr=False)
    finish_reason: str | None = field(repr=False)
    content: bytes | None = field(repr=False)

    @property
    def cost(self) -> CallCost:
        # Reported usage and a public/confirmed quote are not an actual invoice.
        return CallCost(status="unknown")


def _text(value: object, maximum: int = 256) -> str | None:
    if not isinstance(value, str) or not 0 < len(value) <= maximum or value != value.strip():
        return None
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        return None
    try:
        value.encode("utf-8", errors="strict")
    except UnicodeError:
        return None
    return value


def _counter(value: object) -> int | None:
    if value is None:
        return None
    if type(value) is not int or not 0 <= value <= 2147483647:
        raise ValueError("invalid_usage_counter")
    return value


def _usage(value: object) -> tuple[TokenUsage, UsageStatus]:
    if value is None:
        return TokenUsage(), "missing"
    try:
        if not isinstance(value, dict):
            raise ValueError("invalid_usage_object")
        fields: dict[str, int | None] = {
            "input_tokens": _counter(value.get("prompt_tokens")),
            "output_tokens": _counter(value.get("completion_tokens")),
        }
        for key, target, member in (
            ("prompt_tokens_details", "cached_input_tokens", "cached_tokens"),
            ("completion_tokens_details", "reasoning_output_tokens", "reasoning_tokens"),
        ):
            details = value.get(key)
            if details is not None and not isinstance(details, dict):
                raise ValueError("invalid_usage_details")
            fields[target] = _counter(details.get(member)) if details is not None else None
        total = _counter(value.get("total_tokens"))
        input_count, output_count = fields["input_tokens"], fields["output_tokens"]
        if total is not None and input_count is not None and output_count is not None:
            if total != input_count + output_count:
                raise ValueError("inconsistent_usage_total")
        usage = TokenUsage.model_validate(fields)
        status: UsageStatus = (
            "reported" if input_count is not None and output_count is not None else "partial"
        )
        return usage, status
    except ValueError:
        return TokenUsage(), "invalid"


def decode_chat_reply(
    profile: Profile,
    http_status: int,
    body: bytes,
    *,
    provider_request_id: str | None = None,
) -> ChatReplyObservation:
    """No I/O, credentials, price arithmetic, retry, Evidence write or result application."""
    if (
        profile not in {"bailian_cn_chat_v1", "ark_cn_chat_v3", "openai_global_chat_v1"}
        or type(http_status) is not int
        or not 200 <= http_status <= 599
    ):
        raise ValueError("invalid_provider_response_envelope")
    if not isinstance(body, bytes):
        raise ValueError("provider_response_bytes_required")
    checksum = hashlib.sha256(body).hexdigest()
    model = completion = finish = None
    usage = TokenUsage()
    usage_status: UsageStatus = "missing"

    def observation(
        disposition: Disposition, reason: str, content: bytes | None = None
    ) -> ChatReplyObservation:
        return ChatReplyObservation(
            profile,
            http_status,
            checksum,
            disposition,
            reason,
            usage,
            usage_status,
            model,
            completion,
            _text(provider_request_id),
            finish,
            content,
        )

    # Bound structured parsing. A transport must also bound bytes while reading the response.
    if len(body) > 262144:
        return observation("malformed", "wire.response_size")
    try:
        value = decode_json(body, max_bytes=262144, max_depth=16, max_nodes=8192)
    except JsonShapeError:
        return observation("http_error" if http_status != 200 else "malformed", "wire.invalid_json")
    if not isinstance(value, dict):
        return observation(
            "http_error" if http_status != 200 else "malformed", "wire.response_object"
        )
    model, completion = _text(value.get("model")), _text(value.get("id"))
    usage, usage_status = _usage(value.get("usage"))
    if profile == "openai_global_chat_v1":
        raw_usage = value.get("usage")
        details = raw_usage.get("prompt_tokens_details") if isinstance(raw_usage, dict) else None
        writes = details.get("cache_write_tokens", 0) if isinstance(details, dict) else 0
        # Missing counters still follow normal missing/partial handling; a paid cache-write
        # contradicts the exact no-breakpoint request and cannot receive an ordinary-price estimate.
        if type(writes) is not int or writes != 0:
            usage, usage_status = TokenUsage(), "invalid"
            return observation("blocked", "wire.unexpected_cache_write")
        tier = value.get("service_tier")
        if tier not in (None, "default"):
            usage, usage_status = TokenUsage(), "invalid"
            return observation("blocked", "wire.unexpected_service_tier")
    if http_status != 200:
        return observation("http_error", "wire.http_response_error")
    choices = value.get("choices")
    if (
        value.get("object") != "chat.completion"
        or not isinstance(choices, list)
        or len(choices) != 1
    ):
        return observation("malformed", "wire.nonstreaming_choice_required")
    choice = choices[0]
    if (
        not isinstance(choice, dict)
        or type(choice.get("index")) is not int
        or choice.get("index") != 0
    ):
        return observation("malformed", "wire.invalid_choice_index")
    finish = _text(choice.get("finish_reason"), 64)
    message = choice.get("message")
    if not isinstance(message, dict) or message.get("role") != "assistant":
        return observation("malformed", "wire.assistant_message_required")
    if message.get("tool_calls") not in (None, []) or message.get("function_call") is not None:
        return observation("blocked", "wire.native_tool_call_forbidden")
    if message.get("refusal") not in (None, ""):
        return observation("blocked", "wire.provider_refusal")
    if message.get("reasoning_content") not in (None, "") or (
        profile != "openai_global_chat_v1" and (usage.reasoning_output_tokens or 0) > 0
    ):
        return observation("blocked", "wire.unexpected_reasoning")
    if usage_status == "invalid":
        return observation("blocked", "wire.invalid_usage")
    if finish == "length":
        return observation("incomplete", "wire.output_truncated")
    if finish != "stop":
        return observation("blocked", "wire.unaccepted_finish_reason")
    if model is None:
        return observation("malformed", "wire.actual_model_missing")
    if completion is None:
        return observation("malformed", "wire.completion_id_missing")
    content = message.get("content")
    if not isinstance(content, str) or not content.strip():
        return observation("malformed", "wire.text_response_required")
    try:
        encoded = content.encode("utf-8", errors="strict")
    except UnicodeError:
        return observation("malformed", "wire.invalid_text_encoding")
    if len(encoded) > 65536:
        return observation("malformed", "wire.content_size")
    return observation("candidate", "wire.received_candidate", encoded)
