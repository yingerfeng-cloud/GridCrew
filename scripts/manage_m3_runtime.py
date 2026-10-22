"""Offline review by default; explicit owned infrastructure actions require user scope."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import shutil
import stat
import traceback
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from socket import socket as socket
from typing import Any
from uuid import UUID, uuid4

from scripts.m2_verification_results import pytest_result
from scripts.m3_database_support import (
    ROOT,
    controlled_environment,
    local_docker_command,
    read_private,
    write_private,
)
from scripts.m3_runtime_identity import inspect_initialization
from scripts.m3_runtime_resources import (
    owned_resources,
    require_absent,
    verify_inventory,
    verify_stop_inventory,
)
from scripts.m3_runtime_support import LONG_SERVICES, SERVICES, RuntimePack, load_pack
from scripts.verify_m3_database import (
    Docker,
    run_check,
)
from scripts.verify_m3_database import (
    execute as execute_database,
)
from scripts.verify_m3_database import (
    load_pack as load_database_pack,
)


def record(directory: Path, name: str, value: object) -> None:
    write_private(directory / name, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def observation_directory(pack: RuntimePack, name: str) -> Path:
    parent = pack.directory / name
    if parent.is_symlink():
        raise ValueError("runtime observations cannot traverse a symbolic link")
    parent.mkdir(mode=0o700, exist_ok=True)
    info = parent.stat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise ValueError("runtime observations require an owned private directory")
    directory = parent / str(uuid4())
    directory.mkdir(mode=0o700)
    return directory


@contextmanager
def operation_lock(pack: RuntimePack) -> Iterator[None]:
    import fcntl

    descriptor = os.open(
        pack.directory / "operation.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600
    )
    with os.fdopen(descriptor, "r+") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise ValueError("the runtime operation lock must be an owned regular private file")
        try:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("another actual process holds this runtime operation lock") from None
        try:
            yield
        finally:
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def database_proof(pack: RuntimePack) -> dict[str, Any]:
    child = load_database_pack(Path(pack.plan["database_validation_plan"]))
    execution = child.directory / "execution"
    result = json.loads(read_private(execution / "result.json"))
    if (
        result.get("status") != "passed"
        or result.get("scope") != "postgresql_only"
        or result.get("run") != child.plan["run"]
        or result.get("owned_resources_cleaned") is not True
    ):
        raise RuntimeError(
            "the exact current database gate must pass and clean its own resources first"
        )
    empty = pytest_result(
        execution / "empty-and-m2-upgrade.json",
        [child.plan["empty_upgrade_case"].split("::", 1)[0]],
    )
    remainder = pytest_result(
        execution / "m3-database-integration.json", child.plan["database_modules"]
    )
    original = json.loads(read_private(execution / "empty-and-m2-upgrade.json"))
    remaining = json.loads(read_private(execution / "m3-database-integration.json"))
    expected = collect_current_database_scope(pack)
    if (
        original["collected"] != [child.plan["empty_upgrade_case"]]
        or remaining["collected"]
        != [node for node in expected if node != child.plan["empty_upgrade_case"]]
        or empty["passed"] != 1
        or set(original["collected"]) & set(remaining["collected"])
    ):
        raise RuntimeError("the database gate scope overlaps or lost the original upgrade case")
    return {
        "status": "passed",
        "passed": empty["passed"] + remainder["passed"],
        "source_sha256": child.plan["source_sha256"],
        "migration_head": child.plan["migration_head"],
    }


def collect_current_database_scope(pack: RuntimePack) -> list[str]:
    directory = observation_directory(pack, "database-observations")
    output = directory / "collection.json"
    environment = controlled_environment(os.environ)
    environment.update(
        PYTHONPATH=str(ROOT),
        PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
        GRIDCREW_ENV_FILE=str(directory / "no-local-environment-file"),
        GRIDCREW_M3_CALLS_ENABLED="false",
    )
    run_check(
        directory,
        "collect-current",
        [
            str(ROOT / ".venv/bin/python"),
            "-m",
            "scripts.collect_m3_database",
            "--output",
            str(output),
        ],
        environment,
    )
    source = json.loads(read_private(output))
    expected = source.get("collected")
    if (
        source.get("schema_version") != 1
        or source.get("status") != "collected_only"
        or not isinstance(expected, list)
        or not expected
        or any(not isinstance(node, str) for node in expected)
        or len(set(expected)) != len(expected)
    ):
        raise RuntimeError("the independent required database collection is unavailable")
    load_pack(pack.directory / "plan.json")
    return expected


def validate_database(pack: RuntimePack) -> dict[str, Any]:
    child = load_database_pack(Path(pack.plan["database_validation_plan"]))
    if not (child.directory / "execution").exists():
        execute_database(child)
    # An existing incomplete or failed execution is inspected, never automatically rerun.
    return database_proof(pack)


def docker_for(directory: Path, endpoint: str | None = None) -> Docker:
    binary = shutil.which("docker")
    if binary is None:
        raise RuntimeError("Docker executable is unavailable")
    return Docker(local_docker_command(binary, endpoint), directory)


def start(pack: RuntimePack) -> dict[str, Any]:
    gate = database_proof(pack)
    directory = pack.directory / "start"
    directory.mkdir(mode=0o700)
    record(
        directory, "started.json", {"scope": "infrastructure_only", "plan_checksum": pack.checksum}
    )
    result: dict[str, Any] = {
        "status": "failed",
        "plan_checksum": pack.checksum,
        "automatic_retry": False,
        "model_calls_started": False,
    }
    docker: Docker | None = None
    before: dict[str, Any] | None = None
    try:
        for port in pack.plan["ports"].values():
            with socket() as listener:
                listener.bind(("127.0.0.1", port))
        docker = docker_for(directory)
        result["docker_endpoint"] = docker.command[-1]
        before = docker.inventory()
        record(directory, "resources-before.json", before)
        require_absent(before, pack)
        load_pack(pack.directory / "plan.json")
        compose = [
            "compose",
            "--env-file",
            str(pack.directory / "private.env"),
            "--project-directory",
            str(ROOT),
            "--project-name",
            pack.plan["project"],
            "-f",
            str(pack.directory / "compose.runtime.yaml"),
        ]
        docker.call(
            [
                *compose,
                "up",
                "-d",
                "--wait",
                "--wait-timeout",
                "300",
                *(service for service in SERVICES if service in LONG_SERVICES),
            ],
            timeout=420,
        )
        verify_inventory(before, docker.inventory(), pack)
        load_pack(pack.directory / "plan.json")
        # These terminal jobs have no dependent service. Compose --wait can treat
        # their successful exit as a failed service; wait on their original IDs.
        jobs = ("keycloak-init", "temporal-namespace")
        docker.call([*compose, "up", "-d", "--no-deps", *jobs], timeout=180)
        verify_inventory(before, docker.inventory(), pack)
        pending = owned_resources(docker, pack, ready=False)
        exits = docker.call(
            ["wait", *(pending["containers"][name]["id"] for name in jobs)], timeout=180
        )
        if exits.splitlines() != ["0", "0"]:
            raise RuntimeError("one-shot infrastructure jobs did not both complete with exit 0")
        after = docker.inventory()
        record(directory, "resources-after.json", after)
        verify_inventory(before, after, pack)
        resources = owned_resources(docker, pack, ready=True)
        record(directory, "owned-resources.json", resources)
        load_pack(pack.directory / "plan.json")
        result.update(
            status="started",
            resources=resources,
            database_gate=gate,
            initialization_performed=False,
            api_or_frontend_started=False,
        )
    except Exception as error:
        write_private(directory / "failure.txt", traceback.format_exc())
        record(
            directory,
            "failure.json",
            {"error_type": type(error).__name__, "resources_retained": True},
        )
        if docker is not None and before is not None:
            try:
                record(directory, "resources-at-failure.json", docker.inventory())
                partial = owned_resources(docker, pack, ready=False, complete=False)
                record(directory, "partial-owned-resources.json", partial)
            except Exception:
                result["partial_ownership_proven"] = False
        raise
    finally:
        record(directory, "result.json", result)
    return result


def original_start(pack: RuntimePack) -> dict[str, Any]:
    result: dict[str, Any] = json.loads(read_private(pack.directory / "start/result.json"))
    if result.get("plan_checksum") != pack.checksum or not isinstance(
        result.get("docker_endpoint"), str
    ):
        raise RuntimeError("the original runtime start receipt is required")
    return result


def service_subject_from_log(value: str) -> str:
    if len(value.encode()) > 65536:
        raise ValueError("the actual local service mapping source must remain bounded")
    matches: list[str] = re.findall(r'\{\s*"id"\s*:\s*"([^"\n]+)"\s*\}', value)
    if len(matches) != 1 or str(UUID(matches[0])) != matches[0] or UUID(matches[0]).int == 0:
        raise ValueError("one actual service-account subject from the owned IdP job is required")
    return matches[0]


def initialize(pack: RuntimePack, *, inspect_only: bool = False) -> dict[str, Any]:
    if not inspect_only:
        database_proof(pack)
    prior = original_start(pack)
    if prior.get("status") != "started":
        raise RuntimeError(
            "all owned infrastructure must have started successfully before initialization"
        )
    directory = (
        observation_directory(pack, "identity-observations")
        if inspect_only
        else pack.directory / "initialize"
    )
    if not inspect_only:
        directory.mkdir(mode=0o700)
    result: dict[str, Any] = {
        "status": "failed",
        "plan_checksum": pack.checksum,
        "automatic_retry": False,
        "model_run_ready": False,
    }
    try:
        docker = docker_for(directory, prior["docker_endpoint"])
        resources = owned_resources(docker, pack, ready=True)
        if resources != prior.get("resources"):
            raise RuntimeError("original native infrastructure identities changed")
        raw = docker.call(["logs", "--tail", "200", resources["containers"]["keycloak-init"]["id"]])
        subject = service_subject_from_log(raw)
        record(
            directory,
            "service-subject-source.json",
            {
                "subject": subject,
                "container_id": resources["containers"]["keycloak-init"]["id"],
                "raw_log_sha256": hashlib.sha256(raw.encode()).hexdigest(),
            },
        )
        if not inspect_only:
            environment = controlled_environment(os.environ)
            environment.update(pack.host)
            environment.update(
                PYTHONPATH=str(ROOT),
                GRIDCREW_ENV_FILE=str(pack.directory / "host.env"),
                GRIDCREW_DATABASE_URL=pack.host["GRIDCREW_MIGRATION_DATABASE_URL"],
            )
            python = str(ROOT / ".venv/bin/python")
            for label, args in (
                (
                    "migrate",
                    [
                        "-m",
                        "alembic",
                        "-c",
                        "migrations/alembic.ini",
                        "upgrade",
                        pack.plan["migration_head"],
                    ],
                ),
                ("schema-check", ["-m", "alembic", "-c", "migrations/alembic.ini", "check"]),
                (
                    "identity-bootstrap",
                    [
                        "-m",
                        "scripts.bootstrap_local_identity",
                        "--human",
                        "22000000-0000-4000-8000-000000000001=Local Test "
                        "Operator=operator@example.invalid",
                        "--human",
                        "22000000-0000-4000-8000-000000000002=Local Test "
                        "Member=member@example.invalid",
                        "--service-subject",
                        subject,
                        "--initialize-m3-acceptance-operator",
                        "--initialization-source-sha256",
                        pack.plan["source_sha256"],
                        "--initialization-plan-sha256",
                        pack.checksum,
                        "--initialization-request-id",
                        pack.plan["initialization_request_id"],
                        "--initialization-reason",
                        "Explicit first local M3 infrastructure initialization",
                    ],
                ),
            ):
                load_pack(pack.directory / "plan.json")
                run_check(directory, label, [python, *args], environment)
                verify_inventory(
                    json.loads(read_private(pack.directory / "start/resources-before.json")),
                    docker.inventory(),
                    pack,
                )
        observed = asyncio.run(inspect_initialization(pack, subject))
        record(directory, "actual-identity.json", observed)
        load_pack(pack.directory / "plan.json")
        if not inspect_only and observed.get("status") != "initialized":
            raise RuntimeError("the original initialization is not currently available")
        result.update(
            status="observed" if inspect_only else "initialized", actual_identity=observed
        )
    except Exception as error:
        write_private(directory / "failure.txt", traceback.format_exc())
        record(
            directory,
            "failure.json",
            {"error_type": type(error).__name__, "original_receipts_preserved": True},
        )
        raise
    finally:
        record(directory, "result.json", result)
    return result


def stop(pack: RuntimePack) -> dict[str, Any]:
    prior = original_start(pack)
    name = (
        "owned-resources.json"
        if (pack.directory / "start/owned-resources.json").exists()
        else "partial-owned-resources.json"
    )
    original = json.loads(read_private(pack.directory / "start" / name))
    directory = observation_directory(pack, "stop")
    result: dict[str, Any] = {
        "status": "failed",
        "plan_checksum": pack.checksum,
        "volumes_removed": False,
        "automatic_restart": False,
    }
    try:
        docker = docker_for(directory, prior["docker_endpoint"])
        current = owned_resources(
            docker, pack, ready=False, complete=bool(original.get("complete"))
        )
        if current != original:
            raise RuntimeError("original native ownership changed; stop cannot guess replacements")
        before = docker.inventory()
        record(directory, "resources-before.json", before)
        for service in reversed(SERVICES):
            entry = original["containers"].get(service)
            if entry is None:
                continue
            if (
                owned_resources(docker, pack, ready=False, complete=bool(original["complete"]))
                != original
            ):
                raise RuntimeError("original native ownership changed during stop")
            observed = docker.inventory()
            verify_stop_inventory(before, observed, original)
            if observed["containers"][entry["id"]]["running"] is True:
                docker.call(["container", "stop", "--time", "30", entry["id"]], timeout=45)
            verify_stop_inventory(before, docker.inventory(), original)
        after = docker.inventory()
        if any(
            after["containers"][entry["id"]]["running"] for entry in original["containers"].values()
        ):
            raise RuntimeError("an original owned container is still running")
        record(directory, "resources-after.json", after)
        result.update(status="stopped", owned_container_count=len(original["containers"]))
    except Exception as error:
        write_private(directory / "failure.txt", traceback.format_exc())
        record(
            directory,
            "failure.json",
            {"error_type": type(error).__name__, "resources_retained": True},
        )
        raise
    finally:
        record(directory, "result.json", result)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", required=True, type=Path)
    action = parser.add_mutually_exclusive_group()
    for name in ("validate-database", "start", "initialize", "inspect-initialization", "stop"):
        action.add_argument("--" + name, action="store_true")
    args = parser.parse_args()
    try:
        pack = load_pack(args.plan, stopping=args.stop)
        if not any(
            (
                args.validate_database,
                args.start,
                args.initialize,
                args.inspect_initialization,
                args.stop,
            )
        ):
            print("Runtime package validated offline. No Docker, database or model was contacted.")
            return
        with operation_lock(pack):
            if args.validate_database:
                result = validate_database(pack)
            elif args.start:
                result = start(pack)
            elif args.initialize or args.inspect_initialization:
                result = initialize(pack, inspect_only=args.inspect_initialization)
            else:
                result = stop(pack)
        print(
            json.dumps(
                {
                    "status": result["status"],
                    "model_calls_started": False,
                    "full_m3_gate_passed": False,
                }
            )
        )
    except Exception as error:
        print(
            f"M3 infrastructure operation stopped ({type(error).__name__}). "
            "Inspect this package's private receipts; no automatic retry."
        )
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
