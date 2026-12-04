"""Partial S6 gate: real four-store persistence/ACL/native History recovery.

Not the four-state business recovery gate or S7 verify-m2. All new source/target
resources, dumps and failed attempts are retained; unrelated resources untouched.
"""

from __future__ import annotations

import argparse
import asyncio
import ipaddress
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
if __package__ in {None, ""}:
    sys.path.insert(0, str(ROOT))

from scripts.m2_backup_restore import (  # noqa: E402
    PROJECT_PATTERN,
    _containers,
    _docker,
    _empty_database,
)
from scripts.verification_support import load_env_file, merged_environment  # noqa: E402


def _port() -> str:
    with socket.socket() as connection:
        connection.bind(("127.0.0.1", 0))
        return str(connection.getsockname()[1])


def values(project: str) -> dict[str, str]:
    result = load_env_file(ROOT / ".env.example")
    for key in (
        "POSTGRES_ADMIN_PASSWORD",
        "POSTGRES_PASSWORD",
        "MIGRATION_POSTGRES_PASSWORD",
        "TEMPORAL_POSTGRES_PASSWORD",
        "KEYCLOAK_POSTGRES_PASSWORD",
        "S3_ACCESS_KEY",
        "S3_SECRET_KEY",
        "OIDC_CLIENT_SECRET",
        "KEYCLOAK_SERVICE_CLIENT_SECRET",
        "KEYCLOAK_DENIED_SERVICE_CLIENT_SECRET",
        "KEYCLOAK_ADMIN_PASSWORD",
        "KEYCLOAK_LOCAL_ADMIN_PASSWORD",
        "KEYCLOAK_LOCAL_MEMBER_PASSWORD",
    ):
        result[f"GRIDCREW_{key}"] = secrets.token_urlsafe(40)
    result.update(
        {
            "GRIDCREW_ENV": "test",
            "GRIDCREW_COMPOSE_PROJECT_NAME": project,
            "GRIDCREW_COMPOSE_NETWORK_NAME": f"{project}-net",
            "GRIDCREW_TEMPORAL_NAMESPACE": "default",
            "GRIDCREW_S3_BUCKET": f"{project}-bucket",
        }
    )
    for key in (
        "POSTGRES_PORT",
        "S3_PORT",
        "SEAWEED_MASTER_PORT",
        "M2_DR_TEMPORAL_PORT",
        "M2_DR_KEYCLOAK_PORT",
        "M2_DR_API_PORT",
        "M2_DR_WEB_PORT",
        "M2_DR_TEMPORAL_UI_PORT",
    ):
        result[f"GRIDCREW_{key}"] = _port()
    result["GRIDCREW_DATABASE_URL"] = (
        "postgresql+asyncpg://gridcrew:"
        + result["GRIDCREW_POSTGRES_PASSWORD"]
        + "@postgres:5432/gridcrew"
    )
    result["GRIDCREW_MIGRATION_DATABASE_URL"] = (
        "postgresql+asyncpg://gridcrew_migrator:"
        + result["GRIDCREW_MIGRATION_POSTGRES_PASSWORD"]
        + "@postgres:5432/gridcrew"
    )
    issuer = f"http://127.0.0.1:{result['GRIDCREW_M2_DR_KEYCLOAK_PORT']}/realms/gridcrew-local"
    result["GRIDCREW_OIDC_ISSUER"] = issuer
    result["GRIDCREW_OIDC_AUTHORIZATION_ENDPOINT"] = issuer + "/protocol/openid-connect/auth"
    result["GRIDCREW_OIDC_END_SESSION_ENDPOINT"] = issuer + "/protocol/openid-connect/logout"
    result["GRIDCREW_API_PUBLIC_BASE_URL"] = f"http://127.0.0.1:{result['GRIDCREW_M2_DR_API_PORT']}"
    result["GRIDCREW_WEB_BASE_URL"] = f"http://127.0.0.1:{result['GRIDCREW_M2_DR_WEB_PORT']}"
    if any("change-me" in value for value in result.values()):
        raise RuntimeError("owned environment contains an unresolved placeholder")
    return result


def write_environment(path: Path, configured: dict[str, str]) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w") as stream:
        stream.write("".join(f"{name}={value}\n" for name, value in configured.items()))


def empty_owned_workspace(directory: Path, prefix: str) -> Path:
    """Parent-allocated media, never an arbitrary existing recovery attempt."""
    if (
        directory.is_symlink()
        or not directory.is_dir()
        or not directory.name.startswith(prefix)
        or directory.stat().st_mode & 0o077
        or any(directory.iterdir())
    ):
        raise RuntimeError("new recovery workspace must be an empty owned private directory")
    return directory.resolve()


def host_route_networks(output: str) -> list[ipaddress.IPv4Network]:
    networks: list[ipaddress.IPv4Network] = []
    for line in output.splitlines():
        fields = line.split()
        if not fields or not fields[0][0].isdigit():
            continue
        destination, _, prefix = fields[0].partition("/")
        octets = destination.split(".")
        if len(octets) > 4:
            raise RuntimeError("unexpected IPv4 route destination")
        address = ".".join(octets + ["0"] * (4 - len(octets)))
        network = ipaddress.IPv4Network(f"{address}/{prefix or str(len(octets) * 8)}", strict=False)
        if network.prefixlen:
            networks.append(network)
    return networks


def target_network_arguments(configured: dict[str, str]) -> list[str]:
    value = configured.get("GRIDCREW_M2_DR_EXPLICIT_SUBNET")
    if value is None:
        return []
    project = configured["GRIDCREW_COMPOSE_PROJECT_NAME"]
    name = configured["GRIDCREW_COMPOSE_NETWORK_NAME"]
    subnet = ipaddress.IPv4Network(value, strict=True)
    private_ranges = tuple(
        ipaddress.IPv4Network(item) for item in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
    )
    if (
        not PROJECT_PATTERN.fullmatch(project)
        or not project.endswith("-restore")
        or name != f"{project}-net"
        or not 24 <= subnet.prefixlen <= 28
        or not any(subnet.subnet_of(private) for private in private_ranges)
    ):
        raise RuntimeError("explicit subnet requires a small private owned restore target")
    if sys.platform != "darwin":
        raise RuntimeError("explicit local subnet requires the verified macOS route inventory")
    ids = _docker(["network", "ls", "-q"]).split()
    template = '{"name":{{json .Name}},"labels":{{json .Labels}},"ipam":{{json .IPAM.Config}}}'
    inspected = _docker(["network", "inspect", "--format", template, *ids]) if ids else ""
    for line in inspected.splitlines():
        network = json.loads(line)
        subnets = [ipaddress.ip_network(item["Subnet"]) for item in network["ipam"] or []]
        if network["name"] == name:
            labels = network["labels"] or {}
            if (
                labels.get("com.docker.compose.project") != project
                or labels.get("com.docker.compose.network") != "gridcrew"
                or subnets != [subnet]
            ):
                raise RuntimeError("existing target network ownership or subnet differs")
            continue
        if any(
            isinstance(existing, ipaddress.IPv4Network) and subnet.overlaps(existing)
            for existing in subnets
        ):
            raise RuntimeError("explicit target subnet conflicts with an existing Docker network")
    routes = subprocess.run(
        ["netstat", "-rn", "-f", "inet"],
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    )
    if any(subnet.overlaps(existing) for existing in host_route_networks(routes.stdout)):
        raise RuntimeError("explicit target subnet conflicts with a host route")
    return ["-f", "infra/compose/disaster-recovery-network.yaml"]


def compose(
    path: Path,
    configured: dict[str, str],
    *arguments: str,
    timeout_seconds: int | None = None,
    inherit_gridcrew: bool = True,
) -> None:
    configured = dict(configured)
    # Existing approved mirrors, same locked digest appended by the base Compose.
    allowed = {
        "POSTGRES_IMAGE": {
            "postgres:18.4-bookworm",
            "public.ecr.aws/docker/library/postgres:18.4-bookworm",
        },
        "TEMPORAL_SERVER_IMAGE": {
            "temporalio/server:1.31.2",
            "docker.1ms.run/temporalio/server:1.31.2",
        },
        "TEMPORAL_ADMIN_TOOLS_IMAGE": {
            "temporalio/admin-tools:1.31.2",
            "docker.1ms.run/temporalio/admin-tools:1.31.2",
        },
        "TEMPORAL_UI_IMAGE": {
            "temporalio/ui:2.54.1",
            "docker.m.daocloud.io/temporalio/ui:2.54.1",
        },
    }
    for key, accepted in allowed.items():
        value = os.environ.get(key)
        if value:
            if value not in accepted:
                raise RuntimeError(
                    "persistence gate image override is not an approved locked alias"
                )
            configured[key] = value
    process = subprocess.run(
        [
            "docker",
            "compose",
            "-p",
            configured["GRIDCREW_COMPOSE_PROJECT_NAME"],
            "--env-file",
            str(path),
            "-f",
            "infra/compose/compose.yaml",
            "-f",
            "infra/compose/disaster-recovery-test.yaml",
            *target_network_arguments(configured),
            "--profile",
            "core",
            *arguments,
        ],
        cwd=ROOT,
        env=merged_environment(configured, inherit_gridcrew=inherit_gridcrew),
        capture_output=True,
        check=False,
        timeout=timeout_seconds,
    )
    if process.returncode:
        diagnostic = process.stderr.decode(errors="replace")
        for key, value in configured.items():
            if value and any(
                marker in key for marker in ("PASSWORD", "SECRET", "ACCESS_KEY", "DATABASE_URL")
            ):
                diagnostic = diagnostic.replace(value, "<redacted>")
        print(f"Owned Compose exit {process.returncode}: {diagnostic[-2000:]}", file=sys.stderr)
        raise RuntimeError("owned Compose operation failed; resources preserved")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--result-file", type=Path, help="private machine result destination")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--new-workspace", type=Path, help="parent-allocated empty private directory"
    )
    modes.add_argument(
        "--empty-workspace",
        type=Path,
        help="reuse an owned private workspace only if neither project has any containers",
    )
    modes.add_argument(
        "--prepared-workspace",
        type=Path,
        help="reuse healthy prerequisites before any source GridCrew schema/data "
        "or target container exists",
    )
    args = parser.parse_args()
    if args.empty_workspace and args.prepared_workspace:
        raise RuntimeError("choose one prerequisite reuse mode")
    existing = args.empty_workspace or args.prepared_workspace
    if existing:
        directory = existing.resolve()
        if not directory.name.startswith("gridcrew-m2-s6-dr-") or directory.stat().st_mode & 0o077:
            raise RuntimeError("workspace is not an owned private disaster-recovery directory")
        source_path, target_path = directory / "source.env", directory / "target.env"
        source, target = load_env_file(source_path), load_env_file(target_path)
        for configured in (source, target) if args.empty_workspace else (target,):
            project = configured["GRIDCREW_COMPOSE_PROJECT_NAME"]
            if not PROJECT_PATTERN.fullmatch(project):
                raise RuntimeError("workspace project is outside the owned recovery scope")
            result = subprocess.run(
                ["docker", "ps", "-aq", "--filter", f"label=com.docker.compose.project={project}"],
                capture_output=True,
                check=False,
            )
            if result.returncode or result.stdout.strip():
                raise RuntimeError(
                    "prerequisite reuse requires both original projects to have no containers"
                )
        if args.prepared_workspace:
            owned = _containers(source["GRIDCREW_COMPOSE_PROJECT_NAME"])
            if set(owned) != {
                "postgres",
                "seaweedfs",
                "temporal",
                "keycloak",
                "temporal-schema",
                "keycloak-init",
                "temporal-namespace",
            }:
                raise RuntimeError(
                    "prepared source does not contain exactly the known prerequisite services"
                )
            for name in ("postgres", "seaweedfs", "temporal", "keycloak"):
                state = owned[name]["state"]
                if (
                    not state["Running"]
                    or state["Paused"]
                    or state["Health"]["Status"] != "healthy"
                ):
                    raise RuntimeError("prepared source support service is not healthy")
            for name in ("temporal-schema", "keycloak-init", "temporal-namespace"):
                if owned[name]["state"]["Running"] or owned[name]["state"]["ExitCode"]:
                    raise RuntimeError("prepared source initializer did not finish successfully")
            url = (
                "postgresql+asyncpg://gridcrew_migrator:"
                + source["GRIDCREW_MIGRATION_POSTGRES_PASSWORD"]
                + "@127.0.0.1:"
                + source["GRIDCREW_POSTGRES_PORT"]
                + "/gridcrew"
            )
            if not asyncio.run(_empty_database(url)):
                raise RuntimeError(
                    "prepared prerequisite reuse refuses a source with GridCrew schema/data"
                )
    else:
        directory = (
            empty_owned_workspace(args.new_workspace, "gridcrew-m2-s6-dr-")
            if args.new_workspace
            else Path(tempfile.mkdtemp(prefix="gridcrew-m2-s6-dr-"))
        )
        identifier = uuid4().hex[:12]
        source = values(f"gridcrew-m2-s6-dr-{identifier}-source")
        target = values(f"gridcrew-m2-s6-dr-{identifier}-restore")
        # Restored realm keeps its original client/user credentials, not a new realm.
        for key in source:
            if key.startswith("GRIDCREW_KEYCLOAK_") and not key.endswith("POSTGRES_PASSWORD"):
                target[key] = source[key]
        target["GRIDCREW_OIDC_CLIENT_SECRET"] = source["GRIDCREW_OIDC_CLIENT_SECRET"]
        source_path, target_path = directory / "source.env", directory / "target.env"
        write_environment(source_path, source)
        write_environment(target_path, target)
    print(
        f"Owned persistence gate: {source['GRIDCREW_COMPOSE_PROJECT_NAME']} / "
        f"{target['GRIDCREW_COMPOSE_PROJECT_NAME']}; private media {directory}",
        flush=True,
    )
    try:
        if not args.prepared_workspace:
            compose(
                source_path,
                source,
                "up",
                "-d",
                "--wait",
                "--wait-timeout",
                "180",
                "postgres",
                "seaweedfs",
                "keycloak",
                "temporal",
            )
            compose(
                source_path, source, "up", "-d", "--no-deps", "keycloak-init", "temporal-namespace"
            )
            for name in ("keycloak-init", "temporal-namespace"):
                item = _containers(source["GRIDCREW_COMPOSE_PROJECT_NAME"])[name]
                if _docker(["wait", item["id"]]).strip() != "0":
                    raise RuntimeError("owned source initializer failed")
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
        )
        # create has no --no-deps flag; dependencies are created, never started.
        compose(target_path, target, "create", "temporal", "keycloak")
        environment = merged_environment(
            {
                "GRIDCREW_M2_DR_SOURCE_ENV": str(source_path),
                "GRIDCREW_M2_DR_TARGET_ENV": str(target_path),
                "GRIDCREW_M2_DR_PRIVATE_DIRECTORY": str(directory),
            }
        )
        completed = subprocess.run(
            [
                str(ROOT / ".venv/bin/python"),
                "-m",
                "pytest",
                "-p",
                "scripts.pytest_no_skip",
                "-p",
                "scripts.pytest_m2_results",
                "--m2-result-file",
                str(args.result_file or directory / "pytest-results.json"),
                "-q",
                "-rP",
                "-x",
                "tests/integration/test_m2_persistence_restore.py",
                "--basetemp",
                str(directory / "pytest"),
            ],
            cwd=ROOT,
            env=environment,
            check=False,
        )
        return completed.returncode
    except Exception:
        print(
            "Owned persistence gate failed; private files and exact new resources retained",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    try:
        exit_code = main()
    except Exception as error:
        print(
            f"Owned prerequisite check failed ({type(error).__name__}); "
            "resources preserved; no sensitive traceback printed",
            file=sys.stderr,
        )
        exit_code = 1
    raise SystemExit(exit_code)
