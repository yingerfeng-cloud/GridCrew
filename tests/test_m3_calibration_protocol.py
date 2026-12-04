"""Pure contracts and isolated supplier protocol tests, zero real provider I/O."""

import hashlib
import json
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from gridcrew_contracts.model_calibration import (
    CATALOG_CHECKSUM,
    CalibrationPlan,
    CalibrationProbe,
    CalibrationWire,
    calibration_messages,
)
from gridcrew_contracts.model_sending import ModelInputTokenCount
from gridcrew_model_gateway.calibration import (
    CalibrationHttpTransport,
    encode_calibration_payload,
    observe_calibration,
)
from pydantic import SecretStr, ValidationError

from tests.fixtures.m3_calibration import plan, probe, send


class BodyStream(httpx.AsyncByteStream):
    def __init__(self, raw: bytes) -> None:
        self.raw = raw

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield self.raw


@pytest.mark.parametrize("number", range(1, 5))
def test_compiled_catalog_has_only_bounded_fixed_synthetic_messages(number: int) -> None:
    raw = calibration_messages(number)
    assert len(raw) <= 512
    assert json.loads(raw)[0]["role"] == "system"
    assert (
        CATALOG_CHECKSUM
        == hashlib.sha256(b"\n".join(calibration_messages(n) for n in range(1, 5))).hexdigest()
    )
    with pytest.raises(ValueError):
        calibration_messages(5)


@pytest.mark.parametrize(
    "change",
    [
        {"catalog_checksum": "0" * 64},
        {"reference_price_checksum": "0" * 64},
        {"input_stop_threshold": 9000},
        {"output_token_budget": 65},
        {"request_limit": 9},
        {"task_request_limit": 5},
        {"task_hold_cny": "2.00000000"},
        {"run_hold_limit_cny": "3.00000000"},
        {"metering_status": "verified"},
        {"price_status": "account_quote_confirmed"},
        {"messages": "arbitrary input"},
        {"tenant_id": "00000000-0000-0000-0000-000000000000"},
    ],
)
def test_plan_cannot_expand_scope_or_fabricate_source(change: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        CalibrationPlan.model_validate({**plan().model_dump(), **change})


def test_plan_cannot_add_targets_duplicate_tasks_or_share_principals() -> None:
    p = plan()
    for change in (
        {"tasks": (*p.tasks, p.tasks[0])},
        {"tasks": (p.tasks[0], p.tasks[0])},
        {"tasks": ()},
        {"executor_principal_id": p.requester_principal_id},
        {"expires_at": p.created_at + timedelta(hours=2)},
        {"tasks": (p.tasks[0].model_copy(update={"task_id": uuid4()}),)},
    ):
        with pytest.raises(ValidationError):
            CalibrationPlan.model_validate({**p.model_dump(), **change})
    assert p.hold_cny == 2
    assert plan(targets=1).hold_cny == 1


@pytest.mark.parametrize("number", [True, "1", 0, 5])
def test_probe_numbers_are_strict_and_bounded(number: object) -> None:
    with pytest.raises(ValidationError):
        CalibrationProbe.model_validate({**probe(plan()).model_dump(), "number": number})


@pytest.mark.parametrize("task", [0, 1])
def test_encoder_has_no_tools_cache_stream_or_thinking_and_no_fake_count(task: int) -> None:
    p = plan()
    r = probe(p, task=task)
    body = json.loads(encode_calibration_payload(p, r))
    assert body["messages"] == json.loads(calibration_messages(1))
    assert body["model"] == p.tasks[task].target.model
    assert body["stream"] is False
    assert body["max_completion_tokens"] == (54 if task == 0 else 64)
    assert not {"tools", "functions", "cache", "search", "enable_search"} & body.keys()
    assert (
        body.get("enable_thinking") is False
        if task == 0
        else body["thinking"] == {"type": "disabled"}
    )
    with pytest.raises(ValidationError):
        ModelInputTokenCount.model_validate(r.model_dump())
    with pytest.raises(ValidationError):
        ModelInputTokenCount.model_validate(
            {
                "request_hash": "a" * 64,
                "target": p.tasks[task].target,
                "messages_checksum": "b" * 64,
                "tokenizer_profile": "software",
                "tokenizer_profile_checksum": "c" * 64,
                "input_token_upper_bound": 10,
                "includes_chat_framing": False,
            }
        )


@pytest.mark.parametrize(
    "field,value",
    [
        ("base_url", "https://example.invalid"),
        ("model", "different-model"),
        ("provider_profile", "ark_cn_chat_v3"),
        ("credential_ref", "env:GRIDCREW_M3_ARK_API_KEY"),
        ("price_version", "other-reference"),
    ],
)
def test_exact_approved_target_is_required(field: str, value: str) -> None:
    p = plan()
    changed = p.model_copy(
        update={
            "tasks": (
                p.tasks[0].model_copy(
                    update={
                        "target": p.tasks[0].target.model_copy(update={field: value}),
                    }
                ),
            )
        }
    )
    with pytest.raises(ValueError, match="approved_exact_target"):
        encode_calibration_payload(changed, probe(changed))


def reply(requested_model: str, **change: object) -> bytes:
    value = {
        "id": "software-completion",
        "object": "chat.completion",
        "model": requested_model,
        "usage": {"prompt_tokens": 31, "completion_tokens": 5, "total_tokens": 36},
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": '{"ok":true}'},
            }
        ],
    }
    return json.dumps({**value, **change}).encode()


@pytest.mark.parametrize(
    "change,request_id,expected",
    [
        ({}, "software-request", "framing_unverified"),
        ({"usage": None}, "software-request", "usage_missing"),
        ({"model": "wrong-model"}, "software-request", "model_mismatch"),
        ({}, None, "source_missing"),
        (
            {"usage": {"prompt_tokens": 9000, "completion_tokens": 5}},
            "software-request",
            "token_limit",
        ),
        (
            {"usage": {"prompt_tokens": 31, "completion_tokens": 65}},
            "software-request",
            "token_limit",
        ),
        ({"usage": {"prompt_tokens": -1}}, "software-request", "response_invalid"),
    ],
)
def test_reported_usage_stays_unverified_and_cost_unknown(
    change: dict[str, object], request_id: str | None, expected: str
) -> None:
    p = plan()
    s = send(p)
    wire = CalibrationWire(
        datetime.now(UTC), reply(p.tasks[0].target.model, **change), 200, request_id
    )
    observation = observe_calibration(p, s, wire, str(uuid4()))
    assert observation.stop_reason == expected
    assert observation.actual_cost_status == "unknown"
    assert observation.metering_status == "unverified"


async def test_http_is_one_post_and_never_follows_redirects_or_retries() -> None:
    p = plan()
    s = send(p)
    calls = []

    def upstream(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            307, headers={"location": "https://elsewhere.invalid"}, stream=BodyStream(b"{}")
        )

    wire = await CalibrationHttpTransport(transport=httpx.MockTransport(upstream)).exchange(
        p, s, SecretStr("software-credential")
    )
    assert len(calls) == 1 and wire.http_status == 307
    assert calls[0].method == "POST" and calls[0].url.path.endswith("/chat/completions")
    assert calls[0].headers["accept-encoding"] == "identity"


@pytest.mark.parametrize("mode", ["timeout", "connection", "compressed", "too-large"])
async def test_unknown_transport_preserves_unknown_without_retry(mode: str) -> None:
    p = plan()
    calls = []

    def upstream(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if mode == "timeout":
            raise httpx.ReadTimeout("software injected timeout")
        if mode == "connection":
            raise httpx.ConnectError("software injected loss")
        headers = (
            {"content-encoding": "gzip"} if mode == "compressed" else {"content-length": "262145"}
        )
        return httpx.Response(200, headers=headers, content=b"{}")

    s = send(p)
    wire = await CalibrationHttpTransport(transport=httpx.MockTransport(upstream)).exchange(
        p, s, SecretStr("software-credential")
    )
    assert len(calls) == 1
    assert wire.transport_error is not None
    assert observe_calibration(p, s, wire, str(uuid4())).stop_reason == "unknown_send"


async def test_tampered_or_expired_send_cannot_reach_http() -> None:
    p = plan()
    s = send(p)
    calls = []

    def forbidden(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        raise AssertionError("Rejected send must not reach HTTP")

    transport = CalibrationHttpTransport(transport=httpx.MockTransport(forbidden))
    for changed in (
        replace(s, payload_checksum="a" * 64),
        replace(
            s,
            probe=s.probe.model_copy(update={"deadline": datetime.now(UTC) - timedelta(seconds=1)}),
        ),
    ):
        with pytest.raises(ValueError):
            await transport.exchange(p, changed, SecretStr("software-credential"))
    assert calls == []
