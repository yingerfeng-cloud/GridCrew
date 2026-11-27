"""Offline references for the proposed M3 runtime; never read provider credentials."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from uuid import UUID, uuid4

from gridcrew_config import Settings
from gridcrew_config.worker_collectors import WorkerCollectorManifest, load_worker_collectors
from gridcrew_config.worker_runtime import load_reference_worker_runtime
from gridcrew_observability.privacy_otlp import MAX_ATTEMPTS
from gridcrew_tool_gateway.connector_target_configuration import (
    TargetManifest,
    load_connector_targets,
)

from scripts.m3_application_support import canonical, checksum, private_json
from scripts.m3_calibration_package import CalibrationPackage, CalibrationPackageStopped
from scripts.m3_calibration_package import load as load_calibration
from scripts.m3_database_support import ROOT, read_private, source_fingerprint, write_private
from scripts.m3_funding_continuity import private_directory

Role = Literal["agent", "tool", "artifact", "api"]
ROLES: tuple[Role, ...] = ("agent", "tool", "artifact", "api")


def role_documents(base: CalibrationPackage) -> dict[str, dict[str, Any]]:
    tenant = base.plan["tenant_id"]
    return {
        role: {
            "schema_version": 2,
            "input_verification": "observed_usage_reference_v2",
            "tenant_id": tenant,
            "role": role,
            **(
                {"model_env_file": base.plan["model_environment_reference"]}
                if role == "agent"
                else {}
            ),
        }
        for role in ROLES
        if role != "api"
    }


def metadata(
    directory: Path,
    calibration_path: Path,
    targets_path: Path,
    request: UUID,
    health_base_port: int,
) -> tuple[dict[str, Any], CalibrationPackage]:
    if request.version != 4 or not all(
        p.is_absolute() for p in (directory, calibration_path, targets_path)
    ):
        raise CalibrationPackageStopped("explicit_runtime_request_and_absolute_references_required")
    base = load_calibration(calibration_path)
    # Only the old package's original infrastructure, identity and funding preflight
    # is reused. Its two-target materializer and driver are never called here.
    targets = TargetManifest.model_validate(private_json(targets_path))
    load_connector_targets(targets_path)
    if (
        len({t.target_key for t in targets.targets}) != len(targets.targets)
        or {t.protocol_profile for t in targets.targets}
        != {
            "gridcrew.synthetic.documents.http.v1",
            "gridcrew.synthetic.document-publication.http.v1",
        }
        or any(
            (str(t.scope.tenant_id), str(t.scope.organization_id))
            != (base.plan["tenant_id"], base.plan["organization_id"])
            for t in targets.targets
        )
    ):
        raise CalibrationPackageStopped("original_scoped_read_and_publication_targets_required")
    refs = base.funding.intent.references
    collectors = WorkerCollectorManifest.model_validate({"collectors": refs["collectors"]})
    for purpose in ("model", "capability", "delivery"):
        collectors.require(UUID(base.plan["tenant_id"]), purpose)
    if type(health_base_port) is not int or not 1024 <= health_base_port <= 65533:
        raise CalibrationPackageStopped("three_explicit_loopback_worker_ports_required")
    ports = {role: health_base_port + index for index, role in enumerate(ROLES[:3])}
    if set(ports.values()).intersection(
        base.funding.intent.application.infrastructure.plan["ports"].values()
    ):
        raise CalibrationPackageStopped("worker_ports_overlap_original_infrastructure")
    return {
        "schema_version": 1,
        "kind": "m3_prepared_reference_runtime_package",
        "directory": str(directory),
        "root": str(ROOT),
        "source_sha256": source_fingerprint(),
        "run_request_id": str(request),
        "calibration_preflight_package": str(calibration_path),
        "calibration_preflight_sha256": checksum(calibration_path),
        "connector_targets": str(targets_path),
        "connector_targets_sha256": checksum(targets_path),
        "tenant_id": base.plan["tenant_id"],
        "organization_id": base.plan["organization_id"],
        "workspace_id": base.plan["workspace_id"],
        "project": base.funding.intent.application.plan["project"],
        "role_documents": role_documents(base),
        "collectors": collectors.model_dump(mode="json"),
        "worker_health_ports": ports,
        "telemetry": {
            "transport": "owned_loopback_otlp_grpc_v1",
            "receiver": "scripts.m3_local_otlp",
            "max_batch_bytes": 4194304,
            "max_capture_bytes": 536870912,
            "max_batches": MAX_ATTEMPTS,
            "sampling": "always_on_before_runtime_configuration",
            "prometheus_query_source": None,
        },
        "bootstrap": {
            "only_in_agent_mode": "calibration",
            "tasks": 2,
            "requests": 2,
            "hold_cny": "2",
            "per_task_cny": "1",
            "input": "fixed_calibration_probe_1",
            "automatic_retry": False,
        },
        "budget_limits_cny": {"total": "500", "daily": "100", "round": "30", "task": "1"},
        "default_mode": "offline_review",
        "explicit_roles": list(ROLES),
        "models_enabled": False,
        "workers_started": False,
        "frontend_started": False,
        "provider_credentials_read": False,
        "runtime_readiness_claimed": False,
        "funding_enrollment_or_reset_supported": False,
        "migration_or_infrastructure_mutation_supported": False,
        "default_agent_mode": "business",
        "calibration_restart": "read_original_only_no_credential_reload_or_resend",
    }, base


@dataclass(frozen=True, repr=False)
class ReferenceRuntimePackage:
    directory: Path
    plan: dict[str, Any]
    checksum: str
    calibration: CalibrationPackage = field(repr=False)


def prepare(
    calibration: Path, targets: Path, output: Path, *, health_base_port: int = 39101
) -> dict[str, Any]:
    if (
        output.exists()
        or output.is_symlink()
        or not output.parent.is_dir()
        or any(p.is_symlink() for p in output.parents)
    ):
        raise CalibrationPackageStopped("new_private_reference_runtime_output_required")
    output = output.absolute()
    plan, _ = metadata(
        output, calibration.absolute(), targets.absolute(), uuid4(), health_base_port
    )
    output.mkdir(mode=0o700)
    for role, document in plan["role_documents"].items():
        write_private(output / f"{role}-runtime.json", json.dumps(document, indent=2) + "\n")
    write_private(output / "collectors.json", json.dumps(plan["collectors"], indent=2) + "\n")
    write_private(output / "plan.json", json.dumps(plan, indent=2) + "\n")
    return plan


def load(path: Path) -> ReferenceRuntimePackage:
    directory = path.absolute().parent
    private_directory(directory)
    plan = private_json(path)
    expected, base = metadata(
        directory,
        Path(plan["calibration_preflight_package"]),
        Path(plan["connector_targets"]),
        UUID(plan["run_request_id"]),
        plan["worker_health_ports"]["agent"],
    )
    if canonical(plan) != canonical(expected):
        raise CalibrationPackageStopped("runtime_source_original_scope_or_limits_changed")
    for role, document in plan["role_documents"].items():
        selected = directory / f"{role}-runtime.json"
        if canonical(private_json(selected)) != canonical(document):
            raise CalibrationPackageStopped("original_role_references_changed")
        load_reference_worker_runtime(selected, role, enabled=True)
    if canonical(private_json(directory / "collectors.json")) != canonical(plan["collectors"]):
        raise CalibrationPackageStopped("original_collector_references_changed")
    load_worker_collectors(directory / "collectors.json")
    return ReferenceRuntimePackage(directory, plan, checksum(path), base)


def service_settings(pack: ReferenceRuntimePackage, role: Role) -> Settings:
    if role not in ROLES:
        raise CalibrationPackageStopped("one_explicit_runtime_role_required")
    values = {
        name: info.get_default(call_default_factory=True)
        for name, info in Settings.model_fields.items()
    }
    host = pack.calibration.funding.intent.application.infrastructure.host
    for name in values:
        key = "GRIDCREW_" + name.upper()
        if key in host:
            values[name] = host[key]
    values.update(
        runtime_profile="m3",
        service_name="gridcrew-api" if role == "api" else f"gridcrew-worker-{role}",
        worker_runtime_path=pack.directory / f"{role}-runtime.json" if role != "api" else None,
        worker_collectors_path=pack.directory / "collectors.json",
        connector_target_manifest_path=Path(pack.plan["connector_targets"]),
        worker_health_port=pack.plan["worker_health_ports"].get(role, 9101),
        # This original seven-service environment has no enrolled Prometheus
        # endpoint. Received OTLP metrics stay available as private originals.
        otel_prometheus_metrics_url=None,
    )
    # All fields are explicit; unrelated ambient service credentials cannot replace them.
    approval = pack.directory / "first-business-approval.json"
    values["m3_first_business_approval"] = (
        read_private(approval) if role == "api" and approval.exists() else None
    )
    formal = pack.directory / "formal-first-business-approval.json"
    values["m3_formal_first_business_approval"] = (
        read_private(formal) if role in {"agent", "api"} and formal.exists() else None
    )
    return Settings(**values)
