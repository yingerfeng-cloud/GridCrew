"""Provider-specific admission rejection classification; no network or billing proof."""

import json
from datetime import timedelta

import pytest
from gridcrew_model_gateway.rejection import is_unaccepted_model_request

from tests.fixtures.m3_model_observations import wire_fixture


@pytest.mark.parametrize(
    "code",
    [
        "Throttling.RateQuota",
        "LimitRequests",
        "limit_requests",
        "Throttling.BurstRate",
        "limit_burst_rate",
    ],
)
def test_only_explicit_frequency_codes_are_unaccepted(code: str) -> None:
    context, _ = wire_fixture()
    context = context.model_copy(update={"http_status": 429})
    body = json.dumps({"error": {"code": code}}).encode()
    assert is_unaccepted_model_request(context, body)


@pytest.mark.parametrize(
    "change",
    [
        "ark",
        "late",
        "unknown",
        "oversized",
        "invalid",
        "usage",
        "list",
        "code_type",
        "case",
    ],
)
def test_ambiguous_envelopes_remain_closed(change: str) -> None:
    context, _ = wire_fixture()
    context = context.model_copy(update={"http_status": 429})
    body = b'{"error":{"code":"Throttling.RateQuota"}}'
    if change == "ark":
        context = context.model_copy(
            update={
                "send": context.send.model_copy(
                    update={
                        "target": context.send.target.model_copy(
                            update={"provider_profile": "ark_cn_chat_v3"}
                        ),
                    }
                )
            }
        )
    elif change == "late":
        context = context.model_copy(
            update={"received_at": context.request.deadline + timedelta(seconds=1)}
        )
    elif change == "unknown":
        context = context.model_copy(
            update={"http_status": None, "received_at": None, "transport_error": "timeout"}
        )
    elif change == "oversized":
        body = b" " * 262145 + body
    elif change == "invalid":
        body = b"\xff"
    elif change == "usage":
        body = b'{"error":{"code":"Throttling.RateQuota"},"usage":null}'
    elif change == "list":
        body = b"[]"
    elif change == "code_type":
        body = b'{"error":{"code":["Throttling.RateQuota"]}}'
    else:
        body = b'{"error":{"code":"throttling.ratequota"}}'
    assert not is_unaccepted_model_request(context, body)
