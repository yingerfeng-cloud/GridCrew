"""Review or execute the isolated PostgreSQL portion of M3; not full M3 acceptance.

Default review is offline. Execution requires --execute and the user's resumption of
the paused Docker verification. No model credentials, frontend or application stack.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import time
import traceback
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]
from dotenv import dotenv_values

from scripts.m2_verification_results import pytest_result
from scripts.m3_database_support import (
    CONTAINER_FORMAT,
    DATABASE_MODULES,
    EMPTY_UPGRADE,
    IMAGE_FORMAT,
    PASSWORDS,
    ROOT,
    controlled_environment,
    local_docker_command,
    locked_image,
    migration_head,
    names,
    read_private,
    require_database_url,
    require_owned_container,
    source_fingerprint,
    write_private,
)
from scripts.prepare_m3_database_validation import compose_document, initialization


@dataclass(frozen=True)
class ExecutionPack:
    directory: Path
    plan: dict[str, Any]
    url: str = field(repr=False)
    runtime_url: str = field(repr=False)


def load_pack(path: Path, root: Path = ROOT) -> ExecutionPack:
    directory = path.absolute().parent
    info = directory.stat()
    if stat.S_IMODE(info.st_mode) != 0o700 or info.st_uid != os.getuid():
        raise ValueError("database execution directory requires owned 0700 permissions")
    plan = json.loads(read_private(path))
    owned = names(plan["run"])
    if (
        plan.get("schema_version") != 1
        or plan.get("status") != "prepared_not_run"
        or any(plan.get(key) != value for key, value in owned.items())
        or plan.get("root") != str(root.resolve())
        or type(plan.get("port")) is not int
        or not 20000 <= plan["port"] <= 59999
        or plan.get("migration_head") != migration_head(root)
        or plan.get("image") != locked_image(root)
        or plan.get("source_sha256") != source_fingerprint(root)
        or plan.get("database_modules") != list(DATABASE_MODULES)
        or plan.get("empty_upgrade_case") != EMPTY_UPGRADE
        or plan.get("model_keys_loaded") is not False
        or plan.get("model_calls_enabled") is not False
        or plan.get("frontend_started") is not False
        or plan.get("requires_user_resume") is not True
    ):
        raise ValueError("database plan scope or source has changed; prepare a new plan")
    compose = read_private(directory / "compose.database.yaml")
    sql = read_private(directory / "002-m3-database.sql")
    if (
        hashlib.sha256(compose.encode()).hexdigest() != plan["compose_sha256"]
        or hashlib.sha256(sql.encode()).hexdigest() != plan["initialization_sha256"]
        or yaml.safe_load(compose) != compose_document(root, plan["run"], plan["port"])
        or sql != initialization(plan["run"])
    ):
        raise ValueError("database plan must contain only its exact owned PostgreSQL resources")
    values = dotenv_values(
        stream=io.StringIO(read_private(directory / "private.env")), interpolate=False
    )
    if (
        set(values) != set(PASSWORDS)
        or any(re.fullmatch(r"[0-9a-f]{48}", value or "") is None for value in values.values())
        or len(set(values.values())) != len(PASSWORDS)
    ):
        raise ValueError("database plan requires fresh dedicated development passwords")
    host = dotenv_values(
        stream=io.StringIO(read_private(directory / "host.env")), interpolate=False
    )
    url = (
        "postgresql+asyncpg://gridcrew_migrator:"
        + str(values["GRIDCREW_MIGRATION_POSTGRES_PASSWORD"])
        + f"@127.0.0.1:{plan['port']}/{plan['database']}"
    )
    if host != {"GRIDCREW_M3_S1_TEST_DATABASE_URL": url}:
        raise ValueError("host configuration does not match the exact owned database")
    require_database_url(url, plan["run"])
    runtime_url = (
        "postgresql+asyncpg://gridcrew:"
        + str(values["GRIDCREW_POSTGRES_PASSWORD"])
        + f"@127.0.0.1:{plan['port']}/{plan['database']}"
    )
    return ExecutionPack(directory, plan, url, runtime_url)


class Docker:
    def __init__(self, command: list[str], directory: Path) -> None:
        self.command = command
        self.directory = directory
        self.environment = controlled_environment(os.environ)
        self.sequence = 0

    def call(
        self, arguments: list[str], *, timeout: int = 30, input_text: str | None = None
    ) -> str:
        self.sequence += 1
        log = self.directory / f"docker-{self.sequence:03}.log"
        started_at, started = datetime.now(UTC).isoformat(), time.monotonic()
        descriptor = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            result = subprocess.run(
                [*self.command, *arguments],
                env=self.environment,
                stdout=stream,
                stderr=subprocess.STDOUT,
                input=input_text,
                text=True,
                timeout=timeout,
                check=False,
            )
        write_private(
            self.directory / f"docker-{self.sequence:03}-status.json",
            json.dumps(
                {
                    "command": [*self.command, *arguments],
                    "exit": result.returncode,
                    "started_at": started_at,
                    "duration_seconds": time.monotonic() - started,
                    "stdin_present": input_text is not None,
                },
                indent=2,
            )
            + "\n",
        )
        if result.returncode:
            raise RuntimeError("Docker operation failed; inspect the private execution log")
        return read_private(log)

    def rows(self, arguments: list[str]) -> list[dict[str, Any]]:
        return [json.loads(row) for row in self.call(arguments).splitlines() if row.strip()]

    def inventory(self) -> dict[str, dict[str, Any]]:
        result: dict[str, dict[str, Any]] = {}
        for kind, listing, template in (
            (
                "containers",
                ["ps", "-aq"],
                '{"id":{{json .Id}},"name":{{json .Name}},"image":{{json .Image}},'
                '"running":{{json .State.Running}},"paused":{{json .State.Paused}},'
                '"started":{{json .State.StartedAt}},"restarts":{{json .RestartCount}},'
                '"project":{{json (index .Config.Labels "com.docker.compose.project")}}}',
            ),
            (
                "volumes",
                ["volume", "ls", "-q"],
                '{"name":{{json .Name}},"driver":{{json .Driver}},"labels":{{json .Labels}}}',
            ),
            (
                "networks",
                ["network", "ls", "-q", "--no-trunc"],
                '{"id":{{json .Id}},"name":{{json .Name}},"driver":{{json .Driver}},'
                '"labels":{{json .Labels}},"subnets":{{json .IPAM.Config}},'
                '"containers":{{json .Containers}}}',
            ),
        ):
            identifiers = self.call(listing).split()
            rows: list[dict[str, Any]] = []
            if identifiers:
                prefix = [] if kind == "containers" else [kind[:-1]]
                rows = self.rows([*prefix, "inspect", "--format", template, *identifiers])
            result[kind] = {row.get("id", row["name"]): row for row in rows}
            if len(result[kind]) != len(rows):
                raise RuntimeError("Docker inventory contains duplicate resource identities")
        return result


def verify_inventory(
    before: dict[str, dict[str, Any]],
    after: dict[str, dict[str, Any]],
    plan: dict[str, Any],
    *,
    cleaned: bool = False,
) -> None:
    if set(before) != {"containers", "volumes", "networks"} or set(after) != set(before):
        raise RuntimeError("complete before/after Docker inventories are required")
    for kind, original in before.items():
        if any(after[kind].get(identifier) != value for identifier, value in original.items()):
            raise RuntimeError("preexisting Docker resource changed; stop and retain this run")
        additions = {key: value for key, value in after[kind].items() if key not in original}
        expected = "/" + plan["container"] if kind == "containers" else plan[kind[:-1]]
        if len(additions) > (0 if cleaned else 1) or any(
            value["name"] != expected for value in additions.values()
        ):
            raise RuntimeError("unattributed Docker resources appeared; stop and retain this run")


def require_absent(before: dict[str, dict[str, Any]], plan: dict[str, Any]) -> None:
    reserved = {plan["container"], plan["network"], plan["volume"]}
    for kind in before.values():
        for row in kind.values():
            labels = row.get("labels") or {}
            if (
                row["name"].lstrip("/") in reserved
                or row.get("project") == plan["project"]
                or labels.get("com.docker.compose.project") == plan["project"]
            ):
                raise RuntimeError("dedicated database resources already exist; prepare a new plan")


def owned_resources(docker: Docker, plan: dict[str, Any]) -> dict[str, str]:
    inspected = docker.rows(["inspect", "--format", CONTAINER_FORMAT, plan["container"]])[0]
    image = docker.rows(["image", "inspect", "--format", IMAGE_FORMAT, plan["image"]])[0]
    require_owned_container(
        inspected,
        image,
        run=plan["run"],
        container_id=inspected["id"],
        port=plan["port"],
        reference=plan["image"],
    )
    if set(inspected["networks"]) != {plan["network"]}:
        raise RuntimeError("database container is attached to an unexpected network")
    volumes = [row for row in inspected["mounts"] if row["Type"] == "volume"]
    if len(volumes) != 1 or volumes[0]["Name"] != plan["volume"]:
        raise RuntimeError("database container does not have its exact dedicated volume")
    result = {"container": inspected["id"], "volume": plan["volume"]}
    for kind in ("volume", "network"):
        template = '{"name":{{json .Name}},"labels":{{json .Labels}}'
        template += ',"id":{{json .Id}}}' if kind == "network" else "}"
        row = docker.rows([kind, "inspect", "--format", template, plan[kind]])[0]
        labels = row.get("labels") or {}
        if (
            row["name"] != plan[kind]
            or labels.get("com.docker.compose.project") != plan["project"]
            or labels.get("gridcrew.m3.database.run") != plan["run"]
        ):
            raise RuntimeError("resource cleanup ownership is not proven")
        if kind == "network":
            if inspected["networks"][plan["network"]]["NetworkID"] != row["id"]:
                raise RuntimeError("database native network identity does not match")
            result["network"] = row["id"]
    return result


def run_check(directory: Path, label: str, command: list[str], environment: dict[str, str]) -> None:
    descriptor = os.open(directory / (label + ".log"), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    print("Running " + label, flush=True)
    started_at, started = datetime.now(UTC).isoformat(), time.monotonic()
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        result = subprocess.run(
            command,
            cwd=ROOT,
            env=environment,
            stdout=stream,
            stderr=subprocess.STDOUT,
            timeout=1800,
            check=False,
        )
    write_private(
        directory / (label + "-status.json"),
        json.dumps(
            {
                "command": command,
                "exit": result.returncode,
                "started_at": started_at,
                "duration_seconds": time.monotonic() - started,
            },
            indent=2,
        )
        + "\n",
    )
    if result.returncode:
        raise RuntimeError(label + " failed; inspect its private log; resources retained")


def cleanup_owned(
    docker: Docker,
    before: dict[str, dict[str, Any]],
    plan: dict[str, Any],
    resources: dict[str, str],
) -> None:
    if owned_resources(docker, plan) != resources:
        raise RuntimeError("owned Docker identities changed before cleanup")
    operations = (
        ["container", "stop", "--time", "15", resources["container"]],
        ["container", "rm", resources["container"]],
        ["network", "rm", resources["network"]],
        ["volume", "rm", resources["volume"]],
    )
    for index, arguments in enumerate(operations):
        verify_inventory(before, docker.inventory(), plan)
        docker.call(arguments)
        verify_inventory(before, docker.inventory(), plan, cleaned=index == len(operations) - 1)


def execute(pack: ExecutionPack) -> dict[str, Any]:
    # Called only by the explicit execution branch. Never retry a prior run.
    plan = pack.plan
    directory = pack.directory / "execution"
    directory.mkdir(mode=0o700)
    status: dict[str, Any] = {"status": "started", "scope": "postgresql_only", "run": plan["run"]}
    write_private(directory / "started.json", json.dumps(status) + "\n")
    docker: Docker | None = None
    before: dict[str, dict[str, Any]] | None = None
    try:
        binary = shutil.which("docker")
        if binary is None:
            raise RuntimeError("Docker executable is unavailable")
        docker = Docker(local_docker_command(binary), directory)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", plan["port"]))
        before = docker.inventory()
        write_private(directory / "resources-before.json", json.dumps(before, indent=2) + "\n")
        require_absent(before, plan)
        docker.call(
            [
                "compose",
                "--env-file",
                str(pack.directory / "private.env"),
                "--project-name",
                plan["project"],
                "-f",
                str(pack.directory / "compose.database.yaml"),
                "up",
                "-d",
                "--wait",
                "--wait-timeout",
                "120",
                "postgres",
            ],
            timeout=180,
        )
        verify_inventory(before, docker.inventory(), plan)
        resources = owned_resources(docker, plan)
        write_private(directory / "owned-resources.json", json.dumps(resources, indent=2) + "\n")
        # Feed reviewed SQL over stdin; host 0600 inputs stay outside container mounts.
        docker.call(
            [
                "exec",
                "--user",
                "postgres",
                "-i",
                resources["container"],
                "psql",
                "-v",
                "ON_ERROR_STOP=1",
                "--username",
                "postgres",
                "--dbname",
                "postgres",
            ],
            input_text=initialization(plan["run"]),
        )
        verify_inventory(before, docker.inventory(), plan)
        environment = controlled_environment(os.environ)
        environment.update(
            PYTHONPATH=str(ROOT),
            PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
            GRIDCREW_DATABASE_URL=pack.url,
            GRIDCREW_M3_S1_TEST_DATABASE_URL=pack.url,
            GRIDCREW_M3_S1_TEST_RUNTIME_DATABASE_URL=pack.runtime_url,
            GRIDCREW_M3_S1_TEST_RUN_ID=plan["run"],
            GRIDCREW_M3_S1_TEST_CONTAINER_ID=resources["container"],
            GRIDCREW_M3_DATABASE_DOCKER_ENDPOINT=docker.command[-1],
            GRIDCREW_M3_CALLS_ENABLED="false",
        )
        python = str(ROOT / ".venv/bin/python")
        for label, arguments in (
            (
                "migrate-empty",
                [
                    "-m",
                    "alembic",
                    "-c",
                    "migrations/alembic.ini",
                    "upgrade",
                    plan["migration_head"],
                ],
            ),
            ("schema-check", ["-m", "alembic", "-c", "migrations/alembic.ini", "check"]),
        ):
            run_check(directory, label, [python, *arguments], environment)
            verify_inventory(before, docker.inventory(), plan)
        summaries = []
        for label, selection, required in (
            ("empty-and-m2-upgrade", [EMPTY_UPGRADE], [EMPTY_UPGRADE.split("::")[0]]),
            (
                "m3-database-integration",
                [*DATABASE_MODULES, "--deselect=" + EMPTY_UPGRADE],
                list(DATABASE_MODULES),
            ),
        ):
            result_file = directory / (label + ".json")
            run_check(
                directory,
                label,
                [
                    python,
                    "-m",
                    "pytest",
                    "-q",
                    "-p",
                    "pytest_asyncio.plugin",
                    "-p",
                    "scripts.pytest_no_skip",
                    "-p",
                    "scripts.pytest_m2_results",
                    "--m2-result-file",
                    str(result_file),
                    *selection,
                ],
                environment,
            )
            summaries.append(pytest_result(result_file, required))
            verify_inventory(before, docker.inventory(), plan)
        # A changed source while testing invalidates cleanup approval as well as the result.
        load_pack(pack.directory / "plan.json")
        cleanup_owned(docker, before, plan, resources)
        after = docker.inventory()
        write_private(directory / "resources-after.json", json.dumps(after, indent=2) + "\n")
        verify_inventory(before, after, plan, cleaned=True)
        status.update(status="passed", results=summaries, owned_resources_cleaned=True)
    except Exception:
        status.update(status="failed", automatic_retry=False, resources_may_be_retained=True)
        write_private(directory / "failure.txt", traceback.format_exc())
        if docker is not None and before is not None:
            try:
                observed = docker.inventory()
                write_private(
                    directory / "resources-at-failure.json", json.dumps(observed, indent=2) + "\n"
                )
                verify_inventory(before, observed, plan)
                status["preexisting_resources_unchanged_at_failure"] = True
            except Exception:
                status["preexisting_resources_unchanged_at_failure"] = False
        raise
    finally:
        write_private(directory / "result.json", json.dumps(status, indent=2) + "\n")
    return status


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument(
        "--execute", action="store_true", help="only after user resumes Docker verification"
    )
    arguments = parser.parse_args()
    try:
        pack = load_pack(arguments.plan)
        if arguments.execute:
            execute(pack)
            print("PostgreSQL-only gate passed. Full M3 acceptance remains separate.")
        else:
            print("Plan validated offline; Docker was not contacted.")
            print(
                f"Target migration: {pack.plan['migration_head']}; "
                f"database modules: {len(DATABASE_MODULES)}"
            )
            print("Execution is pending the user's resumption of Docker verification.")
    except Exception:
        print(
            "M3 database gate stopped. Review the private plan or execution logs.", file=sys.stderr
        )
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
