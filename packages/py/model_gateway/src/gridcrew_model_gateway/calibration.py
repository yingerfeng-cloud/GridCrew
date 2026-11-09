"""The diagnostic Model Gateway transport. One bounded POST, without a normal count claim."""

import asyncio
import hashlib
import json
from datetime import UTC, datetime
from typing import Literal

import httpx
from gridcrew_contracts.model_calibration import (
    CalibrationObservation,
    CalibrationPlan,
    CalibrationProbe,
    CalibrationSend,
    CalibrationStop,
    CalibrationWire,
    calibration_messages,
)
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from pydantic import SecretStr

from gridcrew_model_gateway.chat_reply import decode_chat_reply
from gridcrew_model_gateway.http_transport import (
    create_model_http_transport,
    validate_openai_proxy_url,
)


def calibration_target(plan: CalibrationPlan, probe: CalibrationProbe) -> ModelTargetDescriptor:
    if (probe.run_id, probe.tenant_id, probe.plan_checksum) != (
        plan.run_id,
        plan.tenant_id,
        plan.checksum,
    ) or probe.deadline > plan.expires_at:
        raise ValueError("calibration.original_probe_required")
    tasks = [
        t
        for t in plan.tasks
        if (t.task_id, t.target.target_key)
        == (
            probe.task_id,
            probe.target_key,
        )
    ]
    if len(tasks) != 1:
        raise ValueError("calibration.original_target_required")
    target = tasks[0].target
    if target.provider_profile == "openai_global_chat_v1" and (target.region, target.thinking) != (
        "global",
        "none"
        if target.target_key in {"openai.global.luna6.v1", "openai.global.terra61.none.v1"}
        else "low",
    ):
        raise ValueError("calibration.approved_exact_target_required")
    expected = {
        "openai.global.terra61.none.v1": (
            "openai_global_chat_v1",
            "gpt-6.1-terra",
            "https://api.openai.com/v1",
            "env:OPENAI_API_KEY",
            "openai-terra61-none-usd-budget-20261110-v1",
        ),
        "openai.global.luna6.v1": (
            "openai_global_chat_v1",
            "gpt-6-luna",
            "https://api.openai.com/v1",
            "env:OPENAI_API_KEY",
            "openai-luna6-usd-budget-20261106-v1",
        ),
        "openai.global.sol61.v1": (
            "openai_global_chat_v1",
            "gpt-6.1-sol",
            "https://api.openai.com/v1",
            "env:OPENAI_API_KEY",
            "openai-sol61-usd-budget-20261106-v1",
        ),
        "openai.global.terra61.v1": (
            "openai_global_chat_v1",
            "gpt-6.1-terra",
            "https://api.openai.com/v1",
            "env:OPENAI_API_KEY",
            "openai-terra61-usd-budget-20261029-v1",
        ),
        "bailian.cn.qwen38flash.v1": (
            "bailian_cn_chat_v1",
            "qwen3.8-flash",
            "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "env:GRIDCREW_M3_BAILIAN_API_KEY",
            "bailian-cn-qwen38flash-reference-20261025-v1",
        ),
        "bailian.cn.flash.20260715": (
            "bailian_cn_chat_v1",
            "qwen3.7-flash-2026-07-15",
            "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "env:GRIDCREW_M3_BAILIAN_API_KEY",
            "bailian-cn-flash-reference-20261012-v1",
        ),
        "ark.cn.lite.260915": (
            "ark_cn_chat_v3",
            "doubao-seed-2-1-lite-260915",
            "https://ark.cn-beijing.volces.com/api/v3",
            "env:GRIDCREW_M3_ARK_API_KEY",
            "ark-cn-lite-standard-reference-20261012-v1",
        ),
    }[target.target_key]
    if (
        target.provider_profile,
        target.model,
        target.base_url,
        target.credential_ref,
        target.price_version,
    ) != expected:
        raise ValueError("calibration.approved_exact_target_required")
    return target


def encode_calibration_payload(plan: CalibrationPlan, probe: CalibrationProbe) -> bytes:
    target = calibration_target(plan, probe)
    primary = target.provider_profile == "bailian_cn_chat_v1"
    body = {
        "model": target.model,
        "messages": json.loads(calibration_messages(probe.number)),
        "stream": False,
        # Preserve the normal Bailian ten-token overshoot margin within the 64-token budget.
        "max_completion_tokens": 54 if primary else 64,
        "response_format": {"type": "json_object"},
        **({"enable_thinking": False} if primary else {"thinking": {"type": "disabled"}}),
    }
    if target.provider_profile == "openai_global_chat_v1":
        body.pop("thinking", None)
        body.update(
            {
                "reasoning_effort": target.thinking,
                "store": False,
                "service_tier": "default",
                "prompt_cache_options": {"mode": "explicit", "ttl": "30m"},
            }
        )
    return json.dumps(body, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


class CalibrationHttpTransport:
    def __init__(
        self,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        openai_proxy_url: str | None = None,
    ) -> None:
        self._transport = transport
        self._openai_proxy_url = validate_openai_proxy_url(openai_proxy_url)

    def validate(
        self, plan: CalibrationPlan, probe: CalibrationProbe, credential: SecretStr
    ) -> bytes:
        body = encode_calibration_payload(plan, probe)
        secret = credential.get_secret_value()
        if (
            datetime.now(UTC) >= probe.deadline
            or not secret
            or len(secret) > 8192
            or any(ord(c) < 33 or ord(c) > 126 for c in secret)
        ):
            raise ValueError("calibration.current_valid_wire_input_required")
        return body

    async def exchange(
        self, plan: CalibrationPlan, send: CalibrationSend, credential: SecretStr
    ) -> CalibrationWire:
        body = self.validate(plan, send.probe, credential)
        secret = credential.get_secret_value()
        remaining = min(60.0, (send.probe.deadline - datetime.now(UTC)).total_seconds())
        if (
            remaining <= 0
            or send.sent_at > datetime.now(UTC)
            or send.payload_checksum != hashlib.sha256(body).hexdigest()
            or not send.input_evidence_id
            or not send.native.namespace
            or not send.native.workflow_id
            or not send.native.run_id
            or not secret
            or len(secret) > 8192
            or any(ord(c) < 33 or ord(c) > 126 for c in secret)
        ):
            raise ValueError("calibration.current_persisted_send_required")
        target = calibration_target(plan, send.probe)
        error: Literal["timeout", "connection_lost", "response_rejected", "cancelled"] = (
            "connection_lost"
        )
        try:
            async with (
                asyncio.timeout(remaining),
                httpx.AsyncClient(
                    transport=self._transport
                    or create_model_http_transport(target.provider_profile, self._openai_proxy_url),
                    timeout=httpx.Timeout(remaining, connect=min(5.0, remaining)),
                    follow_redirects=False,
                    trust_env=False,
                ) as client,
            ):
                async with client.stream(
                    "POST",
                    target.base_url + "/chat/completions",
                    content=body,
                    headers={
                        "Authorization": "Bearer " + secret,
                        "Content-Type": "application/json",
                        "Accept": "application/json",
                        "Accept-Encoding": "identity",
                    },
                ) as response:
                    length = response.headers.get("content-length")
                    if (
                        response.headers.get("content-encoding", "identity").lower() != "identity"
                        or not 200 <= response.status_code <= 599
                        or (
                            length is not None
                            and (len(length) > 8 or not length.isdecimal() or int(length) > 262144)
                        )
                    ):
                        return CalibrationWire(
                            datetime.now(UTC), b"", transport_error="response_rejected"
                        )
                    raw = bytearray()
                    async for chunk in response.aiter_raw(chunk_size=8192):
                        if len(raw) + len(chunk) > 262144:
                            return CalibrationWire(
                                datetime.now(UTC), b"", transport_error="response_rejected"
                            )
                        raw.extend(chunk)
                    if length is not None and len(raw) != int(length):
                        return CalibrationWire(
                            datetime.now(UTC), b"", transport_error="response_rejected"
                        )
                    request_id = response.headers.get("x-request-id")
                    if request_id is not None and (
                        not 1 <= len(request_id) <= 256 or not request_id.isprintable()
                    ):
                        request_id = None
                    return CalibrationWire(
                        datetime.now(UTC), bytes(raw), response.status_code, request_id
                    )
        except (TimeoutError, httpx.TimeoutException):
            error = "timeout"
        except httpx.HTTPError:
            pass
        return CalibrationWire(datetime.now(UTC), b"", transport_error=error)


def observe_calibration(
    plan: CalibrationPlan, send: CalibrationSend, wire: CalibrationWire, output_evidence_id: str
) -> CalibrationObservation:
    """Preserve source observations; a successful HTTP reply never certifies chat framing."""
    target = calibration_target(plan, send.probe)
    reason: CalibrationStop = "unknown_send"
    reply = None
    if wire.http_status is not None and wire.transport_error is None:
        reply = decode_chat_reply(
            target.provider_profile,
            wire.http_status,
            wire.body,
            provider_request_id=wire.provider_request_id,
        )
        reason = "framing_unverified"
        if reply.disposition != "candidate":
            reason = "response_invalid"
        elif reply.usage_status != "reported":
            reason = "usage_missing"
        elif reply.actual_model != target.model:
            reason = "model_mismatch"
        elif not reply.completion_id or not reply.provider_request_id:
            reason = "source_missing"
        elif (reply.usage.input_tokens or 0) > 8000 or (reply.usage.output_tokens or 0) > 64:
            reason = "token_limit"
        # No target-specific complete-chat framing asset has yet been supplied. Stop here,
        # preserving the first real receipt rather than inventing an explanation or retry.
    return CalibrationObservation.model_validate(
        {
            "probe": send.probe,
            "input_evidence_id": send.input_evidence_id,
            "output_evidence_id": output_evidence_id,
            "response_checksum": hashlib.sha256(wire.body).hexdigest(),
            "observed_at": wire.observed_at,
            "stop_reason": reason,
            **(
                {
                    "usage": reply.usage,
                    "actual_model": reply.actual_model,
                    "completion_id": reply.completion_id,
                    "provider_request_id": reply.provider_request_id,
                }
                if reply is not None
                else {}
            ),
        }
    )
