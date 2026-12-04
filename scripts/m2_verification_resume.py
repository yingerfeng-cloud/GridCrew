"""Resume only an owned, empty prerequisite stack from a failed unified build.

The original pre-creation inventory remains authoritative. This is not a way to
reuse business data, waive fresh-clone installation, or resume a partial test run.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from sqlalchemy import URL, exists, select, table, text
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.client import Client

from scripts.m2_fresh_clone import source_inventory
from scripts.m2_verification_restore import owned_service_ids
from scripts.m2_verification_runner import (
    OBSERVABILITY_PORTS,
    SourceStack,
    docker_resource_inventory,
    require_free_ports,
)


def private_receipt(directory: Path, name: str) -> dict[str, Any]:
    path = directory / name
    if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077:
        raise RuntimeError("M2 continuation requires private, regular original receipts")
    value = json.loads(path.read_text())
    if not isinstance(value, dict):
        raise RuntimeError("M2 continuation receipt must be an object")
    return value


def original_attempt(directory: Path, root: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    if (
        directory.is_symlink()
        or not directory.is_dir()
        or not directory.name.startswith("gridcrew-m2-acceptance-")
        or directory.stat().st_mode & 0o077
    ):
        raise RuntimeError("M2 continuation requires an original private unified attempt")
    failed = private_receipt(directory, "failed-stage.json")
    owned = private_receipt(directory, "owned-source.json")
    installed = private_receipt(directory, "installed-stage.json")
    before = private_receipt(directory, "resources-before.json")
    commands = failed.get("commands", [])
    if (
        failed.get("s7_implementation_gate_passed") is not False
        or failed.get("candidate_commit") is not None
        or failed.get("completed_gates") != ["quality"]
        or failed.get("error_type") != "TimeoutExpired"
        or failed.get("resources_retained") is not True
        or failed.get("owned_source") != owned.get("project")
        or failed.get("private_source_directory") != owned.get("private_directory")
        or len(commands) != 5
        or commands[0].get("label") != "quality"
        or commands[0].get("exit_code") != 0
        or any(row.get("label") != "compose" for row in commands[1:])
        or [row.get("exit_code") for row in commands[1:]] != [0, 0, 0, 1]
        or [row.get("arguments") for row in commands[1:]]
        != [
            [
                "up",
                "-d",
                "--wait",
                "--wait-timeout",
                "240",
                "postgres",
                "seaweedfs",
                "keycloak",
                "temporal",
            ],
            ["up", "-d", "--no-deps", "keycloak-init", "temporal-namespace"],
            ["run", "--rm", "migrate"],
            ["up", "-d", "--build", "--wait", "--wait-timeout", "240"],
        ]
        or set(before) != {"containers", "volumes", "networks"}
    ):
        raise RuntimeError("M2 continuation is limited to the original pre-business build failure")
    current = source_inventory(root)
    stable = {
        "uv.lock",
        "pnpm-lock.yaml",
        "infra/compose/compose.yaml",
        "infra/compose/disaster-recovery-test.yaml",
    }
    stable.update(name for name in current if name.startswith("migrations/"))
    previous = installed.get("files", {})
    if (
        not stable <= set(current)
        or any(previous.get(name) != current[name] for name in stable)
        or {name for name in previous if name.startswith("migrations/")}
        != {name for name in current if name.startswith("migrations/")}
    ):
        raise RuntimeError("M2 continuation prerequisite schema, compose or lock bytes changed")
    source = Path(owned["private_directory"])
    if (
        source.is_symlink()
        or not source.is_dir()
        or not source.name.startswith("gridcrew-m2-verify-")
        or source.stat().st_mode & 0o077
        or commands[0]["private_log_name"] != "quality.log"
    ):
        raise RuntimeError("M2 continuation original source media differs")
    log = source / "quality.log"
    if (
        log.is_symlink()
        or not log.is_file()
        or hashlib.sha256(log.read_bytes()).hexdigest() != commands[0]["private_log_sha256"]
    ):
        raise RuntimeError("M2 original quality receipt differs from its actual log")
    return owned, before


def prerequisite_resources(before: Mapping[str, Any], stack: SourceStack) -> dict[str, Any]:
    after = docker_resource_inventory()
    services = owned_service_ids(stack.project)
    owned_containers = set(services.values())
    for kind, original in before.items():
        if any(after[kind].get(identifier) != row for identifier, row in original.items()):
            raise RuntimeError("M2 continuation found changed preexisting resources")
        extra = set(after[kind]) - set(original)
        if kind == "containers":
            expected = owned_containers
        elif kind == "volumes":
            expected = {f"{stack.project}_gridcrew-postgres", f"{stack.project}_gridcrew-seaweedfs"}
        else:
            expected = {
                identifier
                for identifier, row in after[kind].items()
                if row.get("project") == stack.project and row.get("name") == f"{stack.project}-net"
            }
            if len(expected) != 1:
                raise RuntimeError("M2 continuation network inventory differs")
        if extra != expected:
            raise RuntimeError("M2 continuation has unexpected extra resources")
        if kind != "containers" and any(
            after[kind][key].get("project") != stack.project for key in extra
        ):
            raise RuntimeError("M2 continuation volume/network ownership differs")
    return {kind: len(items) for kind, items in after.items()}


async def empty_business_state(stack: SourceStack) -> dict[str, Any]:
    configured = stack.configured
    engine = create_async_engine(
        URL.create(
            "postgresql+asyncpg",
            host="127.0.0.1",
            port=int(configured["GRIDCREW_POSTGRES_PORT"]),
            database="gridcrew",
            username="gridcrew",
            password=configured["GRIDCREW_POSTGRES_PASSWORD"],
        ),
        connect_args={"timeout": 15, "command_timeout": 15},
    )
    try:
        async with engine.begin() as connection:
            await connection.execute(text("SET TRANSACTION READ ONLY"))
            result = await connection.execute(
                text(
                    "SELECT tablename FROM pg_tables WHERE schemaname='public' "
                    "AND tablename<>'alembic_version' ORDER BY tablename"
                )
            )
            tables = list(result.scalars())
            if not tables:
                raise RuntimeError("M2 continuation requires a migrated prerequisite database")
            for name in tables:
                query = select(exists().select_from(table(name, schema="public")))
                if await connection.scalar(query):
                    raise RuntimeError("M2 continuation refuses any existing business facts")
    finally:
        await engine.dispose()
    client = await Client.connect(
        f"127.0.0.1:{configured['GRIDCREW_M2_DR_TEMPORAL_PORT']}",
        namespace=configured["GRIDCREW_TEMPORAL_NAMESPACE"],
    )
    async for _ in client.list_workflows(page_size=1):
        raise RuntimeError("M2 continuation refuses existing Workflow histories")
    async for _ in await client.list_schedules(page_size=1):
        raise RuntimeError("M2 continuation refuses existing Schedules")
    return {"empty_business_tables": len(tables), "workflows": 0, "schedules": 0, "read_only": True}


def resume_attempt(
    directory: Path, root: Path, media: Path
) -> tuple[SourceStack, dict[str, Any], dict[str, Any]]:
    owned, before = original_attempt(directory, root)
    stack = SourceStack.resume_prerequisites(Path(owned["private_directory"]))
    if stack.project != owned["project"]:
        raise RuntimeError("M2 continuation source project differs from original attempt")
    counts = prerequisite_resources(before, stack)
    require_free_ports(
        [
            8000,
            5173,
            int(stack.configured["GRIDCREW_M2_DR_TEMPORAL_UI_PORT"]),
            *(int(stack.configured[key]) for key in OBSERVABILITY_PORTS),
        ]
    )
    empty = asyncio.run(asyncio.wait_for(empty_business_state(stack), timeout=45))
    if (
        media.is_symlink()
        or not media.is_dir()
        or media.stat().st_mode & 0o077
        or any(media.iterdir())
    ):
        raise RuntimeError("M2 continuation requires a new empty private log directory")
    stack.directory = media
    receipt = {
        "original_attempt": str(directory.resolve()),
        "owned_project": stack.project,
        "source_environment_unchanged": True,
        "original_before_counts": {k: len(v) for k, v in before.items()},
        "counts_before_continuation": counts,
        **empty,
        "original_failure_reused_as_pass": False,
    }
    return stack, before, receipt
