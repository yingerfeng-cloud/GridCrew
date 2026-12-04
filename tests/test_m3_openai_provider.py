"""Synthetic bytes and in-process HTTP only; no live model, credential file, service or database."""

import hashlib
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from gridcrew_config.model_gateway import (
    OPENAI_PRICE_VERSION,
    OPENAI_TARGET_KEY,
    ModelGatewaySettings,
    load_model_gateway_settings,
)
from gridcrew_config.model_targets import ModelTargetInventory
from gridcrew_contracts.model_calibration import CalibrationPlan
from gridcrew_contracts.model_input_estimates import (
    EstimatedModelInputBinding,
    PreparedEstimatedModelExchange,
)
from gridcrew_contracts.model_observations import ModelSendSnapshot
from gridcrew_contracts.model_reference_prices import ModelReferencePriceDocument
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from gridcrew_contracts.runtime_policies import ModelPolicyDefinition
from gridcrew_domain.model_prices import estimate_observed_usage, quote_reservation
from gridcrew_model_gateway.chat_reply import decode_chat_reply
from gridcrew_model_gateway.http_transport import HttpModelTransport, ModelTransportInputError
from gridcrew_model_gateway.input_estimates import estimate_chat_input
from gridcrew_model_gateway.reference_prices import FrozenPublicModelPrices
from gridcrew_model_gateway.transport_receipt import normalize_transport_receipt
from gridcrew_persistence.evaluation_start_admission import _target_configuration
from pydantic import SecretStr, ValidationError

from tests.fixtures.m3_model_sending import prepared_exchange


def inventory(*, enabled: bool = False) -> ModelTargetInventory:
    return ModelTargetInventory(
        ModelGatewaySettings(
            primary_provider="openai",
            paid_calls_authorized=True,
            egress_mode="synthetic_non_sensitive",
            calls_enabled=enabled,
            openai_api_key=SecretStr("software-openai-credential"),
            openai_price_version=OPENAI_PRICE_VERSION,
            ark_api_key=SecretStr("software-ark-credential"),
            ark_price_version="ark-cn-lite-standard-reference-20261012-v1",
        ),
        uuid4(),
    )


def target() -> ModelTargetDescriptor:
    return ModelTargetDescriptor.model_validate(inventory().descriptor_data(OPENAI_TARGET_KEY))


class SyntheticStream(httpx.AsyncByteStream):
    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield json.dumps(reply()).encode()


def reply() -> dict[str, Any]:
    return {
        "id": "software-openai-completion",
        "model": "gpt-6.1-terra",
        "object": "chat.completion",
        "service_tier": "default",
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {
                    "role": "assistant",
                    "content": '{"ok":true}',
                    "refusal": None,
                },
            }
        ],
        "usage": {
            "prompt_tokens": 100,
            "completion_tokens": 200,
            "total_tokens": 300,
            "prompt_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0},
            "completion_tokens_details": {"reasoning_tokens": 180},
        },
    }


def exchange() -> tuple[PreparedEstimatedModelExchange, ModelSendSnapshot]:
    base, send = prepared_exchange()
    request = base.request.model_copy(update={"max_input_tokens": 8000, "max_output_tokens": 2000})
    selected = target()
    estimate = estimate_chat_input(request, selected, base.messages_json)
    binding = EstimatedModelInputBinding(
        tenant_id=send.tenant_id,
        call_id=send.call_id,
        attempt=send.attempt,
        fence=send.fence,
        request_hash=request.request_hash,
        evidence_id=uuid4(),
        evidence_checksum="a" * 64,
        messages_checksum=estimate.messages_checksum,
        payload_checksum=estimate.payload_checksum,
        input_estimate_checksum=hashlib.sha256(estimate.model_dump_json().encode()).hexdigest(),
    )
    return PreparedEstimatedModelExchange(
        request,
        selected,
        base.messages_json,
        estimate,
        SecretStr("software-openai-credential"),
        binding,
    ), send.model_copy(update={"target": selected})


def test_explicit_selection_keeps_default_pair_and_snapshot_secret_fences() -> None:
    configured = inventory(enabled=True)
    assert configured.target_keys == (OPENAI_TARGET_KEY, "ark.cn.lite.260915")
    assert configured.authorized_configuration
    value = configured.resolve_credential(
        configured.tenant_id, OPENAI_TARGET_KEY, configured.binding_id
    )
    assert value.get_secret_value() == "software-openai-credential"
    assert "software-openai-credential" not in repr(configured)
    for tenant, binding in ((uuid4(), configured.binding_id), (configured.tenant_id, uuid4())):
        with pytest.raises(ValueError):
            configured.resolve_credential(tenant, OPENAI_TARGET_KEY, binding)
    closed = inventory()
    with pytest.raises(ValueError):
        closed.resolve_credential(closed.tenant_id, OPENAI_TARGET_KEY, closed.binding_id)
    # Default and all old descriptors keep Beijing/disabled and the original credential refs.
    assert ModelGatewaySettings().primary_provider == "bailian"


def test_openai_key_is_process_only_and_never_copied_from_explicit_model_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "model.env"
    path.write_text("OPENAI_API_KEY=ignored-file-value\nGRIDCREW_M3_OPENAI_API_KEY=ignored-alias\n")
    path.chmod(0o600)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("GRIDCREW_M3_OPENAI_API_KEY", "ignored-process-alias")
    assert load_model_gateway_settings(path).openai_api_key is None
    monkeypatch.setenv("OPENAI_API_KEY", "software-process-credential")
    settings = load_model_gateway_settings(path)
    assert settings.openai_api_key is not None
    assert settings.openai_api_key.get_secret_value() == "software-process-credential"
    assert "software-process-credential" not in repr(settings.safe_status())
    assert "openai_api_key" not in settings.model_dump()


@pytest.mark.parametrize(
    "values",
    [
        {"openai_base_url": "https://api.openai.com.evil.invalid/v1"},
        {"openai_base_url": "https://api.openai.com/v1/"},
        {"openai_model": "arbitrary-model"},
    ],
)
def test_config_rejects_unapproved_endpoint_and_model(values: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        ModelGatewaySettings(**values)


async def test_estimated_openai_exchange_uses_one_fixed_request_and_preserves_usage() -> None:
    prepared, send = exchange()
    seen = []

    async def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200, stream=SyntheticStream(), headers={"x-request-id": "software-request-id"}
        )

    captured = await HttpModelTransport(
        transport=httpx.MockTransport(handle),
        estimated_inputs_enabled=True,
    ).exchange(prepared, send)
    assert len(seen) == 1
    assert str(seen[0].url) == "https://api.openai.com/v1/chat/completions"
    body = json.loads(seen[0].content)
    assert body["max_completion_tokens"] == 2000  # Visible plus reasoning, not two allowances.
    assert body["reasoning_effort"] == "low" and body["store"] is False
    assert body["service_tier"] == "default" and body["response_format"] == {"type": "json_object"}
    assert body["prompt_cache_options"] == {"mode": "explicit", "ttl": "30m"}
    assert not {"tools", "tool_choice", "enable_thinking", "thinking", "temperature"} & body.keys()
    assert all(set(message) == {"role", "content"} for message in body["messages"])
    receipt = normalize_transport_receipt(captured.context, captured.body)
    assert receipt.error is not None
    assert receipt.error.reason_code == "model.semantic_validation_required"
    assert receipt.usage.output_tokens == 200 and receipt.usage.reasoning_output_tokens == 180
    # Protocol response is never a bill or accepted decision.
    assert receipt.cost.status == "unknown"


@pytest.mark.parametrize(
    "field,value",
    [
        ("base_url", "https://other.invalid/v1"),
        ("region", "cn-beijing"),
        ("thinking", "disabled"),
        ("model", "gpt-6.1-sol"),
        ("credential_ref", "env:GRIDCREW_M3_ARK_API_KEY"),
    ],
)
def test_historical_or_forged_openai_identity_cannot_encode(field: str, value: str) -> None:
    prepared, _ = exchange()
    with pytest.raises(ModelTransportInputError):
        estimate_chat_input(
            prepared.request,
            prepared.target.model_copy(update={field: value}),
            prepared.messages_json,
        )


@pytest.mark.parametrize(
    "mode",
    [
        "writes",
        "bad_writes",
        "fast",
        "reasoning_text",
        "native_tool",
        "refusal",
        "truncated",
        "missing_usage",
    ],
)
def test_openai_unaccepted_results_preserve_unknown_or_blocked_facts(mode: str) -> None:
    value = reply()
    if mode == "writes":
        value["usage"]["prompt_tokens_details"]["cache_write_tokens"] = 1
    elif mode == "bad_writes":
        value["usage"]["prompt_tokens_details"]["cache_write_tokens"] = True
    elif mode == "fast":
        value["service_tier"] = "fast"
    elif mode == "reasoning_text":
        value["choices"][0]["message"]["reasoning_content"] = "untrusted"
    elif mode == "native_tool":
        value["choices"][0]["message"]["tool_calls"] = [{"id": "software"}]
    elif mode == "refusal":
        value["choices"][0]["message"]["refusal"] = "blocked"
    elif mode == "truncated":
        value["choices"][0]["finish_reason"] = "length"
    else:
        value.pop("usage")
    observed = decode_chat_reply("openai_global_chat_v1", 200, json.dumps(value).encode())
    if mode == "missing_usage":
        assert observed.usage_status == "missing" and observed.usage.input_tokens is None
    else:
        assert observed.disposition in {"blocked", "incomplete"} and observed.content is None
    if mode in {"writes", "bad_writes", "fast"}:
        assert observed.usage_status == "invalid" and observed.usage.input_tokens is None
    assert observed.cost.status == "unknown"


def test_usd_budget_assumption_fits_three_calls_without_becoming_a_bill() -> None:
    now = datetime.now(UTC)
    quote = FrozenPublicModelPrices().quote(target(), "a" * 64, now, now + timedelta(minutes=5))
    assert quote.budget_conversion is not None
    assert quote.budget_conversion.source_currency == "USD"
    assert quote.budget_conversion.budget_cny_per_usd == "8.00"
    assert quote.input_cny_per_million == 8 and quote.output_cny_per_million == 40
    assert not quote.account_price_verified and not quote.account_billing_verified
    assert quote_reservation(
        input_tokens=8000,
        output_tokens=2000,
        attempts=3,
        input_rate=quote.input_cny_per_million,
        output_rate=quote.output_cny_per_million,
    ) == Decimal("0.43200000")
    assert estimate_observed_usage(
        input_tokens=100,
        output_tokens=200,
        input_rate=quote.input_cny_per_million,
        output_rate=quote.output_cny_per_million,
    ) == Decimal("0.00880000")
    with pytest.raises(ValidationError):
        ModelReferencePriceDocument.model_validate(
            {**quote.model_dump(), "budget_conversion": None}
        )
    with pytest.raises(ValidationError):
        ModelReferencePriceDocument.model_validate(
            {**quote.model_dump(), "input_cny_per_million": "7"}
        )


def test_policy_preparation_and_evaluation_resolve_the_same_provider_metadata() -> None:
    policy = ModelPolicyDefinition(
        name="OpenAI software candidate",
        input_verification="observed_usage_reference_v2",
        primary_target=OPENAI_TARGET_KEY,
        primary_price_version=OPENAI_PRICE_VERSION,
        max_model_calls=3,
    )
    assert policy.max_model_calls == 3 and policy.budgets.task == 1000000
    assert Decimal("0.432") * 60 == Decimal("25.92")
    assert Decimal("0.432") * 180 == Decimal("77.76")
    with pytest.raises(ValidationError):
        ModelPolicyDefinition.model_validate({**policy.model_dump(), "max_model_calls": 6})
    metadata = _target_configuration(policy.primary_target)
    selected = target()
    assert all(getattr(selected, k) == v for k, v in metadata.items())
    with pytest.raises(ValidationError):
        ModelPolicyDefinition.model_validate({**policy.model_dump(), "input_verification": None})


def test_migration_extends_previous_graph_and_keeps_destructive_downgrade_closed() -> None:
    from importlib import import_module

    migration = import_module("migrations.versions.0086_m3_openai_provider")
    previous = migration.original_body()
    updated = migration.updated_body()
    assert updated != previous and previous.count(migration.OLD_CHECK) == 1
    assert migration.OPENAI_SHA in updated and "env:OPENAI_API_KEY" in updated
    assert "openai.global.terra61.v1" in migration.DOWNGRADE_GUARD
    assert migration.PREVIOUS.NEW_SHA in updated and migration.PREVIOUS.OLD_SHA in updated


def openai_calibration_plan() -> CalibrationPlan:
    from gridcrew_contracts.model_calibration import calibration_identity
    from gridcrew_contracts.model_reference_prices import OPENAI_REFERENCE_PRICE_SNAPSHOT

    from tests.fixtures.m3_calibration import plan

    original = plan()
    selected = target().model_copy(
        update={
            "credential_binding_id": original.tasks[0].target.credential_binding_id,
        }
    )
    first = original.tasks[0].model_copy(
        update={
            "task_id": calibration_identity(original.run_id, selected.target_key),
            "target": selected,
        }
    )
    return CalibrationPlan.model_validate(
        {
            **original.model_dump(),
            "tasks": (first, original.tasks[1]),
            "reference_price_checksum": OPENAI_REFERENCE_PRICE_SNAPSHOT,
        }
    )


def test_openai_calibration_reference_and_encoder_reach_the_existing_worker_gate() -> None:
    from gridcrew_contracts.model_calibration import CalibrationWire
    from gridcrew_model_gateway.calibration import encode_calibration_payload, observe_calibration
    from gridcrew_worker_agent.model_calibration import verify_calibration_reference

    from scripts.m3_calibration_package import reference_selection
    from tests.fixtures.m3_calibration import probe, send

    plan = openai_calibration_plan()
    reference, checksum = reference_selection(OPENAI_TARGET_KEY)
    assert checksum == plan.reference_price_checksum
    verify_calibration_reference(reference, plan)
    body = json.loads(encode_calibration_payload(plan, probe(plan)))
    assert body["max_completion_tokens"] == 64 and body["reasoning_effort"] == "low"
    assert body["store"] is False and body["prompt_cache_options"]["mode"] == "explicit"
    assert "thinking" not in body and "enable_thinking" not in body
    # The 64-token diagnostic budget remains absolute, including reasoning.
    observed = observe_calibration(
        plan,
        send(plan),
        CalibrationWire(
            datetime.now(UTC),
            json.dumps(reply()).encode(),
            200,
            "software-request-id",
        ),
        str(uuid4()),
    )
    assert observed.stop_reason == "token_limit"
    assert observed.usage.output_tokens == 200 and observed.usage.reasoning_output_tokens == 180


async def test_openai_inventory_builds_existing_reference_factory_without_send(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dataclasses import replace
    from typing import Any, cast
    from unittest.mock import AsyncMock

    from gridcrew_worker_agent.reference_cognition import (
        ReferenceCognitiveBindings,
        prepared_reference_cognitive_activities,
    )
    from sqlalchemy.ext.asyncio import AsyncEngine
    from temporalio.client import Client

    from scripts.generate_openapi import generated_settings
    from tests.fixtures.m3_cognitive_composition import closed_bindings
    from tests.fixtures.m3_cognitive_invocation import CognitiveInvocationFixture

    fixture = CognitiveInvocationFixture(monkeypatch)
    try:
        original = closed_bindings(fixture)
        selected = replace(inventory(), tenant_id=original.inventory.tenant_id)
        forbidden = AsyncMock(side_effect=AssertionError("factory must not send"))
        monkeypatch.setattr(HttpModelTransport, "exchange", forbidden)
        graph = prepared_reference_cognitive_activities(
            generated_settings(),
            cast(AsyncEngine, None),
            cast(Client, None),
            ReferenceCognitiveBindings(original.collector, selected, original.connector_targets),
            enabled=True,
        )
        gateway = cast(Any, graph._runtime._models)
        assert gateway._store._authority._targets._inventory is selected
        assert gateway._sender._transport._estimated_inputs_enabled
        forbidden.assert_not_awaited()
        assert fixture.posts == 0 and not fixture.evidence
    finally:
        await fixture.http.aclose()


def test_three_call_upper_bound_covers_both_targets_and_all_original_limits() -> None:
    now = datetime.now(UTC)
    configured = inventory()
    values = []
    for key in configured.target_keys:
        selected = ModelTargetDescriptor.model_validate(configured.descriptor_data(key))
        quote = FrozenPublicModelPrices().quote(selected, "a" * 64, now, now + timedelta(minutes=5))
        values.append(
            quote_reservation(
                input_tokens=8000,
                output_tokens=2000,
                attempts=3,
                input_rate=quote.input_cny_per_million,
                output_rate=quote.output_cny_per_million,
            )
        )
    maximum = max(values)
    assert maximum == Decimal("0.43200000")
    assert maximum <= 1 and maximum * 60 <= 30 and maximum * 180 <= 100
    # The complete 720 case-run coverage stays within total 500, but multiple runs
    # on one day still need the original shared daily balance check.
    assert maximum * 720 == Decimal("311.04000000") <= 500
    assert maximum * 360 > 100


@pytest.mark.parametrize("primary", [True, False])
def test_legacy_provider_serialization_does_not_acquire_openai_fields(primary: bool) -> None:
    original, _ = prepared_exchange(primary=primary)
    # The new optional pricing provenance must remain absent from old serialized Evidence.
    now = datetime.now(UTC)
    quote = FrozenPublicModelPrices().quote(
        original.target, "a" * 64, now, now + timedelta(minutes=5)
    )
    serialized = quote.model_dump(mode="json")
    assert "budget_conversion" not in serialized
    assert quote.model_dump_json().find('"budget_conversion"') == -1
    assert serialized["snapshot_checked_on"] == "2026-10-12"
    assert serialized["target"]["region"] == "cn-beijing"
    assert serialized["target"]["thinking"] == "disabled"
    legacy = ModelPolicyDefinition(name="Legacy serialized policy")
    assert legacy.max_model_calls == 6
    assert legacy.model_dump(mode="json")["primary_target"] == "bailian.cn.flash.20260715"
