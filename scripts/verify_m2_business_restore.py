"""Owned four-state business recovery; not S7 final verify-m2 or S8.

Keep every new source/target and private cut on success/failure. No production
credentials, preserved project changes, cleanup, execution-state rewrites or
automatic Schedule enablement.
"""

from __future__ import annotations

import argparse
import asyncio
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
    _port,
)
from scripts.verification_support import load_env_file, merged_environment  # noqa: E402
from scripts.verify_m2_persistence_restore import (  # noqa: E402
    compose,
    empty_owned_workspace,
    values,
    write_environment,
)


def prepared_workspace(directory: Path) -> tuple[dict[str, str], dict[str, str]]:
    directory = directory.resolve()
    if (
        not directory.name.startswith("gridcrew-m2-s6-dr-business-")
        or directory.stat().st_mode & 0o077
    ):
        raise RuntimeError("prepared business workspace must be an owned private directory")
    for name in ("source.env", "target.env"):
        if (directory / name).stat().st_mode & 0o077:
            raise RuntimeError("prepared business environment file is not private")
    if any(
        (directory / name).exists()
        for name in (
            "accepted-business-tasks.json",
            "started-business-tasks.json",
            "four-state-business-tasks.json",
            "original-business-references.json",
            "business-backup",
            "business-cut-index.json",
        )
    ):
        raise RuntimeError("prepared mode refuses a previous business attempt or cut")
    source = load_env_file(directory / "source.env")
    target = load_env_file(directory / "target.env")
    project = source["GRIDCREW_COMPOSE_PROJECT_NAME"]
    if (
        not PROJECT_PATTERN.fullmatch(project)
        or not project.endswith("-source")
        or target["GRIDCREW_COMPOSE_PROJECT_NAME"] != project.removesuffix("-source") + "-restore"
        or source["GRIDCREW_OIDC_ISSUER"] != target["GRIDCREW_OIDC_ISSUER"]
        or "GRIDCREW_M2_DR_EXPLICIT_SUBNET" in source
    ):
        raise RuntimeError("prepared business source/target ownership or issuer differs")
    if _docker(
        [
            "ps",
            "-aq",
            "--filter",
            f"label=com.docker.compose.project={target['GRIDCREW_COMPOSE_PROJECT_NAME']}",
        ]
    ).strip():
        raise RuntimeError("prepared business mode requires no target containers")
    owned = _containers(project)
    initializers = {"temporal-schema", "keycloak-init", "temporal-namespace"}
    ports = {
        "postgres": ("5432/tcp", "GRIDCREW_POSTGRES_PORT"),
        "seaweedfs": ("8333/tcp", "GRIDCREW_S3_PORT"),
        "keycloak": ("8080/tcp", "GRIDCREW_M2_DR_KEYCLOAK_PORT"),
        "temporal": ("7233/tcp", "GRIDCREW_M2_DR_TEMPORAL_PORT"),
    }
    if set(owned) != initializers | set(ports):
        raise RuntimeError("prepared business source service inventory differs")
    for name, (port, key) in ports.items():
        item = owned[name]
        if (
            not item["state"]["Running"]
            or item["state"]["Paused"]
            or item["state"]["Health"]["Status"] != "healthy"
            or item["restart_count"]
            or _port(item, port) != int(source[key])
        ):
            raise RuntimeError("prepared business source health, restart or loopback port differs")
    for name in initializers:
        if owned[name]["state"]["Running"] or owned[name]["state"]["ExitCode"]:
            raise RuntimeError("prepared business initializer did not finish successfully")
    url = (
        "postgresql+asyncpg://gridcrew_migrator:"
        + source["GRIDCREW_MIGRATION_POSTGRES_PASSWORD"]
        + "@127.0.0.1:"
        + source["GRIDCREW_POSTGRES_PORT"]
        + "/gridcrew"
    )
    if not asyncio.run(_empty_database(url)):
        raise RuntimeError("prepared business source already has schema or business facts")
    return source, target


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--result-file", type=Path, help="private machine result destination")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--new-workspace", type=Path, help="parent-allocated empty private directory"
    )
    modes.add_argument(
        "--prepared-workspace",
        type=Path,
        help="reuse only pristine healthy business prerequisites; never reinitialize source",
    )
    args = parser.parse_args()
    if args.prepared_workspace:
        directory = args.prepared_workspace.resolve()
        source, target = prepared_workspace(directory)
    else:
        directory = (
            empty_owned_workspace(args.new_workspace, "gridcrew-m2-s6-dr-business-")
            if args.new_workspace
            else Path(tempfile.mkdtemp(prefix="gridcrew-m2-s6-dr-business-"))
        )
        source, target = fresh_workspace(directory)
    source_path, target_path = directory / "source.env", directory / "target.env"
    print(
        f"Owned business restore: {source['GRIDCREW_COMPOSE_PROJECT_NAME']} / "
        f"{target['GRIDCREW_COMPOSE_PROJECT_NAME']}; private media {directory}",
        flush=True,
    )
    try:
        if not args.prepared_workspace:
            initialize_source(source_path, source)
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
        compose(target_path, target, "create", "temporal", "keycloak")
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
                "--tb=short",
                "--show-capture=no",
                "-rP",
                "-x",
                "tests/integration/test_m2_business_restore.py",
                "--basetemp",
                str(directory / "pytest"),
            ],
            cwd=ROOT,
            env=merged_environment(
                {
                    "GRIDCREW_M2_DR_SOURCE_ENV": str(source_path),
                    "GRIDCREW_M2_DR_TARGET_ENV": str(target_path),
                    "GRIDCREW_M2_DR_PRIVATE_DIRECTORY": str(directory),
                }
            ),
            check=False,
        )
        return completed.returncode
    except Exception as error:
        print(
            f"Owned business restore failed ({type(error).__name__}); "
            "private media and exact resources retained",
            file=sys.stderr,
        )
        return 1


def fresh_workspace(directory: Path) -> tuple[dict[str, str], dict[str, str]]:
    identifier = uuid4().hex[:12]
    source = values(f"gridcrew-m2-s6-dr-{identifier}-source")
    target = values(f"gridcrew-m2-s6-dr-{identifier}-restore")
    for key in source:
        if key.startswith("GRIDCREW_KEYCLOAK_") and not key.endswith("POSTGRES_PASSWORD"):
            target[key] = source[key]
    target["GRIDCREW_OIDC_CLIENT_SECRET"] = source["GRIDCREW_OIDC_CLIENT_SECRET"]
    # Keep the public issuer stable. The target identity service is only created,
    # never started while the source owns this listener. After source stop the
    # target takes it over, without changing restored external identity facts.
    target["GRIDCREW_M2_DR_KEYCLOAK_PORT"] = source["GRIDCREW_M2_DR_KEYCLOAK_PORT"]
    for key in (
        "GRIDCREW_OIDC_ISSUER",
        "GRIDCREW_OIDC_AUTHORIZATION_ENDPOINT",
        "GRIDCREW_OIDC_END_SESSION_ENDPOINT",
    ):
        target[key] = source[key]
    source_path, target_path = directory / "source.env", directory / "target.env"
    write_environment(source_path, source)
    write_environment(target_path, target)
    return source, target


def initialize_source(source_path: Path, source: dict[str, str]) -> None:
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
    source_containers = _containers(source["GRIDCREW_COMPOSE_PROJECT_NAME"])
    for name in ("temporal", "keycloak"):
        if source_containers[name]["restart_count"] != 0:
            raise RuntimeError("owned source restarted during prerequisite startup")
    compose(source_path, source, "up", "-d", "--no-deps", "keycloak-init", "temporal-namespace")
    for name in ("keycloak-init", "temporal-namespace"):
        item = _containers(source["GRIDCREW_COMPOSE_PROJECT_NAME"])[name]
        if _docker(["wait", item["id"]]).strip() != "0":
            raise RuntimeError("owned business source initializer failed")


if __name__ == "__main__":
    raise SystemExit(main())
