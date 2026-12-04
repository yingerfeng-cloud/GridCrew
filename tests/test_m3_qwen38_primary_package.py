"""Synthetic offline package continuation; no account, service or model acceptance."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from gridcrew_config.model_targets import ModelTargetInventory
from gridcrew_contracts.model_reference_prices import (
    QWEN38_REFERENCE_PRICE_SNAPSHOT,
    REFERENCE_PRICE_SNAPSHOT,
)

from scripts import m3_calibration_package as calibration
from scripts import m3_reference_runtime_package as runtime
from scripts import run_m3_reference_runtime as runner
from tests.test_m3_calibration_package import actual_fixture, settings_fixture
from tests.test_m3_calibration_package import executor as executor
from tests.test_m3_calibration_package import funding_pack as funding_pack
from tests.test_m3_calibration_package import pack as pack
from tests.test_m3_calibration_package import prepared as prepared
from tests.test_m3_reference_runtime_package import loaded
from tests.test_m3_reference_runtime_package import runtime_pack as runtime_pack

NEW_TARGET = "bailian.cn.qwen38flash.v1"
OLD_TARGET = "bailian.cn.flash.20260715"
BACKUP = "ark.cn.lite.260915"
NEW_PRICE = "bailian-cn-qwen38flash-reference-20261025-v1"


@pytest.fixture
def selected_pack(
    pack: calibration.CalibrationPackage, tmp_path: Path
) -> calibration.CalibrationPackage:
    output = tmp_path / "qwen38-calibration"
    calibration.prepare(
        Path(pack.plan["funding_plan"]),
        Path(pack.plan["historical_executor_plan"]),
        tmp_path / "explicit-qwen38.env",
        output,
        primary_target=NEW_TARGET,
    )
    return calibration.load(output / "plan.json")


@pytest.fixture
def selected_runtime(
    selected_pack: calibration.CalibrationPackage,
    runtime_pack: runtime.ReferenceRuntimePackage,
    tmp_path: Path,
) -> runtime.ReferenceRuntimePackage:
    output = tmp_path / "qwen38-runtime"
    runtime.prepare(
        selected_pack.directory / "plan.json",
        Path(runtime_pack.plan["connector_targets"]),
        output,
        health_base_port=runtime_pack.plan["worker_health_ports"]["agent"],
    )
    return runtime.load(output / "plan.json")


def test_prepare_load_selects_new_reference_without_rewriting_legacy_or_enabling_calls(
    selected_pack: calibration.CalibrationPackage, pack: calibration.CalibrationPackage
) -> None:
    assert selected_pack.plan["target_keys"] == [NEW_TARGET, BACKUP]
    assert selected_pack.plan["reference_price_sha256"] == QWEN38_REFERENCE_PRICE_SNAPSHOT
    old = calibration.load(pack.directory / "plan.json")
    assert old.plan["target_keys"] == [OLD_TARGET, BACKUP]
    assert old.plan["reference_price_sha256"] == REFERENCE_PRICE_SNAPSHOT
    assert selected_pack.plan["run_request_id"] != old.plan["run_request_id"]
    assert selected_pack.plan["funding_plan_sha256"] == old.plan["funding_plan_sha256"]
    assert selected_pack.plan["task_hold_cny"] == old.plan["task_hold_cny"] == "1.00000000"
    assert selected_pack.plan["run_hold_limit_cny"] == "2.00000000"
    assert selected_pack.plan["registered_task_ids"] == []
    for name in ("models_enabled", "workers_started", "provider_credentials_read"):
        assert selected_pack.plan[name] is False
    assert not Path(selected_pack.plan["model_environment_reference"]).exists()


def test_explicit_file_materializes_new_model_and_backup_with_one_bound_inventory(
    selected_pack: calibration.CalibrationPackage,
) -> None:
    reference = actual_fixture(selected_pack)
    old_settings = settings_fixture(selected_pack)
    path = Path(selected_pack.plan["model_environment_reference"])
    # Synthetic keys from the reused fixture stay in the private test file only.
    with path.open("a") as stream:
        stream.write("GRIDCREW_M3_BAILIAN_MODEL=qwen3.8-flash\n")
    content = path.read_text().replace("bailian-cn-flash-reference-20261012-v1", NEW_PRICE)
    path.write_text(content)
    settings = calibration.model_settings(path)
    materialized = calibration.materialize(selected_pack, reference, settings)
    assert settings.bailian_model == "qwen3.8-flash" and settings.calls_enabled is False
    assert old_settings.bailian_model == "qwen3.7-flash-2026-07-15"
    assert [task.target.target_key for task in materialized.plan.tasks] == [NEW_TARGET, BACKUP]
    assert materialized.plan.tasks[0].target.model == "qwen3.8-flash"
    assert materialized.plan.tasks[0].target.price_version == NEW_PRICE
    assert materialized.plan.reference_price_checksum == QWEN38_REFERENCE_PRICE_SNAPSHOT
    assert materialized.plan.hold_cny == 2
    assert materialized.inventory.calls_enabled is False
    assert all(
        task.target.credential_binding_id == materialized.inventory.binding_id
        for task in materialized.plan.tasks
    )
    raw = materialized.plan.model_dump_json()
    assert settings.bailian_api_key is not None and settings.ark_api_key is not None
    assert settings.bailian_api_key.get_secret_value() not in raw
    assert settings.ark_api_key.get_secret_value() not in raw
    assert not (selected_pack.directory / "run-plan.json").exists()


@pytest.mark.parametrize("prepared_primary", [OLD_TARGET, NEW_TARGET])
def test_materialize_rejects_configuration_switch_after_package_was_frozen(
    prepared_primary: str,
    pack: calibration.CalibrationPackage,
    selected_pack: calibration.CalibrationPackage,
) -> None:
    prepared_pack = pack if prepared_primary == OLD_TARGET else selected_pack
    reference = actual_fixture(prepared_pack)
    settings = settings_fixture(prepared_pack)
    if prepared_primary == OLD_TARGET:
        settings = settings.model_copy(
            update={"bailian_model": "qwen3.8-flash", "bailian_price_version": NEW_PRICE}
        )
    with pytest.raises(calibration.CalibrationPackageStopped, match="configured_targets_differ"):
        calibration.materialize(prepared_pack, reference, settings)


@pytest.mark.parametrize("field", ["reference_price_sha256", "target_keys"])
def test_load_rejects_partial_relabeling_of_new_plan_as_old_history(
    selected_pack: calibration.CalibrationPackage, field: str
) -> None:
    path = selected_pack.directory / "plan.json"
    value = json.loads(path.read_text())
    value[field] = (
        REFERENCE_PRICE_SNAPSHOT if field == "reference_price_sha256" else [OLD_TARGET, BACKUP]
    )
    path.write_text(json.dumps(value))
    with pytest.raises(calibration.CalibrationPackageStopped, match="source_scope_or_original"):
        calibration.load(path)


def test_runtime_bootstrap_continues_new_pair_with_original_budget_and_shared_inventory(
    selected_runtime: runtime.ReferenceRuntimePackage,
) -> None:
    configured = loaded(selected_runtime)
    legacy_inventory = configured.cognition.inventory
    selected_settings = legacy_inventory._settings.model_copy(
        update={"bailian_model": "qwen3.8-flash", "bailian_price_version": NEW_PRICE}
    )
    inventory = ModelTargetInventory(selected_settings, legacy_inventory.tenant_id)
    configured = replace(configured, cognition=replace(configured.cognition, inventory=inventory))
    before = {path.name for path in selected_runtime.directory.iterdir()}
    plans = runner.bootstrap_plans(selected_runtime, configured, uuid4())
    assert len(plans) == 2 and all(len(plan.tasks) == 1 for plan in plans)
    assert [plan.tasks[0].target.target_key for plan in plans] == [NEW_TARGET, BACKUP]
    assert plans[0].tasks[0].target.model == "qwen3.8-flash"
    assert all(plan.reference_price_checksum == QWEN38_REFERENCE_PRICE_SNAPSHOT for plan in plans)
    assert sum(plan.hold_cny for plan in plans) == 2
    assert len({plan.run_id for plan in plans}) == 2
    assert all(plan.tasks[0].target.credential_binding_id == inventory.binding_id for plan in plans)
    assert all(plan.tenant_id == UUID(selected_runtime.plan["tenant_id"]) for plan in plans)
    assert all(str(plan.workspace_id) == selected_runtime.plan["workspace_id"] for plan in plans)
    assert selected_runtime.plan["budget_limits_cny"] == {
        "total": "500",
        "daily": "100",
        "round": "30",
        "task": "1",
    }
    assert selected_runtime.plan["models_enabled"] is False
    assert {path.name for path in selected_runtime.directory.iterdir()} == before


def test_runtime_bootstrap_rejects_old_inventory_before_producing_new_target_plans(
    selected_runtime: runtime.ReferenceRuntimePackage,
) -> None:
    with pytest.raises(calibration.CalibrationPackageStopped, match="configured_targets_differ"):
        runner.bootstrap_plans(selected_runtime, loaded(selected_runtime), uuid4())
