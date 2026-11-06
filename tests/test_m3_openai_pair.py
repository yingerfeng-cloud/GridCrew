"""All-OpenAI routing and real encoders over explicit in-process test transports."""

import hashlib
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, Final, cast
from uuid import uuid4

import httpx
import pytest
from gridcrew_config.model_gateway import ModelGatewaySettings
from gridcrew_config.model_targets import ModelTargetInventory
from gridcrew_contracts.model_calibration import CalibrationPlan, calibration_identity
from gridcrew_contracts.model_preparation import (
    EstimatedModelPreparationDocument,
    ModelTargetQuotePin,
    read_model_preparation,
)
from gridcrew_contracts.model_reference_prices import OPENAI_PAIR_REFERENCE_PRICE_SNAPSHOT
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from gridcrew_contracts.runtime_policies import ModelPolicyDefinition
from gridcrew_domain.model_prices import quote_reservation
from gridcrew_model_gateway.calibration import encode_calibration_payload
from gridcrew_model_gateway.http_transport import HttpModelTransport, ModelTransportInputError
from gridcrew_model_gateway.input_estimates import estimate_chat_input
from gridcrew_model_gateway.reference_prices import FrozenPublicModelPrices
from gridcrew_model_gateway.transport_receipt import normalize_transport_receipt
from gridcrew_persistence.evaluation_start_admission import _target_configuration
from gridcrew_worker_agent.model_calibration import verify_calibration_reference
from pydantic import SecretStr, ValidationError

from scripts.m3_calibration_package import reference_selection
from tests.fixtures.m3_calibration import plan as original_plan
from tests.fixtures.m3_calibration import probe
from tests.test_m3_openai_provider import exchange, reply

LUNA: Final = "openai.global.luna6.v1"
SOL: Final = "openai.global.sol61.v1"
LUNA_PRICE: Final = "openai-luna6-usd-budget-20261106-v1"
SOL_PRICE: Final = "openai-sol61-usd-budget-20261106-v1"
TERRA: Final = "openai.global.terra61.v1"
TERRA_PRICE: Final = "openai-terra61-usd-budget-20261029-v1"


def settings(**overrides: Any) -> ModelGatewaySettings:
    values: dict[str, Any] = dict(
        primary_provider="openai",
        fallback_provider="openai",
        openai_model="gpt-6-luna",
        openai_fallback_model="gpt-6.1-sol",
        openai_price_version=LUNA_PRICE,
        openai_fallback_price_version=SOL_PRICE,
        openai_api_key=SecretStr("software-pair-key"),
        calls_enabled=True,
        paid_calls_authorized=True,
        egress_mode="synthetic_non_sensitive",
    )
    return ModelGatewaySettings(**(values | overrides))


def inventory(**overrides: Any) -> ModelTargetInventory:
    return ModelTargetInventory(settings(**overrides), uuid4())


def target(key: str) -> ModelTargetDescriptor:
    return ModelTargetDescriptor.model_validate(inventory().descriptor_data(key))


def test_only_the_selected_pair_can_resolve_the_existing_process_credential() -> None:
    inv = inventory()
    assert inv.target_keys == (LUNA, SOL) and inv.authorized_configuration
    for key in inv.target_keys:
        assert (
            inv.resolve_credential(inv.tenant_id, key, inv.binding_id).get_secret_value()
            == "software-pair-key"
        )
        for tenant, binding in ((uuid4(), inv.binding_id), (inv.tenant_id, uuid4())):
            with pytest.raises(ValueError):
                inv.resolve_credential(tenant, key, binding)
    for key in ("ark.cn.lite.260915", "bailian.cn.flash.20260715", "openai.global.terra61.v1"):
        with pytest.raises(ValueError):
            inv.descriptor_data(key)
    status = settings().safe_status()
    assert status["fallback"]["model"] == "gpt-6.1-sol"  # type: ignore[index]
    assert "software-pair-key" not in repr(status) and "software-pair-key" not in repr(inv)


@pytest.mark.parametrize(
    "values",
    [
        {"openai_fallback_model": "gpt-6-luna"},
        {"openai_model": "gpt-6.1-terra"},
        {"openai_price_version": SOL_PRICE},
        {"openai_fallback_price_version": LUNA_PRICE},
        {"openai_api_key": None},
        {"openai_fallback_price_version": None},
    ],
)
def test_incomplete_or_mismatched_pair_cannot_enable_calls(values: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        settings(**values)


@pytest.mark.parametrize(
    "key,model,effort", [(LUNA, "gpt-6-luna", "none"), (SOL, "gpt-6.1-sol", "low")]
)
async def test_each_model_uses_the_existing_gateway_with_one_exact_request(
    key: str, model: str, effort: str
) -> None:
    old, send = exchange()
    selected = target(key)
    estimate = estimate_chat_input(old.request, selected, old.messages_json)
    assert old.input_binding is not None
    binding = old.input_binding.model_copy(
        update={
            "payload_checksum": estimate.payload_checksum,
            "input_estimate_checksum": hashlib.sha256(
                estimate.model_dump_json().encode()
            ).hexdigest(),
        }
    )
    prepared = old.__class__(
        old.request, selected, old.messages_json, estimate, SecretStr("software-pair-key"), binding
    )
    seen = []

    class ReplyStream(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            body = reply()
            body["model"] = model
            body["usage"]["completion_tokens_details"]["reasoning_tokens"] = (
                0 if effort == "none" else 180
            )
            yield json.dumps(body).encode()

    async def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200, stream=ReplyStream(), headers={"x-request-id": "software-pair-receipt"}
        )

    result = await HttpModelTransport(
        transport=httpx.MockTransport(handle), estimated_inputs_enabled=True
    ).exchange(prepared, send.model_copy(update={"target": selected}))
    assert len(seen) == 1 and str(seen[0].url) == "https://api.openai.com/v1/chat/completions"
    body = json.loads(seen[0].content)
    assert (body["model"], body["reasoning_effort"], body["store"]) == (model, effort, False)
    assert "thinking" not in body and "enable_thinking" not in body
    normalized = normalize_transport_receipt(result.context, result.body)
    assert normalized.actual_model == model and normalized.error is not None
    assert normalized.error.reason_code == "model.semantic_validation_required"
    assert all(getattr(selected, k) == v for k, v in _target_configuration(key).items())


@pytest.mark.parametrize("key,input_rate,output_rate", [(LUNA, "0.8", "4"), (SOL, "16", "80")])
def test_each_model_has_its_own_fixed_reference_and_original_caps(
    key: str, input_rate: str, output_rate: str
) -> None:
    selected = target(key)
    now = datetime.now(UTC)
    quote = FrozenPublicModelPrices().quote(selected, "a" * 64, now, now + timedelta(hours=1))
    assert quote.snapshot_checksum == OPENAI_PAIR_REFERENCE_PRICE_SNAPSHOT
    assert quote.input_cny_per_million == Decimal(input_rate)
    assert quote.output_cny_per_million == Decimal(output_rate)
    assert not quote.account_billing_verified and quote.budget_conversion is not None
    with pytest.raises(ValueError):
        FrozenPublicModelPrices().quote(
            selected.model_copy(update={"price_version": "forged-price"}),
            "a" * 64,
            now,
            now + timedelta(hours=1),
        )


def test_policy_keeps_two_calls_and_cannot_fall_back_to_ark() -> None:
    policy = ModelPolicyDefinition(
        name="All OpenAI test",
        input_verification="observed_usage_reference_v2",
        primary_target=LUNA,
        fallback_target=SOL,
        primary_price_version=LUNA_PRICE,
        fallback_price_version=SOL_PRICE,
        max_output_tokens=4096,
        max_model_calls=2,
    )
    assert policy.budgets.task == 1000000 and policy.budgets.round == 30000000
    for update in (
        {"max_model_calls": 3},
        {"fallback_target": "ark.cn.lite.260915"},
        {"primary_price_version": SOL_PRICE},
    ):
        with pytest.raises(ValidationError):
            ModelPolicyDefinition.model_validate(policy.model_dump() | update)


def calibration_plan(fallback: str = SOL) -> CalibrationPlan:
    base = original_plan()
    inv = (
        inventory(openai_fallback_model="gpt-6.1-terra", openai_fallback_price_version=TERRA_PRICE)
        if fallback == TERRA
        else inventory()
    )
    tasks = tuple(
        base.tasks[i].model_copy(
            update={
                "task_id": calibration_identity(base.run_id, key),
                "target": ModelTargetDescriptor.model_validate(inv.descriptor_data(key)),
            }
        )
        for i, key in enumerate((LUNA, fallback))
    )
    return CalibrationPlan.model_validate(
        base.model_dump()
        | {"tasks": tasks, "reference_price_checksum": OPENAI_PAIR_REFERENCE_PRICE_SNAPSHOT}
    )


@pytest.mark.parametrize("fallback", [SOL, TERRA])
def test_calibration_and_readiness_accept_the_same_two_openai_models(fallback: str) -> None:
    plan = calibration_plan(fallback)
    reference, checksum = reference_selection(LUNA)
    assert checksum == plan.reference_price_checksum
    verify_calibration_reference(reference, plan)
    for index, expected in enumerate(("none", "low")):
        request = probe(plan).model_copy(
            update={
                "task_id": plan.tasks[index].task_id,
                "target_key": plan.tasks[index].target.target_key,
            }
        )
        body = json.loads(encode_calibration_payload(plan, request))
        assert body["reasoning_effort"] == expected and body["max_completion_tokens"] == 64
    with pytest.raises(ModelTransportInputError):
        estimate_chat_input(
            exchange()[0].request,
            target(LUNA).model_copy(update={"thinking": "low"}),
            exchange()[0].messages_json,
        )


def test_pair_migration_is_reversible_without_rewriting_existing_bindings() -> None:
    from importlib import import_module

    migration = import_module("migrations.versions.0098_m3_openai_pair")
    original = migration.original_body()
    updated = migration.updated_body()
    assert updated != original and migration.PAIR_SHA == OPENAI_PAIR_REFERENCE_PRICE_SNAPSHOT
    assert (
        updated.replace(migration.NEW_CHECK, migration.OLD_CHECK, 1).replace(
            migration.NEW_BINDING + migration.pair_binding(), migration.OLD_BINDING, 1
        )
        == original
    )
    for added in (LUNA, SOL, "env:OPENAI_API_KEY", "https://api.openai.com/v1"):
        assert added in updated


def test_live_luna_terra_pair_fits_existing_limits_and_excludes_ark() -> None:
    inv = inventory(
        openai_fallback_model="gpt-6.1-terra", openai_fallback_price_version=TERRA_PRICE
    )
    assert inv.target_keys == (LUNA, TERRA) and inv.authorized_configuration
    policy = ModelPolicyDefinition(
        name="OpenAI live acceptance",
        input_verification="observed_usage_reference_v2",
        primary_target=LUNA,
        fallback_target=TERRA,
        primary_price_version=LUNA_PRICE,
        fallback_price_version=TERRA_PRICE,
        max_output_tokens=4096,
        max_model_calls=2,
    )
    now = datetime.now(UTC)
    reservations = []
    for key in inv.target_keys:
        selected = ModelTargetDescriptor.model_validate(inv.descriptor_data(key))
        quote = FrozenPublicModelPrices().quote(selected, "a" * 64, now, now + timedelta(hours=1))
        reservations.append(
            quote_reservation(
                input_tokens=policy.max_input_tokens,
                output_tokens=policy.max_output_tokens,
                attempts=policy.max_model_calls,
                input_rate=quote.input_cny_per_million,
                output_rate=quote.output_cny_per_million,
            )
        )
    assert max(reservations) == Decimal("0.45568000")
    assert max(reservations) < 1 and max(reservations) * 60 < 30
    with pytest.raises(ValueError):
        inv.descriptor_data("ark.cn.lite.260915")


@pytest.mark.parametrize("primary,fallback", [(LUNA, SOL), (LUNA, TERRA), (TERRA, LUNA)])
def test_original_runtime_splits_pair_into_exact_single_model_bootstrap_references(
    primary: str,
    fallback: str,
) -> None:
    from scripts.run_m3_reference_runtime import bootstrap_plans, bootstrap_reference

    base = original_plan()
    if primary == TERRA:
        inv = inventory(
            openai_model="gpt-6.1-terra",
            openai_price_version=TERRA_PRICE,
            openai_fallback_model="gpt-6-luna",
            openai_fallback_price_version=LUNA_PRICE,
        )
    elif fallback == TERRA:
        inv = inventory(
            openai_fallback_model="gpt-6.1-terra", openai_fallback_price_version=TERRA_PRICE
        )
    else:
        inv = inventory()
    references = {
        "requester_principal_id": str(base.requester_principal_id),
        "collector_principal_id": str(base.collector_principal_id),
        "associated_release": {"id": str(base.tasks[0].employee_release_id)},
    }
    pack = cast(
        Any,
        SimpleNamespace(
            plan={"run_request_id": str(base.run_id)},
            calibration=SimpleNamespace(
                plan={
                    "tenant_id": str(inv.tenant_id),
                    "organization_id": str(base.organization_id),
                    "workspace_id": str(base.workspace_id),
                    "target_keys": list(inv.target_keys),
                    "reference_price_sha256": reference_selection(primary, fallback)[1],
                },
                funding=SimpleNamespace(intent=SimpleNamespace(references=references)),
            ),
        ),
    )
    configured = cast(
        Any,
        SimpleNamespace(
            cognition=SimpleNamespace(
                inventory=inv, collector=SimpleNamespace(principal_id=base.collector_principal_id)
            )
        ),
    )
    plans = bootstrap_plans(pack, configured, base.executor_principal_id)
    assert len(plans) == 2 and sum(p.hold_cny for p in plans) == 2
    for key, plan in zip(inv.target_keys, plans, strict=True):
        assert len(plan.tasks) == 1 and plan.tasks[0].target.target_key == key
        assert plan.tasks[0].target.credential_binding_id == inv.binding_id
        path, checksum = bootstrap_reference(pack, key)
        assert (path, checksum) == reference_selection(key)
        assert plan.reference_price_checksum == checksum
        verify_calibration_reference(path, plan)


@pytest.mark.parametrize("fallback", [SOL, TERRA])
def test_funded_preparation_accepts_the_selected_pair_and_rejects_duplicate_targets(
    fallback: str,
) -> None:
    inv = (
        inventory(openai_fallback_model="gpt-6.1-terra", openai_fallback_price_version=TERRA_PRICE)
        if fallback == TERRA
        else inventory()
    )
    pins = tuple(
        ModelTargetQuotePin(
            target=ModelTargetDescriptor.model_validate(inv.descriptor_data(key)),
            access_evidence_id=uuid4(),
            access_evidence_checksum="a" * 64,
            price_evidence_id=uuid4(),
            price_evidence_checksum="b" * 64,
        )
        for key in inv.target_keys
    )
    document = EstimatedModelPreparationDocument(
        tenant_id=inv.tenant_id,
        task_id=uuid4(),
        operation_id=uuid4(),
        request_hash="c" * 64,
        reservation_id=uuid4(),
        amount_cny=Decimal("0.45568"),
        quote_pins=pins,
        messages_checksum="d" * 64,
        estimate_profiles=("gridcrew.model.visible-utf8-estimate.v1",) * 2,
        estimate_checksums=("e" * 64, "f" * 64),
    )
    assert read_model_preparation(document.model_dump(), estimated_inputs_enabled=True) == document
    with pytest.raises(ValueError, match="disabled"):
        read_model_preparation(document.model_dump())
    with pytest.raises(ValueError, match="both exact targets"):
        EstimatedModelPreparationDocument.model_validate(
            document.model_dump() | {"quote_pins": (pins[0], pins[0])}
        )


def test_terra_primary_luna_fallback_preserves_reference_and_policy_limits() -> None:
    inv = inventory(
        openai_model="gpt-6.1-terra",
        openai_price_version=TERRA_PRICE,
        openai_fallback_model="gpt-6-luna",
        openai_fallback_price_version=LUNA_PRICE,
    )
    assert inv.target_keys == (TERRA, LUNA) and inv.authorized_configuration
    policy = ModelPolicyDefinition(
        name="OpenAI Terra primary",
        input_verification="observed_usage_reference_v2",
        primary_target=TERRA,
        fallback_target=LUNA,
        primary_price_version=TERRA_PRICE,
        fallback_price_version=LUNA_PRICE,
        max_output_tokens=4096,
        max_model_calls=2,
    )
    assert policy.budgets.task == 1000000 and policy.budgets.round == 30000000
    assert reference_selection(TERRA, LUNA) == reference_selection(LUNA)
    assert reference_selection(TERRA)[1] != reference_selection(LUNA)[1]
    combined = calibration_plan(TERRA)
    reversed_plan = CalibrationPlan.model_validate(
        combined.model_dump() | {"tasks": tuple(reversed(combined.tasks))}
    )
    assert [t.target.target_key for t in reversed_plan.tasks] == [TERRA, LUNA]
    assert reversed_plan.reference_price_checksum == reference_selection(TERRA, LUNA)[1]
    for key, effort in ((TERRA, "low"), (LUNA, "none")):
        assert inv.descriptor_data(key)["thinking"] == effort
