"""Offline bounded-run intent and explicit in-memory materialization; no runtime enablement."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from io import StringIO
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from dotenv import dotenv_values
from gridcrew_config import Settings
from gridcrew_config.model_gateway import ModelGatewaySettings, deployment_model_settings
from gridcrew_config.model_targets import ModelTargetInventory
from gridcrew_contracts.model_calibration import (
    CALIBRATION_REFERENCE_PRICE_SHA256,
    CATALOG_CHECKSUM,
    CalibrationPlan,
    CalibrationTask,
    calibration_identity,
)
from gridcrew_contracts.model_reference_prices import (
    OPENAI_PAIR_REFERENCE_PRICE_SNAPSHOT,
    OPENAI_REFERENCE_PRICE_SNAPSHOT,
    OPENAI_TERRA_NONE_REFERENCE_PRICE_SNAPSHOT,
    QWEN38_REFERENCE_PRICE_SNAPSHOT,
)
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from pydantic import SecretStr

from scripts.m3_application_support import canonical, checksum, private_json
from scripts.m3_database_support import ROOT, read_private, source_fingerprint, write_private
from scripts.m3_executor_preparation import CLIENT_ID, EXECUTOR_ACTIONS, executor_client_spec
from scripts.m3_funding_continuity import FundingPack, private_directory
from scripts.m3_funding_continuity import load as load_funding

TARGETS = ("bailian.cn.flash.20260715", "ark.cn.lite.260915")
REFERENCE = ROOT / "docs/architecture/M3_MODEL_PRICE_REFERENCE.json"


def reference_selection(
    primary_target: str, fallback_target: str | None = None
) -> tuple[Path, str]:
    if "openai.global.terra61.none.v1" in (primary_target, fallback_target):
        if primary_target not in {
            "openai.global.terra61.none.v1",
            "openai.global.luna6.v1",
        } or fallback_target not in {
            None,
            "openai.global.terra61.none.v1",
            "openai.global.luna6.v1",
        }:
            raise CalibrationPackageStopped("approved_primary_target_required")
        return (
            ROOT
            / "packages/py/model_gateway/src/gridcrew_model_gateway/data"
            / "m3_model_price_reference_20261110.json",
            OPENAI_TERRA_NONE_REFERENCE_PRICE_SNAPSHOT,
        )
    if primary_target == "openai.global.terra61.v1" and fallback_target in {
        "openai.global.luna6.v1",
        "openai.global.sol61.v1",
    }:
        return reference_selection(fallback_target)
    if primary_target in {"openai.global.luna6.v1", "openai.global.sol61.v1"}:
        return (
            ROOT
            / "packages/py/model_gateway/src/gridcrew_model_gateway/data"
            / "m3_model_price_reference_20261106.json",
            OPENAI_PAIR_REFERENCE_PRICE_SNAPSHOT,
        )
    if primary_target == "openai.global.terra61.v1":
        return (
            ROOT
            / "packages/py/model_gateway/src/gridcrew_model_gateway/data"
            / "m3_model_price_reference_20261029.json",
            OPENAI_REFERENCE_PRICE_SNAPSHOT,
        )
    if primary_target == "bailian.cn.flash.20260715":
        return REFERENCE, CALIBRATION_REFERENCE_PRICE_SHA256
    if primary_target == "bailian.cn.qwen38flash.v1":
        return (
            ROOT
            / "packages/py/model_gateway/src/gridcrew_model_gateway/data"
            / "m3_model_price_reference_20261025.json",
            QWEN38_REFERENCE_PRICE_SNAPSHOT,
        )
    raise CalibrationPackageStopped("approved_primary_target_required")


class CalibrationPackageStopped(ValueError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def actual_uuid(value: Any) -> str:
    if not isinstance(value, str) or str(UUID(value)) != value or UUID(value).int == 0:
        raise CalibrationPackageStopped("canonical_actual_identity_required")
    return value


def historical_executor(path: Path, funding: FundingPack) -> dict[str, Any]:
    private_directory(path.parent)
    value = private_json(path)
    refs = funding.intent.references
    expected = {
        "schema_version": 1,
        "kind": "m3_independent_executor_provisioning",
        "tenant_id": refs["tenant_id"],
        "organization_id": refs["organization_id"],
        "requester_principal_id": refs["requester_principal_id"],
        "collector_principal_id": refs["collector_principal_id"],
        "planned_persistent_objects": 5,
        "verification_scope": {
            "organization_ids": [refs["organization_id"]],
            "workspace_ids": [refs["workspace_id"]],
        },
        "funding_method": "GET",
        "funding_enrollment_enabled": False,
        "models_enabled": False,
        "calibration_enabled": False,
        "workers_started": False,
        "frontend_started": False,
        "provider_credentials_read": False,
    }
    if any(canonical(value.get(k)) != canonical(v) for k, v in expected.items()):
        raise CalibrationPackageStopped("original_executor_provisioning_scope_changed")
    profile = value["executor_profile"]
    if (
        canonical(profile["client"]) != canonical(executor_client_spec())
        or profile["business_key"] != "m3-calibration-executor-v1"
        or profile["policy_actions"] != list(EXECUTOR_ACTIONS)
        or canonical(profile["policy_conditions"])
        != canonical({"tenant": "actor", "actor_type": ["service"]})
        or profile["assignment_scope_type"] != "organization"
        or profile["organization_id"] != refs["organization_id"]
        or any(
            profile[k] is not None
            for k in ("service_identity_id", "principal_id", "external_subject")
        )
        or value["directory"] != str(path.parent)
        or value["credential_file"] != str(path.parent / "executor-client.json")
        or value["credential_reference"]
        != (path.parent / "executor-client.json").as_uri() + "#/client_secret"
    ):
        raise CalibrationPackageStopped("original_executor_profile_changed")
    return value


def metadata(
    directory: Path,
    funding_path: Path,
    executor_path: Path,
    model_env: Path,
    request_id: UUID,
    *,
    primary_target: str = TARGETS[0],
    fallback_target: str | None = None,
) -> dict[str, Any]:
    if request_id.version != 4 or not all(
        p.is_absolute() for p in (directory, funding_path, executor_path, model_env)
    ):
        raise CalibrationPackageStopped("explicit_run_request_and_absolute_references_required")
    funding = load_funding(funding_path)
    original = historical_executor(executor_path, funding)
    reference_path, reference_sha = reference_selection(primary_target, fallback_target)
    if (
        reference_path.is_symlink()
        or hashlib.sha256(reference_path.read_bytes()).hexdigest() != reference_sha
    ):
        raise CalibrationPackageStopped("frozen_calibration_reference_changed")
    return {
        "schema_version": 1,
        "kind": "m3_bounded_calibration_runtime_preparation",
        "directory": str(directory),
        "root": str(ROOT),
        "source_sha256": source_fingerprint(),
        "run_request_id": str(request_id),
        "tenant_id": funding.intent.references["tenant_id"],
        "organization_id": funding.intent.references["organization_id"],
        "workspace_id": funding.intent.references["workspace_id"],
        "funding_plan": str(funding_path),
        "funding_plan_sha256": checksum(funding_path),
        "historical_executor_plan": str(executor_path),
        "historical_executor_plan_sha256": checksum(executor_path),
        "historical_executor_source_sha256": original["source_sha256"],
        "executor_reference": str(executor_path.parent / "executor-reference.json"),
        "model_environment_reference": str(model_env),
        "provider_credential_values_in_plan": False,
        "reference_price_sha256": reference_sha,
        "catalog_sha256": CATALOG_CHECKSUM,
        "target_keys": [
            primary_target,
            fallback_target
            or (
                "openai.global.luna6.v1"
                if primary_target == "openai.global.terra61.none.v1"
                else "openai.global.terra61.v1"
                if primary_target == "openai.global.luna6.v1"
                else "openai.global.luna6.v1"
                if primary_target == "openai.global.sol61.v1"
                else TARGETS[1]
            ),
        ],
        "task_limit": 2,
        "request_limit": 8,
        "task_request_limit": 4,
        "run_hold_limit_cny": "2.00000000",
        "task_hold_cny": "1.00000000",
        "messages_bytes_limit": 512,
        "output_tokens_limit": 64,
        "run_window_seconds": 900,
        "default_mode": "offline_review",
        "actual_calibration_plan_prepared": False,
        "registered_task_ids": [],
        "actual_runtime_binding_id": None,
        "models_enabled": False,
        "calibration_enabled": False,
        "workers_started": False,
        "frontend_started": False,
        "funding_enrollment_enabled": False,
        "provider_credentials_read": False,
        "runtime_readiness_claimed": False,
        "run_requires_explicit_mode": True,
        "restart_mode": "read_original_only_no_resend",
    }


@dataclass(frozen=True, repr=False)
class CalibrationPackage:
    directory: Path
    plan: dict[str, Any]
    checksum: str
    funding: FundingPack = field(repr=False)
    executor_plan: dict[str, Any] = field(repr=False)


def load(path: Path) -> CalibrationPackage:
    directory = path.absolute().parent
    private_directory(directory)
    plan = private_json(path)
    expected = metadata(
        directory,
        Path(plan["funding_plan"]),
        Path(plan["historical_executor_plan"]),
        Path(plan["model_environment_reference"]),
        UUID(plan["run_request_id"]),
        primary_target=plan["target_keys"][0],
        fallback_target=plan["target_keys"][1],
    )
    if canonical(plan) != canonical(expected):
        raise CalibrationPackageStopped("calibration_package_source_scope_or_original_changed")
    funding = load_funding(Path(plan["funding_plan"]))
    return CalibrationPackage(
        directory,
        plan,
        checksum(path),
        funding,
        historical_executor(Path(plan["historical_executor_plan"]), funding),
    )


def prepare(
    funding: Path,
    executor: Path,
    model_env: Path,
    output: Path,
    *,
    primary_target: str = TARGETS[0],
    fallback_target: str | None = None,
) -> dict[str, Any]:
    if (
        output.exists()
        or output.is_symlink()
        or not output.parent.is_dir()
        or any(p.is_symlink() for p in output.parents)
    ):
        raise CalibrationPackageStopped("new_private_calibration_output_required")
    value = metadata(
        output.absolute(),
        funding.absolute(),
        executor.absolute(),
        model_env.absolute(),
        uuid4(),
        primary_target=primary_target,
        fallback_target=fallback_target,
    )
    output.mkdir(mode=0o700)
    write_private(output / "plan.json", json.dumps(value, ensure_ascii=False, indent=2) + "\n")
    return value


def executor_reference(pack: CalibrationPackage) -> dict[str, Any]:
    value = private_json(Path(pack.plan["executor_reference"]))
    expected_fields = {
        "kind",
        "plan_checksum",
        "tenant_id",
        "organization_id",
        "service_identity_id",
        "service_identity_version",
        "principal_id",
        "external_subject",
        "client_id",
        "client_uuid",
        "credential_reference",
        "policy_id",
        "policy_version",
        "role_id",
        "role_version",
        "role_assignment_id",
        "role_assignment_version",
        "funding_enrolled",
        "model_run_ready",
    }
    if (
        set(value) != expected_fields
        or value["kind"] != "m3_actual_calibration_executor_reference"
        or value["plan_checksum"] != pack.plan["historical_executor_plan_sha256"]
    ):
        raise CalibrationPackageStopped("actual_original_executor_reference_required")
    refs = pack.funding.intent.references
    for name in (
        "tenant_id",
        "organization_id",
        "service_identity_id",
        "principal_id",
        "external_subject",
        "client_uuid",
        "policy_id",
        "role_id",
        "role_assignment_id",
    ):
        actual_uuid(value[name])
    if (
        value["tenant_id"] != refs["tenant_id"]
        or value["organization_id"] != refs["organization_id"]
        or value["client_id"] != CLIENT_ID
        or value["credential_reference"] != pack.executor_plan["credential_reference"]
        or value["principal_id"] in {refs["requester_principal_id"], refs["collector_principal_id"]}
        or any(
            type(value[k]) is not int or value[k] != 1
            for k in (
                "service_identity_version",
                "policy_version",
                "role_version",
                "role_assignment_version",
            )
        )
        or value["funding_enrolled"] is not False
        or value["model_run_ready"] is not False
    ):
        raise CalibrationPackageStopped("actual_executor_identity_scope_or_version_changed")
    return value


def executor_credential(pack: CalibrationPackage, reference: dict[str, Any]) -> SecretStr:
    value = private_json(Path(pack.executor_plan["credential_file"]))
    expected = {
        "schema_version": 1,
        "kind": "m3_local_executor_client_credential",
        "client_id": CLIENT_ID,
        "client_uuid": reference["client_uuid"],
        "issuer": pack.funding.intent.plan["oidc_issuer"],
        "external_subject": reference["external_subject"],
    }
    if (
        set(value) != {*expected, "client_secret"}
        or any(canonical(value[k]) != canonical(v) for k, v in expected.items())
        or not isinstance(value["client_secret"], str)
        or not 16 <= len(value["client_secret"]) <= 4096
    ):
        raise CalibrationPackageStopped("original_executor_credential_unavailable")
    return SecretStr(value["client_secret"])


def model_settings(path: Path) -> ModelGatewaySettings:
    # Fill every field explicitly: ambient provider keys/flags never replace this file.
    raw = read_private(path)
    if len(raw.encode()) > 32768:
        raise CalibrationPackageStopped("bounded_explicit_model_configuration_required")
    configured: dict[str, Any] = {
        name: info.get_default(call_default_factory=True)
        for name, info in ModelGatewaySettings.model_fields.items()
    }
    values = dotenv_values(stream=StringIO(raw), interpolate=False)
    for name in configured:
        key = "GRIDCREW_M3_" + name.upper()
        if key in values:
            configured[name] = values[key]
    settings = deployment_model_settings(configured, values)
    if (
        settings.calls_enabled
        or settings.configuration_gaps
        or (
            settings.total_budget,
            settings.daily_budget,
            settings.round_budget,
            settings.task_budget,
        )
        != (Decimal("500"), Decimal("100"), Decimal("30"), Decimal("1"))
    ):
        raise CalibrationPackageStopped("closed_approved_model_configuration_required")
    return settings


def service_settings(pack: CalibrationPackage) -> Settings:
    host = pack.funding.intent.application.infrastructure.host
    values: dict[str, Any] = {
        name: info.get_default(call_default_factory=True)
        for name, info in Settings.model_fields.items()
    }
    values.update(
        env="development",
        service_name="gridcrew-m3-calibration",
        runtime_profile="core",
        database_url=SecretStr(host["GRIDCREW_DATABASE_URL"]),
        s3_endpoint=host["GRIDCREW_S3_ENDPOINT"],
        s3_access_key=SecretStr(host["GRIDCREW_S3_ACCESS_KEY"]),
        s3_secret_key=SecretStr(host["GRIDCREW_S3_SECRET_KEY"]),
        s3_bucket=host["GRIDCREW_S3_BUCKET"],
        temporal_address=host["GRIDCREW_TEMPORAL_ADDRESS"],
        temporal_namespace=host["GRIDCREW_TEMPORAL_NAMESPACE"],
    )
    return Settings(**values)


@dataclass(frozen=True, repr=False)
class MaterializedCalibration:
    plan: CalibrationPlan
    inventory: ModelTargetInventory = field(repr=False)


def materialize(
    pack: CalibrationPackage,
    reference: dict[str, Any],
    settings: ModelGatewaySettings,
    *,
    now: datetime | None = None,
) -> MaterializedCalibration:
    if settings.calls_enabled or settings.configuration_gaps:
        raise CalibrationPackageStopped("closed_approved_model_configuration_required")
    refs = pack.funding.intent.references
    inventory = ModelTargetInventory(settings, UUID(refs["tenant_id"]))
    if list(inventory.target_keys) != pack.plan["target_keys"]:
        raise CalibrationPackageStopped("configured_targets_differ_from_prepared_plan")
    run_id = UUID(pack.plan["run_request_id"])
    created = now or datetime.now(UTC)
    plan = CalibrationPlan(
        run_id=run_id,
        tenant_id=UUID(refs["tenant_id"]),
        organization_id=UUID(refs["organization_id"]),
        workspace_id=UUID(refs["workspace_id"]),
        requester_principal_id=UUID(refs["requester_principal_id"]),
        executor_principal_id=UUID(reference["principal_id"]),
        collector_principal_id=UUID(refs["collector_principal_id"]),
        tasks=tuple(
            CalibrationTask(
                task_id=calibration_identity(run_id, key),
                employee_release_id=UUID(refs["associated_release"]["id"]),
                target=ModelTargetDescriptor.model_validate(inventory.descriptor_data(key)),
            )
            for key in inventory.target_keys
        ),
        created_at=created,
        expires_at=created + timedelta(seconds=pack.plan["run_window_seconds"]),
        reference_price_checksum=pack.plan["reference_price_sha256"],
    )
    # The production encoder validates every exact target before a Worker or hold exists.
    from gridcrew_contracts.model_calibration import CalibrationProbe
    from gridcrew_model_gateway.calibration import encode_calibration_payload

    for task in plan.tasks:
        encode_calibration_payload(
            plan,
            CalibrationProbe(
                plan_checksum=plan.checksum,
                run_id=run_id,
                tenant_id=plan.tenant_id,
                task_id=task.task_id,
                target_key=task.target.target_key,
                number=1,
                deadline=plan.expires_at,
            ),
        )
    return MaterializedCalibration(plan, inventory)
