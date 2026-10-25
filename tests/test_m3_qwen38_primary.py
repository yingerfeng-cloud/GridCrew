"""Synthetic software checks for the user-authorized switch, never account or billing proof."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from gridcrew_config.model_gateway import ModelGatewaySettings
from gridcrew_config.model_targets import ModelTargetInventory
from gridcrew_contracts.model_calibration import CalibrationPlan, calibration_identity
from gridcrew_contracts.model_reference_prices import (
    QWEN38_REFERENCE_PRICE_SNAPSHOT,
    REFERENCE_PRICE_SNAPSHOT,
    ModelReferencePriceDocument,
)
from gridcrew_contracts.runtime_policies import ModelPolicyDefinition
from gridcrew_model_gateway.calibration import encode_calibration_payload
from gridcrew_model_gateway.http_transport import _encode_text_chat_payload
from gridcrew_model_gateway.reference_prices import FrozenPublicModelPrices
from gridcrew_worker_agent.model_calibration import verify_calibration_reference
from pydantic import SecretStr

from scripts.m3_calibration_package import reference_selection
from tests.fixtures.m3_calibration import plan, probe
from tests.fixtures.m3_model_sending import prepared_exchange

NEW_KEY = "bailian.cn.qwen38flash.v1"
NEW_PRICE = "bailian-cn-qwen38flash-reference-20261025-v1"


def test_selected_inventory_uses_new_primary_without_rebinding_old_alias() -> None:
    settings = ModelGatewaySettings(
        paid_calls_authorized=True,
        egress_mode="synthetic_non_sensitive",
        calls_enabled=True,
        bailian_model="qwen3.8-flash",
        bailian_api_key=SecretStr("synthetic-primary"),
        ark_api_key=SecretStr("synthetic-backup"),
        bailian_price_version=NEW_PRICE,
        ark_price_version="ark-cn-lite-standard-reference-20261012-v1",
    )
    inventory = ModelTargetInventory(settings, uuid4())
    assert inventory.target_keys == (NEW_KEY, "ark.cn.lite.260915")
    assert inventory.descriptor_data(NEW_KEY)["model"] == "qwen3.8-flash"
    assert (
        inventory.resolve_credential(inventory.tenant_id, NEW_KEY, inventory.binding_id)
        is settings.bailian_api_key
    )
    with pytest.raises(ValueError, match="approved primary"):
        inventory.descriptor_data("bailian.cn.flash.20260715")


def test_new_reference_preserves_old_prices_and_binds_exact_new_model() -> None:
    catalog, now = FrozenPublicModelPrices(), datetime.now(UTC)
    for primary, expected_sha, input_rate, output_rate in (
        ("qwen3.7-flash-2026-07-15", REFERENCE_PRICE_SNAPSHOT, "0.20", "0.80"),
        ("qwen3.8-flash", QWEN38_REFERENCE_PRICE_SNAPSHOT, "0.80", "2.70"),
    ):
        p = plan(primary=primary)
        doc = catalog.quote(p.tasks[0].target, "a" * 64, now, now + timedelta(minutes=1))
        assert (doc.snapshot_checksum, doc.input_cny_per_million, doc.output_cny_per_million) == (
            expected_sha,
            Decimal(input_rate),
            Decimal(output_rate),
        )
        assert not doc.account_price_verified and not doc.account_billing_verified
        verify_calibration_reference(reference_selection(p.tasks[0].target.target_key)[0], p)
    new = plan(primary="qwen3.8-flash")
    with pytest.raises(ValueError, match="Exact target"):
        catalog.quote(
            new.tasks[0].target.model_copy(
                update={"price_version": "bailian-cn-flash-reference-20261012-v1"}
            ),
            "a" * 64,
            now,
            now + timedelta(minutes=1),
        )


@pytest.mark.parametrize(
    "changes",
    [
        {"primary_price_version": "bailian-cn-flash-reference-20261012-v1"},
        {"primary_target": "bailian.cn.flash.20260715"},
        {"input_verification": None},
        {"primary_target": "unapproved-model"},
    ],
)
def test_new_policy_cannot_mix_old_prices_or_unapproved_verification(
    changes: dict[str, Any],
) -> None:
    value = {
        "name": "Synthetic switch",
        "primary_target": NEW_KEY,
        "primary_price_version": NEW_PRICE,
        "input_verification": "observed_usage_reference_v2",
    }
    with pytest.raises(ValueError):
        ModelPolicyDefinition.model_validate({**value, **changes})
    policy = ModelPolicyDefinition.model_validate(value)
    assert policy.budgets.task == 1_000_000 and policy.budgets.total == 500_000_000
    assert ModelPolicyDefinition(name="Legacy").primary_target == "bailian.cn.flash.20260715"


def test_new_primary_uses_bailian_json_non_thinking_wire_in_both_gateways() -> None:
    p = plan(primary="qwen3.8-flash")
    diagnostic = json.loads(encode_calibration_payload(p, probe(p)))
    prepared, _ = prepared_exchange()
    ordinary = json.loads(
        _encode_text_chat_payload(
            prepared.request, p.tasks[0].target, prepared.messages_json, regular_service_tier=True
        )
    )
    for body in (diagnostic, ordinary):
        assert body["model"] == "qwen3.8-flash"
        assert body["enable_thinking"] is False and "thinking" not in body
        assert body["response_format"] == {"type": "json_object"}
        assert body["stream"] is False and "service_tier" not in body
    assert diagnostic["max_completion_tokens"] == 54
    assert ordinary["max_completion_tokens"] == prepared.request.max_output_tokens - 10


def test_new_probe_cannot_use_old_reference_or_both_primaries() -> None:
    p = plan(primary="qwen3.8-flash")
    with pytest.raises(ValueError, match="fixed_model_reference"):
        CalibrationPlan.model_validate(
            {**p.model_dump(), "reference_price_checksum": REFERENCE_PRICE_SNAPSHOT}
        )
    old = plan().tasks[0]
    old = old.model_copy(update={"task_id": calibration_identity(p.run_id, old.target.target_key)})
    with pytest.raises(ValueError, match="fixed_model_reference"):
        CalibrationPlan.model_validate({**p.model_dump(), "tasks": (p.tasks[0], old)})
    with pytest.raises(ValueError, match="frozen_reference_original"):
        verify_calibration_reference(reference_selection("bailian.cn.flash.20260715")[0], p)


def test_reference_document_cannot_relabel_new_quote_as_old_snapshot() -> None:
    p, now = plan(primary="qwen3.8-flash"), datetime.now(UTC)
    doc = FrozenPublicModelPrices().quote(
        p.tasks[0].target, "a" * 64, now, now + timedelta(minutes=1)
    )
    with pytest.raises(ValueError, match="snapshot differs"):
        ModelReferencePriceDocument.model_validate(
            {**doc.model_dump(), "snapshot_checksum": REFERENCE_PRICE_SNAPSHOT}
        )


def test_new_snapshot_is_packaged_and_original_snapshot_unchanged() -> None:
    import hashlib

    source = Path("packages/py/model_gateway/src/gridcrew_model_gateway/data")
    assert (
        hashlib.sha256((source / "m3_model_price_reference.json").read_bytes()).hexdigest()
        == REFERENCE_PRICE_SNAPSHOT
    )
    assert (
        hashlib.sha256((source / "m3_model_price_reference_20261025.json").read_bytes()).hexdigest()
        == QWEN38_REFERENCE_PRICE_SNAPSHOT
    )
