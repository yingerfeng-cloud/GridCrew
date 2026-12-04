"""One read-only provider catalog query for local setup; no generation or execution permit."""

import asyncio
import hashlib
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Literal, cast

import httpx
from gridcrew_contracts.json_values import JsonShapeError, decode_json
from pydantic import SecretStr

MODEL = "qwen3.7-flash-2026-07-15"
MAX_BYTES = 262144
KNOWN_FEATURES = frozenset(
    {"function-calling", "structured-outputs", "web-search", "cache", "batch"}
)


def catalog_endpoint(base_url: str) -> str:
    if (
        base_url != "https://dashscope.aliyuncs.com/compatible-mode/v1"
        and re.fullmatch(
            r"https://[a-zA-Z0-9-]+\.cn-beijing\.maas\.aliyuncs\.com/compatible-mode/v1", base_url
        )
        is None
    ):
        raise ValueError("catalog.approved_beijing_endpoint_required")
    return base_url.removesuffix("/compatible-mode/v1") + "/api/v1/models"


@dataclass(frozen=True, slots=True)
class CatalogPrice:
    billing_item: Literal["input_token", "output_token"]
    amount: str
    unit: Literal["per_1000000_tokens"]
    tier_checksum: str
    currency: Literal["CNY", "USD"] | None


@dataclass(frozen=True, slots=True)
class CatalogDetails:
    model_found: bool
    max_input_tokens: int | None = None
    max_output_tokens: int | None = None
    structured_outputs_listed: bool = False
    features: tuple[str, ...] = ()
    prices: tuple[CatalogPrice, ...] = ()


@dataclass(frozen=True, slots=True)
class CatalogObservation:
    endpoint: str
    model: str
    observed_at: datetime
    http_status: int | None
    reason_code: str
    request_id_checksum: str | None = None
    details: CatalogDetails | None = None
    body: bytes | None = field(default=None, repr=False)

    @property
    def body_checksum(self) -> str | None:
        return hashlib.sha256(self.body).hexdigest() if self.body is not None else None


def _positive_integer(value: object) -> int | None:
    return value if type(value) is int and 1 <= value <= 2147483647 else None


def decode_catalog(body: bytes) -> tuple[str, CatalogDetails]:
    """Extract metadata; catalog visibility and prices never prove inference access or billing."""
    value = decode_json(body, max_bytes=MAX_BYTES, max_depth=16, max_nodes=8192)
    if not isinstance(value, dict) or value.get("success") is not True:
        raise ValueError("catalog.unsuccessful_envelope")
    request_id = value.get("request_id")
    output = value.get("output")
    if (
        not isinstance(request_id, str)
        or not 1 <= len(request_id) <= 256
        or not request_id.isascii()
        or not request_id.isprintable()
        or not isinstance(output, dict)
        or not isinstance(output.get("models"), list)
    ):
        raise ValueError("catalog.invalid_envelope")
    models = output["models"]
    assert isinstance(models, list)
    if len(models) > 20:
        raise ValueError("catalog.model_limit")
    matches = [m for m in models if isinstance(m, dict) and m.get("model") == MODEL]
    if len(matches) > 1:
        raise ValueError("catalog.ambiguous_model")
    identity = hashlib.sha256(request_id.encode()).hexdigest()
    if not matches:
        return identity, CatalogDetails(False)
    model = matches[0]
    info = model.get("model_info")
    info = info if isinstance(info, dict) else {}
    raw_features = model.get("features")
    features = (
        tuple(sorted({f for f in raw_features if isinstance(f, str) and f in KNOWN_FEATURES}))
        if isinstance(raw_features, list)
        else ()
    )
    prices = []
    tiers = model.get("prices")
    if isinstance(tiers, list) and len(tiers) <= 16:
        for tier in tiers:
            if not isinstance(tier, dict):
                continue
            name = tier.get("range_name")
            items = tier.get("prices")
            if (
                not isinstance(name, str)
                or not 1 <= len(name) <= 128
                or not isinstance(items, list)
                or len(items) > 16
            ):
                continue
            tier_hash = hashlib.sha256(name.encode()).hexdigest()
            for item in items:
                if not isinstance(item, dict):
                    continue
                direction, amount, unit = (
                    item.get("type"),
                    item.get("price"),
                    item.get("price_unit"),
                )
                if (
                    not isinstance(direction, str)
                    or direction not in {"input_token", "output_token"}
                    or not isinstance(amount, str)
                    or len(amount) > 32
                    or unit not in ("per million tokens", "每百万tokens")
                ):
                    continue
                try:
                    number = Decimal(amount)
                except InvalidOperation:
                    continue
                exponent = number.as_tuple().exponent
                if (
                    not number.is_finite()
                    or number <= 0
                    or number > 1000000
                    or not isinstance(exponent, int)
                    or exponent < -8
                ):
                    continue
                currency = item.get("currency")
                # Catalog unit/region alone cannot establish the price currency.
                prices.append(
                    CatalogPrice(
                        cast(Literal["input_token", "output_token"], direction),
                        str(number),
                        "per_1000000_tokens",
                        tier_hash,
                        cast(Literal["CNY", "USD"], currency)
                        if isinstance(currency, str) and currency in {"CNY", "USD"}
                        else None,
                    )
                )
    return identity, CatalogDetails(
        True,
        _positive_integer(info.get("max_input_tokens")),
        _positive_integer(info.get("max_output_tokens")),
        "structured-outputs" in features,
        features,
        tuple(prices),
    )


class BailianCatalogClient:
    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._transport = transport

    async def inspect(self, base_url: str, model: str, credential: SecretStr) -> CatalogObservation:
        endpoint = catalog_endpoint(base_url)
        secret = credential.get_secret_value()
        if (
            model != MODEL
            or not secret
            or len(secret) > 8192
            or any(ord(c) < 33 or ord(c) > 126 for c in secret)
        ):
            raise ValueError("catalog.fixed_model_and_private_credential_required")
        status = None
        try:
            async with (
                asyncio.timeout(10),
                httpx.AsyncClient(
                    transport=self._transport
                    or httpx.AsyncHTTPTransport(retries=0, verify=True, trust_env=False),
                    timeout=httpx.Timeout(10, connect=5),
                    trust_env=False,
                    follow_redirects=False,
                ) as client,
            ):
                async with client.stream(
                    "GET",
                    endpoint,
                    params={"model": MODEL, "page_no": "1", "page_size": "1"},
                    headers={
                        "Authorization": "Bearer " + secret,
                        "Accept": "application/json",
                        "Accept-Encoding": "identity",
                    },
                ) as response:
                    status = response.status_code
                    length = response.headers.get("content-length")
                    if response.headers.get(
                        "content-encoding", "identity"
                    ).lower() != "identity" or (
                        length is not None
                        and (len(length) > 8 or not length.isdecimal() or int(length) > MAX_BYTES)
                    ):
                        raise ValueError("catalog.response_rejected")
                    raw = bytearray()
                    async for chunk in response.aiter_raw(chunk_size=8192):
                        if len(raw) + len(chunk) > MAX_BYTES:
                            raise ValueError("catalog.response_rejected")
                        raw.extend(chunk)
                    if length is not None and len(raw) != int(length):
                        raise ValueError("catalog.response_rejected")
                    if secret.encode() in raw:
                        raise ValueError("catalog.response_rejected")
                    if status != 200:
                        return CatalogObservation(
                            endpoint, model, datetime.now(UTC), status, "catalog.http_error"
                        )
                    if (
                        response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                        != "application/json"
                    ):
                        raise ValueError("catalog.response_rejected")
                    # Reject escaped credential echoes before hashing or persisting a response.
                    values = [
                        decode_json(bytes(raw), max_bytes=MAX_BYTES, max_depth=16, max_nodes=8192)
                    ]
                    while values:
                        value = values.pop()
                        if isinstance(value, str) and secret in value:
                            raise ValueError("catalog.response_rejected")
                        if isinstance(value, dict):
                            values.extend(value.values())
                            values.extend(value.keys())
                        elif isinstance(value, list):
                            values.extend(value)
                    request_id, details = decode_catalog(bytes(raw))
                    return CatalogObservation(
                        endpoint,
                        model,
                        datetime.now(UTC),
                        status,
                        "catalog.observed" if details.model_found else "catalog.model_not_returned",
                        request_id,
                        details,
                        bytes(raw),
                    )
        except (ValueError, JsonShapeError, httpx.HTTPError, TimeoutError, UnicodeError):
            return CatalogObservation(
                endpoint, model, datetime.now(UTC), status, "catalog.unavailable"
            )
