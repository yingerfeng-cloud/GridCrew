"""Explicit software transports and immutable target bindings; no real model requests."""

import hashlib
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from importlib import import_module
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import httpx
import pytest
from gridcrew_config.model_gateway import ModelGatewaySettings
from gridcrew_config.model_targets import ModelTargetInventory
from gridcrew_contracts.model_calibration import CalibrationPlan, calibration_identity
from gridcrew_contracts.model_reference_prices import OPENAI_TERRA_NONE_REFERENCE_PRICE_SNAPSHOT
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from gridcrew_contracts.runtime_policies import ModelPolicyDefinition
from gridcrew_model_gateway.calibration import encode_calibration_payload
from gridcrew_model_gateway.http_transport import HttpModelTransport, ModelTransportInputError
from gridcrew_model_gateway.input_estimates import estimate_chat_input
from gridcrew_model_gateway.reference_prices import FrozenPublicModelPrices
from gridcrew_model_gateway.transport_receipt import normalize_transport_receipt
from gridcrew_persistence.evaluation_start_admission import _target_configuration
from gridcrew_worker_agent.model_calibration import verify_calibration_reference
from pydantic import SecretStr, ValidationError

from scripts.m3_calibration_package import reference_selection
from scripts.run_m3_reference_runtime import bootstrap_plans, bootstrap_reference
from tests.fixtures.m3_calibration import plan as original_plan
from tests.fixtures.m3_calibration import probe
from tests.test_m3_openai_pair import LUNA, LUNA_PRICE, TERRA, TERRA_PRICE
from tests.test_m3_openai_provider import exchange, reply

NONE = "openai.global.terra61.none.v1"
PRICE = "openai-terra61-none-usd-budget-20261110-v1"


def settings(*, primary_none: bool = True, **updates: Any) -> ModelGatewaySettings:
    value: dict[str, Any] = dict(
        primary_provider="openai",
        fallback_provider="openai",
        openai_model="gpt-6.1-terra" if primary_none else "gpt-6-luna",
        openai_fallback_model="gpt-6-luna" if primary_none else "gpt-6.1-terra",
        openai_terra_reasoning_effort="none",
        openai_price_version=PRICE if primary_none else LUNA_PRICE,
        openai_fallback_price_version=LUNA_PRICE if primary_none else PRICE,
        openai_api_key=SecretStr("explicit-software-only-key"),
        calls_enabled=True,
        paid_calls_authorized=True,
        egress_mode="synthetic_non_sensitive",
    )
    return ModelGatewaySettings(**(value | updates))


def inventory(*, primary_none: bool = True) -> ModelTargetInventory:
    return ModelTargetInventory(settings(primary_none=primary_none), uuid4())


def calibration_plan(primary_none: bool = True) -> CalibrationPlan:
    base, inv = original_plan(), inventory(primary_none=primary_none)
    tasks = tuple(
        base.tasks[index].model_copy(
            update={
                "task_id": calibration_identity(base.run_id, key),
                "target": ModelTargetDescriptor.model_validate(inv.descriptor_data(key)),
            }
        )
        for index, key in enumerate(inv.target_keys)
    )
    return CalibrationPlan.model_validate(
        base.model_dump()
        | {"tasks": tasks, "reference_price_checksum": OPENAI_TERRA_NONE_REFERENCE_PRICE_SNAPSHOT}
    )


@pytest.mark.parametrize("primary_none", [True, False])
def test_new_mode_has_a_separate_target_and_original_credential_boundaries(
    primary_none: bool,
) -> None:
    inv = inventory(primary_none=primary_none)
    assert inv.target_keys == ((NONE, LUNA) if primary_none else (LUNA, NONE))
    target = inv.descriptor_data(NONE)
    assert (target["model"], target["thinking"], target["price_version"]) == (
        "gpt-6.1-terra",
        "none",
        PRICE,
    )
    assert target["credential_ref"] == "env:OPENAI_API_KEY"
    with pytest.raises(ValueError):
        inv.descriptor_data(TERRA)
    for tenant, binding in [(uuid4(), inv.binding_id), (inv.tenant_id, uuid4())]:
        with pytest.raises(ValueError):
            inv.resolve_credential(tenant, NONE, binding)
    assert "explicit-software-only-key" not in repr(inv)


def test_original_terra_low_identity_and_price_are_not_reinterpreted() -> None:
    legacy = settings(openai_terra_reasoning_effort="low", openai_price_version=TERRA_PRICE)
    inv = ModelTargetInventory(legacy, uuid4())
    assert inv.target_keys == (TERRA, LUNA)
    assert inv.descriptor_data(TERRA)["thinking"] == "low"
    with pytest.raises(ValueError):
        inv.descriptor_data(NONE)
    defaults = ModelGatewaySettings()
    assert defaults.openai_terra_reasoning_effort == "low" and not defaults.calls_enabled


@pytest.mark.parametrize(
    "update",
    [
        {"openai_price_version": TERRA_PRICE},
        {"openai_terra_reasoning_effort": "low"},
        {"openai_terra_reasoning_effort": "high"},
        {"primary_provider": "bailian"},
        {
            "openai_model": "gpt-6.1-sol",
            "openai_price_version": "openai-sol61-usd-budget-20261106-v1",
        },
    ],
)
def test_mode_cannot_borrow_an_old_price_or_silently_change_other_models(
    update: dict[str, Any],
) -> None:
    with pytest.raises(ValidationError):
        settings(**update)


async def test_actual_encoder_sends_none_only_for_the_new_target_through_the_gateway() -> None:
    inv = inventory()
    target = ModelTargetDescriptor.model_validate(inv.descriptor_data(NONE))
    original, send = exchange()
    estimate = estimate_chat_input(original.request, target, original.messages_json)
    assert original.input_binding is not None
    binding = original.input_binding.model_copy(
        update={
            "payload_checksum": estimate.payload_checksum,
            "input_estimate_checksum": hashlib.sha256(
                estimate.model_dump_json().encode()
            ).hexdigest(),
        }
    )
    prepared = original.__class__(
        original.request,
        target,
        original.messages_json,
        estimate,
        SecretStr("explicit-software-only-key"),
        binding,
    )
    requests = []

    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            body = reply()
            body["usage"]["completion_tokens_details"]["reasoning_tokens"] = 0
            yield json.dumps(body).encode()

    async def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, stream=Stream(), headers={"x-request-id": "software-none"})

    result = await HttpModelTransport(
        transport=httpx.MockTransport(handle), estimated_inputs_enabled=True
    ).exchange(prepared, send.model_copy(update={"target": target}))
    assert len(requests) == 1
    body = json.loads(requests[0].content)
    assert (str(requests[0].url), body["model"], body["reasoning_effort"], body["store"]) == (
        "https://api.openai.com/v1/chat/completions",
        "gpt-6.1-terra",
        "none",
        False,
    )
    normalized = normalize_transport_receipt(result.context, result.body)
    assert normalized.actual_model == "gpt-6.1-terra"
    assert normalized.usage.reasoning_output_tokens == 0
    assert all(getattr(target, key) == value for key, value in _target_configuration(NONE).items())


@pytest.mark.parametrize("legacy", [True, False])
def test_swapping_only_the_reasoning_mode_is_rejected_by_wire_and_reference(legacy: bool) -> None:
    selected = (
        ModelTargetInventory(
            settings(openai_terra_reasoning_effort="low", openai_price_version=TERRA_PRICE), uuid4()
        )
        if legacy
        else inventory()
    )
    key, wrong_mode = (TERRA, "none") if legacy else (NONE, "low")
    target = ModelTargetDescriptor.model_validate(selected.descriptor_data(key))
    altered = target.model_copy(update={"thinking": wrong_mode})
    original, _ = exchange()
    with pytest.raises(ModelTransportInputError):
        estimate_chat_input(original.request, altered, original.messages_json)
    now = datetime.now(UTC)
    with pytest.raises(ValueError, match="Exact target"):
        FrozenPublicModelPrices().quote(altered, "a" * 64, now, now + timedelta(minutes=5))


@pytest.mark.parametrize("primary_none", [True, False])
def test_policy_reference_and_bootstrap_keep_original_bounds(primary_none: bool) -> None:
    inv = inventory(primary_none=primary_none)
    primary, fallback = inv.target_keys
    policy = ModelPolicyDefinition.model_validate(
        {
            "name": "Explicit Terra none",
            "input_verification": "observed_usage_reference_v2",
            "primary_target": primary,
            "fallback_target": fallback,
            "primary_price_version": PRICE if primary_none else LUNA_PRICE,
            "fallback_price_version": LUNA_PRICE if primary_none else PRICE,
            "max_output_tokens": 4096,
            "max_model_calls": 2,
        }
    )
    assert (policy.max_input_tokens, policy.max_output_tokens, policy.max_model_calls) == (
        8000,
        4096,
        2,
    )
    assert policy.budgets.task == 1000000 and policy.budgets.round == 30000000
    with pytest.raises(ValidationError):
        ModelPolicyDefinition.model_validate(policy.model_dump() | {"max_model_calls": 3})
    plan = calibration_plan(primary_none)
    path, checksum = reference_selection(primary, fallback)
    assert checksum == plan.reference_price_checksum == OPENAI_TERRA_NONE_REFERENCE_PRICE_SNAPSHOT
    verify_calibration_reference(path, plan)
    for entry in plan.tasks:
        request = probe(plan).model_copy(
            update={"task_id": entry.task_id, "target_key": entry.target.target_key}
        )
        payload = json.loads(encode_calibration_payload(plan, request))
        assert payload["reasoning_effort"] == "none" and payload["max_completion_tokens"] == 64
    references = {
        "requester_principal_id": str(plan.requester_principal_id),
        "collector_principal_id": str(plan.collector_principal_id),
        "associated_release": {"id": str(plan.tasks[0].employee_release_id)},
    }
    pack = cast(
        Any,
        SimpleNamespace(
            plan={"run_request_id": str(plan.run_id)},
            calibration=SimpleNamespace(
                plan={
                    "tenant_id": str(inv.tenant_id),
                    "organization_id": str(plan.organization_id),
                    "workspace_id": str(plan.workspace_id),
                    "target_keys": list(inv.target_keys),
                    "reference_price_sha256": checksum,
                },
                funding=SimpleNamespace(intent=SimpleNamespace(references=references)),
            ),
        ),
    )
    configured = cast(
        Any,
        SimpleNamespace(
            cognition=SimpleNamespace(
                inventory=inv, collector=SimpleNamespace(principal_id=plan.collector_principal_id)
            )
        ),
    )
    separated = bootstrap_plans(pack, configured, plan.executor_principal_id)
    assert len(separated) == 2 and sum(p.hold_cny for p in separated) == 2
    for key, single in zip(inv.target_keys, separated, strict=True):
        assert len(single.tasks) == 1 and single.tasks[0].target.target_key == key
        selected_path, selected_sha = bootstrap_reference(pack, key)
        assert single.reference_price_checksum == selected_sha
        verify_calibration_reference(selected_path, single)


def test_migration_adds_one_mode_and_can_restore_the_exact_previous_graph() -> None:
    migration = import_module("migrations.versions.0104_m3_terra_none")
    previous = migration.original_body()
    updated = migration.updated_body()
    assert migration.NONE_SHA == OPENAI_TERRA_NONE_REFERENCE_PRICE_SNAPSHOT
    assert (
        updated.replace(migration.NEW_CHECK, migration.OLD_CHECK, 1).replace(
            migration.NEW_LUNA_BINDING + migration.none_binding(), migration.OLD_LUNA_BINDING, 1
        )
        == previous
    )
    assert "'none'" in migration.none_binding() and "'gpt-6.1-terra'" in migration.none_binding()
