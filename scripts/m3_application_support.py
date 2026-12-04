"""Source-bound API preparation over original infrastructure, without loading model keys."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from scripts.m3_database_support import (
    ROOT,
    controlled_environment,
    migration_head,
    read_private,
    source_fingerprint,
)
from scripts.m3_runtime_support import SERVICES, RuntimePack, load_pack, public_sources


def canonical(value: object) -> str:
    return json.dumps(
        value, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False
    )


def private_json(path: Path) -> dict[str, Any]:
    def pairs(values: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in values:
            if key in result:
                raise ValueError("application inputs cannot contain duplicate JSON members")
            result[key] = value
        return result

    value = json.loads(read_private(path), object_pairs_hook=pairs)
    if not isinstance(value, dict):
        raise ValueError("application inputs require an explicit JSON object")
    return value


def checksum(path: Path) -> str:
    return hashlib.sha256(read_private(path).encode()).hexdigest()


def original_infrastructure(path: Path, root: Path = ROOT) -> RuntimePack:
    # The original initialization retains its own historical source identity.
    # A separate current application plan binds the code to be served.
    pack = load_pack(path, root, stopping=True)
    if pack.plan["supporting_sources"] != public_sources(root):
        raise ValueError("original infrastructure support sources changed")
    return pack


def original_resources(path: Path, pack: RuntimePack) -> dict[str, Any]:
    value = private_json(path)
    if (
        set(value) != {"containers", "network_id", "volumes", "plan_checksum", "complete"}
        or value["complete"] is not True
        or value["plan_checksum"] != pack.checksum
        or not isinstance(value["containers"], dict)
        or set(value["containers"]) != set(SERVICES)
        or not isinstance(value["volumes"], dict)
        or set(value["volumes"]) != set(pack.plan["volumes"])
        or not isinstance(value["network_id"], str)
        or re.fullmatch(r"[0-9a-f]{64}", value["network_id"]) is None
    ):
        raise ValueError("complete original native resource proof is required")
    for name, entry in value["containers"].items():
        if (
            not isinstance(entry, dict)
            or set(entry) != {"id", "image_id", "reference"}
            or not isinstance(entry["id"], str)
            or re.fullmatch(r"[0-9a-f]{64}", entry["id"]) is None
            or not isinstance(entry["image_id"], str)
            or re.fullmatch(r"sha256:[0-9a-f]{64}", entry["image_id"]) is None
            or entry["reference"] != pack.compose["services"][name]["image"]
        ):
            raise ValueError("original container provenance is incomplete")
    if len({entry["id"] for entry in value["containers"].values()}) != len(SERVICES):
        raise ValueError("original native containers must be distinct")
    for name, entry in value["volumes"].items():
        if not isinstance(entry, dict) or entry.get("name") != pack.plan["volumes"][name]:
            raise ValueError("original persistent volume provenance differs")
    return value


def original_endpoint(pack: RuntimePack) -> str:
    receipt = private_json(pack.directory / "start/result.json")
    endpoint = receipt.get("docker_endpoint")
    if (
        receipt.get("plan_checksum") != pack.checksum
        or not isinstance(endpoint, str)
        or not endpoint.startswith("unix:///")
        or "\n" in endpoint
    ):
        raise ValueError("the original local Docker endpoint receipt is required")
    return endpoint


def api_command(pack: RuntimePack, root: Path = ROOT) -> list[str]:
    return [
        str(root / ".venv/bin/python"),
        "-m",
        "uvicorn",
        "gridcrew_api.app:create_app",
        "--factory",
        "--host",
        "127.0.0.1",
        "--port",
        str(pack.plan["ports"]["api"]),
        "--workers",
        "1",
        "--no-access-log",
        "--no-server-header",
        "--log-config",
        str(root / "packages/py/observability/src/gridcrew_observability/uvicorn_logging.json"),
    ]


def metadata(
    directory: Path, infrastructure: Path, resources: Path, *, root: Path = ROOT
) -> dict[str, Any]:
    pack = original_infrastructure(infrastructure, root)
    original_resources(resources, pack)
    disabled_environment_file = directory / "environment-file-disabled"
    if disabled_environment_file.exists() or disabled_environment_file.is_symlink():
        raise ValueError("the API's implicit environment-file path must remain absent")
    return {
        "schema_version": 1,
        "kind": "m3_local_api_asset_preparation",
        "status": "prepared_not_started",
        "root": str(root),
        "directory": str(directory),
        "application_source_sha256": source_fingerprint(root),
        "application_migration_head": migration_head(root),
        "infrastructure_plan": str(infrastructure),
        "infrastructure_plan_sha256": pack.checksum,
        "initialization_source_sha256": pack.plan["source_sha256"],
        "original_resources": str(resources),
        "original_resources_sha256": checksum(resources),
        "docker_endpoint": original_endpoint(pack),
        "project": pack.plan["project"],
        "api_base_url": pack.host["GRIDCREW_API_PUBLIC_BASE_URL"],
        "oidc_issuer": pack.host["GRIDCREW_OIDC_ISSUER"],
        "object_bucket": pack.host["GRIDCREW_S3_BUCKET"],
        "host_environment_reference": str(pack.directory / "host.env"),
        "api_environment_file": str(disabled_environment_file),
        "schema_inspection": "original_migrator_connection_read_only",
        "application_database_role": "gridcrew",
        "command": api_command(pack, root),
        "runtime_profile": "core",
        "models_enabled": False,
        "calibration_enabled": False,
        "application_workers_started": False,
        "frontend_started": False,
        "automatic_funding_enrollment": False,
        "oidc_login_verified": False,
        "full_m3_readiness_claimed": False,
        "otlp_export_enabled": False,
        "structured_logs_and_database_audit": True,
        "api_start_may_create_exact_private_bucket": True,
        "process_lifecycle": "foreground_exec_owned_session_interrupt",
        "requires_specific_application_start_authorization": True,
    }


@dataclass(frozen=True, repr=False)
class ApplicationPack:
    directory: Path
    plan: dict[str, Any]
    infrastructure: RuntimePack = field(repr=False)
    resources: dict[str, Any]

    def __repr__(self) -> str:
        return f"ApplicationPack(project={self.plan['project']!r}, credentials=<private>)"

    async def open_task_start_collector(
        self, plan: Any, namespace: str, sources: Any, roster: Any
    ) -> Any:
        from scripts.m3_pending_task_starts import open_task_start_collector

        return await open_task_start_collector(
            self.infrastructure, plan, namespace, sources, roster
        )


def load_application(path: Path, root: Path = ROOT) -> ApplicationPack:
    directory = path.absolute().parent
    info = directory.stat()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError("application plan requires an owned private directory")
    plan = private_json(path)
    original = Path(plan["infrastructure_plan"])
    resources = Path(plan["original_resources"])
    if not original.is_absolute() or not resources.is_absolute():
        raise ValueError("application inputs require exact absolute original references")
    expected = metadata(directory, original, resources, root=root)
    if canonical(plan) != canonical(expected):
        raise ValueError("application source, scope or original provenance changed")
    pack = original_infrastructure(original, root)
    return ApplicationPack(directory, plan, pack, original_resources(resources, pack))


def application_environment(pack: ApplicationPack) -> dict[str, str]:
    environment = controlled_environment(os.environ)
    environment.update(
        {
            key: value
            for key, value in pack.infrastructure.host.items()
            if key != "GRIDCREW_MIGRATION_DATABASE_URL"
        }
    )
    environment.update(
        PYTHONPATH=str(ROOT),
        GRIDCREW_ENV_FILE=pack.plan["api_environment_file"],
        GRIDCREW_SERVICE_NAME="gridcrew-m3-api-preparation",
        GRIDCREW_RUNTIME_PROFILE="core",
        GRIDCREW_API_MAINTENANCE_MODE="false",
        GRIDCREW_M3_CALLS_ENABLED="false",
        GRIDCREW_M3_PAID_CALLS_AUTHORIZED="false",
        GRIDCREW_M3_EGRESS_MODE="deny",
        OTEL_SDK_DISABLED="true",
    )
    return environment
