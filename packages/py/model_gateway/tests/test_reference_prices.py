"""Frozen reference data only; these tests make no account or billing claims."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from gridcrew_contracts.model_reference_prices import ModelReferencePriceDocument
from gridcrew_contracts.model_targets import ModelAccountPriceDocument
from gridcrew_model_gateway.reference_prices import FrozenPublicModelPrices
from pydantic import ValidationError

from tests.fixtures.m3_model_sending import prepared_exchange


@pytest.mark.parametrize(
    "primary,input_rate,output_rate", [(True, "0.20", "0.80"), (False, "0.80", "2.70")]
)
def test_original_snapshot_binds_exact_target_without_account_quote_claim(
    primary: bool,
    input_rate: str,
    output_rate: str,
) -> None:
    prepared, _ = prepared_exchange(primary=primary)
    now = datetime.now(UTC)
    doc = FrozenPublicModelPrices().quote(
        prepared.target, "a" * 64, now, now + timedelta(minutes=5)
    )
    assert doc.input_cny_per_million == Decimal(input_rate)
    assert doc.output_cny_per_million == Decimal(output_rate)
    assert doc.status == "public_reference_only" and not doc.account_price_verified
    assert not doc.account_billing_verified and doc.snapshot_checked_on == "2026-10-12"
    assert not doc.cache_discount_assumed and not doc.free_credit_assumed
    with pytest.raises(ValidationError):
        ModelAccountPriceDocument.model_validate(doc.model_dump())


@pytest.mark.parametrize(
    "field,value",
    [("model", "foreign"), ("price_version", "foreign"), ("provider_profile", "ark_cn_chat_v3")],
)
def test_mismatched_exact_model_or_price_version_has_no_reference(field: str, value: Any) -> None:
    prepared, _ = prepared_exchange()
    now = datetime.now(UTC)
    with pytest.raises(ValueError, match="Exact target"):
        FrozenPublicModelPrices().quote(
            prepared.target.model_copy(update={field: value}),
            "a" * 64,
            now,
            now + timedelta(minutes=1),
        )


def test_changed_or_missing_snapshot_is_not_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "gridcrew_model_gateway.reference_prices.files",
        lambda _: SimpleNamespace(joinpath=lambda _: SimpleNamespace(read_bytes=lambda: b"forged")),
    )
    with pytest.raises(ValueError, match="snapshot differs"):
        FrozenPublicModelPrices()


@pytest.mark.parametrize(
    "changes",
    [
        {"account_price_verified": True},
        {"account_billing_verified": True},
        {"status": "account_quote_confirmed"},
    ],
)
def test_reference_document_cannot_upgrade_itself_to_verified_account_or_bill(
    changes: dict[str, Any],
) -> None:
    p, _ = prepared_exchange()
    now = datetime.now(UTC)
    doc = FrozenPublicModelPrices().quote(p.target, "a" * 64, now, now + timedelta(minutes=1))
    with pytest.raises(ValidationError):
        ModelReferencePriceDocument.model_validate({**doc.model_dump(), **changes})
