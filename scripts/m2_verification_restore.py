"""Mandatory S7 restore gates, using original tasks and owned empty targets.

M1's project guard is unchanged. This adapter reuses its lower-level backup
test with explicit dynamic endpoints. No identity re-import over restored data,
no state rewrite, no automatic Schedule enablement, no cleanup after failure.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from uuid import uuid4

from scripts import verify_m1
from scripts.m2_backup_restore import PROJECT_PATTERN, _docker
from scripts.m2_verification_results import pytest_result
from scripts.m2_verification_runner import SourceStack, require_free_ports
from scripts.m2_verification_scope import VERIFICATION_PROJECT
from scripts.verification_support import load_env_file, merged_environment
from scripts.verify_m2_persistence_restore import compose, values, write_environment

PLATFORM_TARGET = re.compile(r"gridcrew-m2-platform-restore-[0-9a-f]{12}")
RESTORED_BROWSER_SPEC = "m2-s7-restored-task.spec.ts"
RESTORED_TASK_NAMES = (
    "completed",
    "waiting_input",
    "waiting_approval",
    "compensation_pending",
    "scheduled_completed",
)


def owned_service_ids(project: str) -> dict[str, str]:
    """S7-owned inspection adapter; S6/M1 project guards remain unchanged."""
    if not any(
        pattern.fullmatch(project)
        for pattern in (VERIFICATION_PROJECT, PROJECT_PATTERN, PLATFORM_TARGET)
    ):
        raise RuntimeError("service inspection project is outside verification scope")
    ids = _docker(["ps", "-aq", "--filter", f"label=com.docker.compose.project={project}"]).split()
    if not ids:
        raise RuntimeError("owned project has no containers")
    template = (
        '{"id":{{json .Id}},"name":{{json .Name}},'
        '"project":{{json (index .Config.Labels "com.docker.compose.project")}},'
        '"service":{{json (index .Config.Labels "com.docker.compose.service")}}}'
    )
    rows = _docker(["inspect", "--format", template, *ids]).splitlines()
    result: dict[str, str] = {}
    for raw in rows:
        row = json.loads(raw)
        service = row["service"]
        if (
            row["project"] != project
            or not isinstance(service, str)
            or not service
            or service in result
            or not row["name"].lstrip("/").startswith(project + "-")
            or not re.fullmatch(r"[0-9a-f]{64}", row["id"])
        ):
            raise RuntimeError("owned service identity or labels differ")
        result[service] = row["id"]
    if len(result) != len(ids):
        raise RuntimeError("owned service inspection is incomplete")
    return result


def write_private_json(path: Path, document: Mapping[str, Any]) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        json.dump(document, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def browser_values(configured: Mapping[str, str]) -> dict[str, str]:
    """API/Web listeners only; original env/cut and identity issuer stay immutable."""
    return {
        **configured,
        "GRIDCREW_M2_DR_API_PORT": "8000",
        "GRIDCREW_M2_DR_WEB_PORT": "5173",
        "GRIDCREW_API_PUBLIC_BASE_URL": "http://127.0.0.1:8000",
        "GRIDCREW_WEB_BASE_URL": "http://127.0.0.1:5173",
    }


def copy_identity(source: Mapping[str, str], target: dict[str, str]) -> None:
    for key in source:
        if (
            key.startswith("GRIDCREW_KEYCLOAK_") and not key.endswith("POSTGRES_PASSWORD")
        ) or key in {
            "GRIDCREW_OIDC_CLIENT_SECRET",
            "GRIDCREW_OIDC_ISSUER",
            "GRIDCREW_OIDC_AUTHORIZATION_ENDPOINT",
            "GRIDCREW_OIDC_END_SESSION_ENDPOINT",
            "GRIDCREW_M2_DR_KEYCLOAK_PORT",
        }:
            target[key] = source[key]


def owned_cleanup(path: Path) -> None:
    """Remove only an exact newly minted project's fixed Compose resources."""
    if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077:
        raise RuntimeError("owned cleanup requires private verification configuration")
    configured = load_env_file(path)
    project = configured.get("GRIDCREW_COMPOSE_PROJECT_NAME", "")
    if (
        not any(
            pattern.fullmatch(project)
            for pattern in (VERIFICATION_PROJECT, PROJECT_PATTERN, PLATFORM_TARGET)
        )
        or configured.get("GRIDCREW_ENV") != "test"
    ):
        raise RuntimeError("owned cleanup project is outside verification scope")
    services = {
        "postgres",
        "seaweedfs",
        "keycloak",
        "keycloak-init",
        "temporal",
        "temporal-schema",
        "temporal-namespace",
        "temporal-ui",
        "jaeger",
        "otel-collector",
        "migrate",
        "web",
        "api",
        "dispatcher",
        "event-publisher",
        "worker-agent",
        "worker-tool",
        "worker-artifact",
    }
    if not set(owned_service_ids(project)) <= services:
        raise RuntimeError("owned cleanup refuses unexpected services")
    for kind, expected in (
        ("volume", {f"{project}_gridcrew-postgres", f"{project}_gridcrew-seaweedfs"}),
        ("network", {f"{project}-net"}),
    ):
        names = _docker(
            [
                kind,
                "ls",
                "--format",
                "{{.Name}}",
                "--filter",
                f"label=com.docker.compose.project={project}",
            ]
        ).splitlines()
        if not set(names) <= expected:
            raise RuntimeError("owned cleanup refuses unexpected volumes/networks")
    compose(
        path,
        configured,
        "--profile",
        "web",
        "--profile",
        "observability",
        "down",
        "--volumes",
        "--remove-orphans",
        timeout_seconds=900,
        inherit_gridcrew=False,
    )
    for kind in ("container", "volume", "network"):
        command = ["docker", kind, "ls", "-q"]
        if kind == "container":
            command.append("-a")
        command.extend(["--filter", f"label=com.docker.compose.project={project}"])
        if subprocess.check_output(command, timeout=30).strip():
            raise RuntimeError("owned cleanup left verification resources behind")


def platform_restore(stack: SourceStack, environment: Mapping[str, str]) -> dict[str, Any]:
    directory = Path(tempfile.mkdtemp(prefix="gridcrew-m2-platform-restore-", dir=stack.directory))
    directory.chmod(0o700)
    target = values(f"gridcrew-m2-platform-restore-{uuid4().hex[:12]}")
    copy_identity(stack.configured, target)
    target = browser_values(target)
    target_path = directory / "target.env"
    write_environment(target_path, target)
    compose(
        target_path,
        target,
        "up",
        "-d",
        "--wait",
        "--wait-timeout",
        "120",
        "postgres",
        "seaweedfs",
        timeout_seconds=900,
        inherit_gridcrew=False,
    )
    # Source application writers were drained by source_core. Freeze realm writes.
    stack.compose("stop", "keycloak")
    backup = verify_m1.backup_environment(
        stack.configured, target, source_port=int(stack.configured["GRIDCREW_POSTGRES_PORT"])
    )
    for database, user, password in (
        ("GRIDCREW", "gridcrew_migrator", "GRIDCREW_MIGRATION_POSTGRES_PASSWORD"),
        ("KEYCLOAK", "keycloak", "GRIDCREW_KEYCLOAK_POSTGRES_PASSWORD"),
    ):
        backup[f"GRIDCREW_RESTORE_{database}_DATABASE_URL"] = (
            f"postgresql+asyncpg://{user}:{target[password]}"
            f"@127.0.0.1:{target['GRIDCREW_POSTGRES_PORT']}/{database.lower()}"
        )
    backup["GRIDCREW_RESTORE_S3_ENDPOINT"] = f"http://127.0.0.1:{target['GRIDCREW_S3_PORT']}"
    result = stack.pytest(
        "platform-restore",
        ("tests/integration/test_m1_backup_restore.py",),
        environment={**environment, **backup},
    )
    manifests = list((stack.directory / "platform-restore-pytest").rglob("m1-backup/manifest.json"))
    receipts = list((stack.directory / "platform-restore-pytest").rglob("restore-receipt.json"))
    if len(manifests) != 1 or len(receipts) != 1:
        raise RuntimeError("platform restore must produce exactly one actual manifest/receipt")
    # No keycloak-init: the restored realm and its original mappings are authoritative.
    compose(
        target_path,
        target,
        "up",
        "-d",
        "--wait",
        "--wait-timeout",
        "240",
        "temporal",
        timeout_seconds=900,
        inherit_gridcrew=False,
    )
    compose(
        target_path,
        target,
        "up",
        "-d",
        "--no-deps",
        "--wait",
        "--wait-timeout",
        "240",
        "keycloak",
        timeout_seconds=900,
        inherit_gridcrew=False,
    )
    compose(
        target_path,
        target,
        "up",
        "-d",
        "--no-deps",
        "temporal-namespace",
        timeout_seconds=900,
        inherit_gridcrew=False,
    )
    initializer = owned_service_ids(target["GRIDCREW_COMPOSE_PROJECT_NAME"])["temporal-namespace"]
    if _docker(["wait", initializer]).strip() != "0":
        raise RuntimeError("restored platform fresh Temporal namespace initializer failed")
    require_free_ports((8000, 5173))
    compose(
        target_path,
        target,
        "--profile",
        "web",
        "up",
        "-d",
        "--no-deps",
        "--build",
        "--wait",
        "--wait-timeout",
        "240",
        "api",
        "web",
        timeout_seconds=900,
        inherit_gridcrew=False,
    )
    browser = stack.playwright(
        "platform-restore-browser",
        ("m1-restored-environment.spec.ts",),
        environment={
            **merged_environment(target, inherit_gridcrew=False),
            "GRIDCREW_E2E_M1_RESTORE": "true",
            "GRIDCREW_E2E_M1_RESTORE_MANIFEST": str(manifests[0]),
            "GRIDCREW_PLAYWRIGHT_CHANNEL": "chrome",
        },
    )
    owned_cleanup(target_path)
    # Success only. The final global inventory also proves source resources gone.
    owned_cleanup(stack.env_file)
    return {
        "pytest": result,
        "browser": browser,
        "source_project": stack.project,
        "target_project": target["GRIDCREW_COMPOSE_PROJECT_NAME"],
        "temporal_business_history_restored": False,
    }


def restored_task_expectations(directory: Path) -> dict[str, Any]:
    original = json.loads((directory / "original-business-references.json").read_text())
    restored = json.loads((directory / "business-restore-reference.json").read_text())
    if set(original["tasks"]) != set(RESTORED_TASK_NAMES) or set(restored["tasks"]) != set(
        RESTORED_TASK_NAMES
    ):
        raise RuntimeError("business restoration is missing required original tasks")
    tasks = []
    for name in RESTORED_TASK_NAMES:
        before = original["tasks"][name]
        after = restored["tasks"][name]
        if (
            before["id"] != after["task_id"]
            or before["execution"]["run_id"] != after["run_id"]
            or before["execution"]["workflow_id"] != after["workflow_id"]
            or after["final_state"]
            != ("cancelled" if name == "compensation_pending" else "completed")
        ):
            raise RuntimeError("restored browser requires the unchanged original task and Run")
        tasks.append({"name": name, "business_key": before["business_key"], **after})
    return {
        "schema_version": 1,
        "tasks": tasks,
        "browser_scope": "Read original tasks after HTTP/SDK recovery; not browser-driven recovery",
    }


def execution_restore(
    stack: SourceStack, kind: str, environment: Mapping[str, str]
) -> dict[str, Any]:
    if kind not in {"persistence", "business"}:
        raise RuntimeError("unknown mandatory restoration gate")
    prefix = "gridcrew-m2-s6-dr-" + ("business-" if kind == "business" else "")
    directory = Path(tempfile.mkdtemp(prefix=prefix, dir=stack.directory))
    directory.chmod(0o700)
    result_path = stack.directory / f"{kind}-restore.json"
    stack.run(
        f"{kind}-restore",
        [
            sys.executable,
            f"scripts/verify_m2_{kind}_restore.py",
            "--new-workspace",
            str(directory),
            "--result-file",
            str(result_path),
        ],
        environment={**environment, "PYTEST_ADDOPTS": ""},
    )
    result = pytest_result(result_path, (f"tests/integration/test_m2_{kind}_restore.py",))
    response: dict[str, Any] = {"pytest": result}
    if kind == "business":
        expected = directory / "browser-original-tasks.json"
        write_private_json(expected, restored_task_expectations(directory))
        target = browser_values(load_env_file(directory / "target.env"))
        require_free_ports((8000, 5173))
        compose(
            directory / "target.env",
            target,
            "--profile",
            "web",
            "up",
            "-d",
            "--no-deps",
            "--build",
            "--wait",
            "--wait-timeout",
            "240",
            "api",
            "web",
            timeout_seconds=900,
            inherit_gridcrew=False,
        )
        response["browser"] = stack.playwright(
            "business-restore-browser",
            (RESTORED_BROWSER_SPEC,),
            environment={
                **merged_environment(target, inherit_gridcrew=False),
                "GRIDCREW_E2E_M2_RESTORE": "true",
                "GRIDCREW_E2E_M2_RESTORE_TASKS": str(expected),
                "GRIDCREW_PLAYWRIGHT_CHANNEL": "chrome",
            },
        )
        response["original_tasks"] = json.loads(expected.read_text())
    source_path, target_path = directory / "source.env", directory / "target.env"
    response["projects"] = [
        load_env_file(path)["GRIDCREW_COMPOSE_PROJECT_NAME"] for path in (source_path, target_path)
    ]
    owned_cleanup(target_path)
    owned_cleanup(source_path)
    return response
