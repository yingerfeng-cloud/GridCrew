"""Catalog metadata only; explicit transport replacement never calls either provider."""

import asyncio
import hashlib
import json
import os
import stat
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from gridcrew_config import ModelGatewaySettings
from gridcrew_model_gateway.catalog import (
    MAX_BYTES,
    MODEL,
    BailianCatalogClient,
    catalog_endpoint,
    decode_catalog,
)
from pydantic import SecretStr

from scripts import inspect_m3_model_catalog as script

BASE = "https://dashscope.aliyuncs.com/compatible-mode/v1"
MARKER = "catalog-software-only-credential"


class BodyStream(httpx.AsyncByteStream):
    def __init__(self, body: bytes) -> None:
        self.body = body
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for start in range(0, len(self.body), 4096):
            yield self.body[start : start + 4096]

    async def aclose(self) -> None:
        self.closed = True


def catalog_body(*, price: str = "0.25", currency: str | None = None) -> bytes:
    item = {"type": "input_token", "price": price, "price_unit": "per million tokens"}
    if currency is not None:
        item["currency"] = currency
    return json.dumps(
        {
            "success": True,
            "request_id": "software-catalog-request",
            "output": {
                "models": [
                    {
                        "model": MODEL,
                        "description": "Untrusted provider description is not a safe summary.",
                        "model_info": {"max_input_tokens": 131072, "max_output_tokens": 16384},
                        "features": ["structured-outputs", "unknown-feature", "function-calling"],
                        "prices": [{"range_name": "Default", "prices": [item]}],
                    }
                ]
            },
        }
    ).encode()


async def test_single_catalog_get_uses_exact_model_without_generation_or_secret_exports() -> None:
    calls: list[httpx.Request] = []
    raw = catalog_body()
    stream = BodyStream(raw)

    async def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, stream=stream, headers={"content-type": "application/json"})

    observation = await BailianCatalogClient(transport=httpx.MockTransport(handle)).inspect(
        BASE, MODEL, SecretStr(MARKER)
    )
    assert len(calls) == 1 and stream.closed
    request = calls[0]
    assert request.method == "GET" and request.content == b""
    assert str(request.url.copy_with(query=None)) == "https://dashscope.aliyuncs.com/api/v1/models"
    assert dict(request.url.params) == {"model": MODEL, "page_no": "1", "page_size": "1"}
    assert request.headers["authorization"] == "Bearer " + MARKER
    assert request.headers["accept-encoding"] == "identity"
    assert observation.reason_code == "catalog.observed"
    assert observation.body == raw and observation.body_checksum == hashlib.sha256(raw).hexdigest()
    assert (
        observation.request_id_checksum == hashlib.sha256(b"software-catalog-request").hexdigest()
    )
    assert observation.details is not None and observation.details.model_found
    assert observation.details.structured_outputs_listed
    assert observation.details.max_input_tokens == 131072
    assert observation.details.max_output_tokens == 16384
    assert observation.details.features == ("function-calling", "structured-outputs")
    price = observation.details.prices[0]
    assert price.amount == "0.25" and price.unit == "per_1000000_tokens"
    assert price.currency is None  # A Beijing endpoint cannot establish the price currency.
    assert price.tier_checksum == hashlib.sha256(b"Default").hexdigest()
    assert MARKER not in repr(observation)
    assert "Untrusted provider description" not in repr(observation)


@pytest.mark.parametrize("status", [301, 307, 401, 429, 503])
async def test_errors_do_not_retry_follow_redirects_or_preserve_provider_error_text(
    status: int,
) -> None:
    count = 0

    async def handle(_: httpx.Request) -> httpx.Response:
        nonlocal count
        count += 1
        return httpx.Response(
            status,
            stream=BodyStream(b"untrusted error"),
            headers={"location": "https://other.invalid/"},
        )

    observation = await BailianCatalogClient(transport=httpx.MockTransport(handle)).inspect(
        BASE, MODEL, SecretStr(MARKER)
    )
    assert count == 1 and observation.http_status == status
    assert observation.reason_code == "catalog.http_error" and observation.body is None
    assert observation.details is None and observation.body_checksum is None


@pytest.mark.parametrize("error", [httpx.ConnectError, httpx.ReadTimeout])
async def test_network_failure_is_bounded_and_does_not_echo_credentials(
    error: type[httpx.RequestError],
) -> None:
    count = 0

    async def handle(request: httpx.Request) -> httpx.Response:
        nonlocal count
        count += 1
        raise error(MARKER, request=request)

    observation = await BailianCatalogClient(transport=httpx.MockTransport(handle)).inspect(
        BASE, MODEL, SecretStr(MARKER)
    )
    assert count == 1 and observation.reason_code == "catalog.unavailable"
    assert observation.http_status is None and observation.body is None
    assert MARKER not in repr(observation)


@pytest.mark.parametrize(
    "raw,headers",
    [
        (b"x" * (MAX_BYTES + 1), {"content-type": "application/json"}),
        (b"{}", {"content-encoding": "gzip"}),
        (b"{}", {"content-length": str(MAX_BYTES + 1)}),
        (b"{}", {"content-length": "-1"}),
        (b"{}", {"content-length": "9"}),
        (b"{}", {"content-type": "text/html"}),
        (b'{"success":true,"success":false}', {"content-type": "application/json"}),
        (b'{"ignored":"' + MARKER.encode() + b'"}', {"content-type": "application/json"}),
        (
            ('{"ignored":"' + "".join(f"\\u{ord(c):04x}" for c in MARKER) + '"}').encode(),
            {"content-type": "application/json"},
        ),
    ],
)
async def test_bounded_body_validation_discards_rejected_or_secret_echo_responses(
    raw: bytes, headers: dict[str, str]
) -> None:
    stream = BodyStream(raw)

    async def handle(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=stream, headers=headers)

    observation = await BailianCatalogClient(transport=httpx.MockTransport(handle)).inspect(
        BASE, MODEL, SecretStr(MARKER)
    )
    assert stream.closed and observation.reason_code == "catalog.unavailable"
    assert observation.body is None and observation.body_checksum is None
    assert observation.details is None and MARKER not in repr(observation)


@pytest.mark.parametrize(
    "url",
    [
        "http://dashscope.aliyuncs.com/compatible-mode/v1",
        "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
        "https://dashscope.aliyuncs.com.evil.invalid/compatible-mode/v1",
        "https://user:unit@dashscope.aliyuncs.com/compatible-mode/v1",
        BASE + "?other=unit",
        "https://127.0.0.1/compatible-mode/v1",
    ],
)
async def test_unapproved_origin_is_rejected_before_any_http(url: str) -> None:
    async def forbidden(_: httpx.Request) -> httpx.Response:
        pytest.fail("Invalid origin must not use HTTP")

    with pytest.raises(ValueError, match="approved_beijing_endpoint_required"):
        await BailianCatalogClient(transport=httpx.MockTransport(forbidden)).inspect(
            url, MODEL, SecretStr(MARKER)
        )


def test_explicit_workspace_keeps_the_same_beijing_origin() -> None:
    assert catalog_endpoint("https://unit.cn-beijing.maas.aliyuncs.com/compatible-mode/v1") == (
        "https://unit.cn-beijing.maas.aliyuncs.com/api/v1/models"
    )


@pytest.mark.parametrize("model,secret", [("other-model", MARKER), (MODEL, ""), (MODEL, "x\ny")])
async def test_model_and_header_injection_are_rejected_before_any_http(
    model: str, secret: str
) -> None:
    async def forbidden(_: httpx.Request) -> httpx.Response:
        pytest.fail("Invalid configuration must not use HTTP")

    with pytest.raises(ValueError, match="fixed_model_and_private_credential_required"):
        await BailianCatalogClient(transport=httpx.MockTransport(forbidden)).inspect(
            BASE, model, SecretStr(secret)
        )


@pytest.mark.parametrize("price", ["NaN", "Infinity", "-1", "0", "1000001", "1e-9", "invalid"])
def test_unknown_or_unsupported_prices_cannot_become_a_zero_or_valid_quote(price: str) -> None:
    _, details = decode_catalog(catalog_body(price=price))
    assert details.model_found and details.prices == ()


@pytest.mark.parametrize("currency", ["CNY", "USD", "unknown"])
def test_only_explicit_supported_currency_is_reported(currency: str) -> None:
    _, details = decode_catalog(catalog_body(currency=currency))
    assert details.prices[0].currency == (currency if currency != "unknown" else None)


@pytest.mark.parametrize("unit", ["每百万tokens", "per thousand tokens", "元/百万tokens"])
def test_observed_chinese_unit_is_normalized_without_guessing_other_units(unit: str) -> None:
    raw = catalog_body().decode().replace("per million tokens", unit).encode()
    _, details = decode_catalog(raw)
    assert len(details.prices) == (1 if unit == "每百万tokens" else 0)
    if details.prices:
        assert details.prices[0].unit == "per_1000000_tokens"
        assert details.prices[0].currency is None


@pytest.mark.parametrize(
    "body",
    [
        b"{}",
        b'{"success":false}',
        b'{"success":true,"request_id":"unit","output":{"models":null}}',
        catalog_body().replace(b'"request_id": "software-catalog-request"', b'"request_id": ""'),
    ],
)
def test_unconfirmed_or_malformed_envelope_is_not_a_catalog_observation(body: bytes) -> None:
    with pytest.raises(ValueError, match=r"catalog\."):
        decode_catalog(body)


def test_exact_model_missing_does_not_claim_account_access_or_fallback_to_another_model() -> None:
    _, details = decode_catalog(catalog_body().replace(MODEL.encode(), b"other-model"))
    assert not details.model_found and details.prices == ()


async def test_cancellation_propagates_and_never_retries() -> None:
    async def handle(_: httpx.Request) -> httpx.Response:
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await BailianCatalogClient(transport=httpx.MockTransport(handle)).inspect(
            BASE, MODEL, SecretStr(MARKER)
        )


def private_configuration(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ModelGatewaySettings.model_fields:
        monkeypatch.delenv("GRIDCREW_M3_" + name.upper(), raising=False)
    path.write_text(
        "GRIDCREW_M3_PAID_CALLS_AUTHORIZED=true\n"
        "GRIDCREW_M3_EGRESS_MODE=synthetic_non_sensitive\n"
        "GRIDCREW_M3_CALLS_ENABLED=false\n"
        "GRIDCREW_M3_BAILIAN_API_KEY=" + MARKER + "\n"
        "GRIDCREW_M3_ARK_API_KEY=" + MARKER + "\n"
        "GRIDCREW_M3_BAILIAN_PRICE_VERSION=unit-primary\n"
        "GRIDCREW_M3_ARK_PRICE_VERSION=unit-fallback\n"
    )
    path.chmod(0o600)


async def test_controlled_loader_and_private_output_never_publish_account_or_billing_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env, output = tmp_path / ".env.m3", tmp_path / "result"
    await asyncio.to_thread(private_configuration, env, monkeypatch)
    before = await asyncio.to_thread(env.read_bytes)

    async def handle(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, stream=BodyStream(catalog_body()), headers={"content-type": "application/json"}
        )

    monkeypatch.setattr(
        script,
        "BailianCatalogClient",
        lambda: BailianCatalogClient(transport=httpx.MockTransport(handle)),
    )
    report = await script.inspect(env, output)
    assert report["reason_code"] == "catalog.observed"
    assert report["generation_requests"] == 0 and not report["generation_calls_enabled"]
    assert not report["generation_access_verified"] and not report["billing_verified"]
    assert not report["account_access_or_price_Evidence_created"]
    summary = await asyncio.to_thread((output / "summary.json").read_text)
    assert MARKER not in summary and "Untrusted provider description" not in summary
    assert json.loads(json.dumps(report)) == json.loads(summary)
    assert await asyncio.to_thread((output / "response.bin").read_bytes) == catalog_body()
    assert await asyncio.to_thread(env.read_bytes) == before
    assert stat.S_IMODE((await asyncio.to_thread(output.stat)).st_mode) == 0o700
    for name in ("summary.json", "response.bin"):
        info = await asyncio.to_thread((output / name).stat)
        assert stat.S_IMODE(info.st_mode) == 0o600 and info.st_uid == os.getuid()


@pytest.mark.parametrize("condition", ["enabled", "unauthorized", "existing_output", "env_symlink"])
async def test_unsafe_local_setup_stops_before_catalog_http(
    condition: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env, output = tmp_path / ".env.m3", tmp_path / "result"
    await asyncio.to_thread(private_configuration, env, monkeypatch)
    if condition == "enabled":
        monkeypatch.setenv("GRIDCREW_M3_CALLS_ENABLED", "true")
    elif condition == "unauthorized":
        monkeypatch.setenv("GRIDCREW_M3_PAID_CALLS_AUTHORIZED", "false")
    elif condition == "existing_output":
        await asyncio.to_thread(output.mkdir)
    else:
        link = tmp_path / "linked.env"
        await asyncio.to_thread(link.symlink_to, env)
        env = link

    def forbidden() -> BailianCatalogClient:
        pytest.fail("Unsafe setup must not construct a network client")

    monkeypatch.setattr(script, "BailianCatalogClient", forbidden)
    with pytest.raises((OSError, ValueError)):
        await script.inspect(env, output)
