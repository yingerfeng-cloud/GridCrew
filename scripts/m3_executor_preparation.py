"""Prepare independent-executor intent offline; never grant IAM or enroll funding."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID

from gridcrew_config.worker_collectors import WorkerCollectorManifest

from scripts.m3_application_support import (
    ApplicationPack,
    canonical,
    checksum,
    load_application,
    private_json,
)
from scripts.m3_database_support import ROOT, source_fingerprint, write_private

EXECUTOR_ACTIONS = (
    "employee_release:read",
    "execution:operate",
    "model_policy:read",
    "task:read",
)
CLIENT_ID = "gridcrew-m3-calibration-executor"
REFERENCE_FIELDS = frozenset(
    "schema_version kind is_executable_calibration_plan application_plan "
    "application_plan_sha256 application_source_sha256 original_infrastructure_plan "
    "original_infrastructure_plan_sha256 tenant_id organization_id workspace_id "
    "requester_principal_id collectors_manifest collectors collector_principal_id "
    "collector_organization_assignment_id collector_organization_assignment_version "
    "associated_release remaining_prerequisites models_enabled calibration_enabled "
    "application_workers_started frontend_started provider_credentials_read funding_enrolled "
    "task_or_plan_ids_fabricated".split()
)
OFF_FLAGS = (
    "is_executable_calibration_plan",
    "models_enabled",
    "calibration_enabled",
    "application_workers_started",
    "frontend_started",
    "provider_credentials_read",
    "funding_enrolled",
    "task_or_plan_ids_fabricated",
)


def observed_references(path: Path, application: ApplicationPack) -> dict[str, Any]:
    """Historical references are provenance, rechecked against the actual API at inspection."""
    refs = private_json(path)
    if (
        set(refs) != REFERENCE_FIELDS
        or type(refs["schema_version"]) is not int
        or refs["schema_version"] != 1
        or refs["kind"] != "observed_calibration_prerequisite_references"
        or any(refs[name] is not False for name in OFF_FLAGS)
        or refs["original_infrastructure_plan"]
        != str(application.infrastructure.directory / "plan.json")
        or refs["original_infrastructure_plan_sha256"] != application.infrastructure.checksum
    ):
        raise ValueError("original observed prerequisite references are required")
    historical_path = Path(refs["application_plan"])
    if (
        not historical_path.is_absolute()
        or checksum(historical_path) != refs["application_plan_sha256"]
    ):
        raise ValueError("historical API launch provenance changed")
    historical = private_json(historical_path)
    if (
        historical["application_source_sha256"] != refs["application_source_sha256"]
        or historical["infrastructure_plan_sha256"] != application.infrastructure.checksum
        or any(
            historical[key] != application.plan[key]
            for key in ("root", "api_base_url", "oidc_issuer", "object_bucket")
        )
    ):
        raise ValueError("historical API and current preparation refer to different environments")
    for name in (
        "tenant_id",
        "organization_id",
        "workspace_id",
        "requester_principal_id",
        "collector_principal_id",
        "collector_organization_assignment_id",
    ):
        value = UUID(refs[name])
        if value.int == 0 or str(value) != refs[name]:
            raise ValueError("observed identities must be explicit canonical non-nil UUIDs")
    if (
        refs["requester_principal_id"] == refs["collector_principal_id"]
        or type(refs["collector_organization_assignment_version"]) is not int
        or refs["collector_organization_assignment_version"] < 1
    ):
        raise ValueError("original requester and collector must be distinct versioned identities")
    manifest_path = Path(refs["collectors_manifest"])
    if not manifest_path.is_absolute():
        raise ValueError("the original collector manifest requires an absolute reference")
    manifest = WorkerCollectorManifest.model_validate(
        {"schema_version": 1, "collectors": refs["collectors"]}
    )
    if (
        {ref.purpose for ref in manifest.collectors} != {"model", "capability", "delivery"}
        or any(str(ref.tenant_id) != refs["tenant_id"] for ref in manifest.collectors)
        or len({ref.service_identity_id for ref in manifest.collectors}) != 1
        or len({ref.version for ref in manifest.collectors}) != 1
        or canonical(private_json(manifest_path)) != canonical(manifest.model_dump(mode="json"))
    ):
        raise ValueError("the actual original collector manifest must match")
    release = refs["associated_release"]
    if (
        not isinstance(release, dict)
        or set(release)
        != {
            "id",
            "employee_id",
            "release_version",
            "checksum",
            "source_kind",
            "status",
            "m3_publication_qualification",
        }
        or type(release["release_version"]) is not int
        or release["release_version"] < 1
        or re.fullmatch(r"[0-9a-f]{64}", release["checksum"]) is None
        or release["source_kind"] != "acceptance_import"
        or release["status"] != "executable"
        or release["m3_publication_qualification"] is not False
        or any(UUID(release[key]).int == 0 for key in ("id", "employee_id"))
    ):
        raise ValueError("the actual M2 association is required, without M3 qualification")
    return refs


def executor_client_spec() -> dict[str, Any]:
    return {
        "clientId": CLIENT_ID,
        "name": "GridCrew M3 independent calibration executor",
        "enabled": True,
        "publicClient": False,
        "standardFlowEnabled": False,
        "directAccessGrantsEnabled": False,
        "serviceAccountsEnabled": True,
        "protocol": "openid-connect",
        "fullScopeAllowed": False,
        "protocolMappers": [
            {
                "name": "gridcrew-api-audience",
                "protocol": "openid-connect",
                "protocolMapper": "oidc-audience-mapper",
                "consentRequired": False,
                "config": {
                    "included.client.audience": "gridcrew-api",
                    "id.token.claim": "false",
                    "access.token.claim": "true",
                },
            }
        ],
    }


def metadata(
    directory: Path, application_path: Path, references: Path, *, root: Path = ROOT
) -> dict[str, Any]:
    application = load_application(application_path, root)
    refs = observed_references(references, application)
    contract = root / "packages/ts/contracts/openapi.json"
    if contract.is_symlink() or not contract.is_file():
        raise ValueError("the actual generated API contract must be a regular source file")
    if (directory / "executor-client.json").exists() or (
        directory / "executor-client.json"
    ).is_symlink():
        raise ValueError("executor intent cannot adopt an existing credential file")
    contract_hash = hashlib.sha256(canonical(json.loads(contract.read_text())).encode()).hexdigest()
    return {
        "schema_version": 1,
        "kind": "m3_independent_executor_preparation_read_only",
        "directory": str(directory),
        "root": str(root),
        "preparation_source_sha256": source_fingerprint(root),
        "application_plan": str(application_path),
        "application_plan_sha256": checksum(application_path),
        "historical_api_launch_plan": refs["application_plan"],
        "historical_api_launch_source_sha256": refs["application_source_sha256"],
        "historical_api_launch_plan_sha256": refs["application_plan_sha256"],
        "actual_prerequisite_references": str(references),
        "actual_prerequisite_references_sha256": checksum(references),
        "api_base_url": application.plan["api_base_url"],
        "oidc_issuer": application.plan["oidc_issuer"],
        "api_openapi_canonical_sha256": contract_hash,
        "requester_principal_id": refs["requester_principal_id"],
        "tenant_id": refs["tenant_id"],
        "organization_id": refs["organization_id"],
        "workspace_id": refs["workspace_id"],
        "associated_release": refs["associated_release"],
        "proposed_executor": {
            "client": executor_client_spec(),
            "business_key": "m3-calibration-executor-v1",
            "display_name": "M3 independent calibration executor",
            "policy_actions": list(EXECUTOR_ACTIONS),
            "policy_conditions": {"tenant": "actor", "actor_type": ["service"]},
            "assignment_scope_type": "organization",
            "organization_id": refs["organization_id"],
            "service_identity_id": None,
            "principal_id": None,
            "external_subject": None,
            "credential_file_not_created": str(directory / "executor-client.json"),
        },
        "funding": {
            "method": "GET",
            "path": "/api/v1/model-budget-pools/m3-acceptance-v1/enrollment",
            "on_missing_or_unavailable": "stop_without_enrollment",
            "enrollment_post_enabled": False,
            "canonical_original_budget_proven": False,
        },
        "identity_or_iam_writes_enabled": False,
        "models_enabled": False,
        "calibration_enabled": False,
        "workers_started": False,
        "frontend_started": False,
        "provider_credentials_read": False,
        "runtime_readiness_claimed": False,
    }


@dataclass(frozen=True, repr=False)
class ExecutorPreparation:
    directory: Path
    plan: dict[str, Any]
    application: ApplicationPack = field(repr=False)
    references: dict[str, Any]


def load(path: Path, *, root: Path = ROOT) -> ExecutorPreparation:
    directory = path.absolute().parent
    info = directory.stat()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError("executor preparation requires an owned private directory")
    value = private_json(path)
    application = Path(value["application_plan"])
    references = Path(value["actual_prerequisite_references"])
    if not application.is_absolute() or not references.is_absolute():
        raise ValueError("preparation references must be exact absolute paths")
    if canonical(value) != canonical(metadata(directory, application, references, root=root)):
        raise ValueError("executor preparation source, scope or original references changed")
    pack = load_application(application, root)
    return ExecutorPreparation(directory, value, pack, observed_references(references, pack))


def prepare(
    application: Path, references: Path, output: Path, *, root: Path = ROOT
) -> dict[str, Any]:
    if (
        output.exists()
        or output.is_symlink()
        or not output.parent.is_dir()
        or any(p.is_symlink() for p in output.parents)
    ):
        raise ValueError("executor output must be new under an existing non-symlink parent")
    output = output.absolute()
    value = metadata(output, application.absolute(), references.absolute(), root=root)
    output.mkdir(mode=0o700)
    write_private(output / "plan.json", json.dumps(value, ensure_ascii=False, indent=2) + "\n")
    return value


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--application-plan", type=Path, required=True)
    parser.add_argument("--prerequisite-references", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    prepare(args.application_plan, args.prerequisite_references, args.output)
    print("Executor intent prepared offline; no identity, funding, worker or model created.")


if __name__ == "__main__":
    main()
