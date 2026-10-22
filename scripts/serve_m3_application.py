"""Review offline, observe original infrastructure, or explicitly exec one foreground API."""

from __future__ import annotations

import argparse
import asyncio
import fcntl
import json
import os
import shutil
import stat
import traceback
from pathlib import Path
from socket import socket as socket
from typing import Any
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from scripts.m3_application_support import (
    ApplicationPack,
    application_environment,
    load_application,
)
from scripts.m3_database_support import local_docker_command, write_private
from scripts.m3_runtime_identity import inspect_initialization
from scripts.m3_runtime_resources import owned_resources
from scripts.manage_m3_runtime import service_subject_from_log
from scripts.verify_m3_database import Docker


async def inspect_application_database(pack: ApplicationPack, subject: str) -> dict[str, Any]:
    engine = create_async_engine(
        pack.infrastructure.host["GRIDCREW_MIGRATION_DATABASE_URL"],
        connect_args={"server_settings": {"default_transaction_read_only": "on"}},
    )
    try:
        async with engine.connect() as connection:
            if await connection.scalar(text("SHOW transaction_read_only")) != "on":
                raise RuntimeError("schema inspection must use a read-only connection")
            heads = (
                (await connection.execute(text("SELECT version_num FROM alembic_version")))
                .scalars()
                .all()
            )
            if heads != [pack.plan["application_migration_head"]]:
                raise RuntimeError("actual database schema does not match the reviewed application")
    finally:
        await engine.dispose()
    return await inspect_initialization(pack.infrastructure, subject)


def observe(pack: ApplicationPack) -> dict[str, Any]:
    directory = pack.directory / ("observation-" + str(uuid4()))
    directory.mkdir(mode=0o700)
    result: dict[str, Any] = {
        "status": "failed",
        "model_calls": 0,
        "service_writes_performed": False,
    }
    try:
        binary = shutil.which("docker")
        if binary is None:
            raise RuntimeError("Docker executable is unavailable")
        docker = Docker(local_docker_command(binary, pack.plan["docker_endpoint"]), directory)
        before = docker.inventory()
        actual = owned_resources(docker, pack.infrastructure, ready=True)
        if actual != pack.resources:
            raise RuntimeError("original native infrastructure identities changed")
        raw = docker.call(["logs", "--tail", "200", actual["containers"]["keycloak-init"]["id"]])
        subject = service_subject_from_log(raw)
        identity = asyncio.run(inspect_application_database(pack, subject))
        if (
            identity.get("status") != "initialized"
            or identity.get("current_initial_scope_available") is not True
        ):
            raise RuntimeError("original initialized identity scope is not currently available")
        if (
            owned_resources(docker, pack.infrastructure, ready=True) != actual
            or docker.inventory() != before
        ):
            raise RuntimeError("resources changed during read-only application observation")
        load_application(pack.directory / "plan.json")
        result.update(status="observed", original_resources=actual, original_identity=identity)
    except Exception as error:
        result["error_type"] = type(error).__name__
        write_private(directory / "failure.txt", traceback.format_exc())
        raise
    finally:
        write_private(directory / "result.json", json.dumps(result, indent=2) + "\n")
    return result


def serve(pack: ApplicationPack) -> None:
    descriptor = os.open(
        pack.directory / "api-process.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600
    )
    try:
        info = os.fstat(descriptor)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise ValueError("the API process lock must be one owned regular private file")
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError(
                "an actual API process holds this application's kernel lock"
            ) from None
        observe(pack)
        with socket() as listener:
            listener.bind(("127.0.0.1", pack.infrastructure.plan["ports"]["api"]))
        load_application(pack.directory / "plan.json")
        environment = application_environment(pack)
        # Exec keeps the actual terminal session/PID, without a guessed daemon or PID file.
        # The new interpreter retains this kernel lock until the API process terminates.
        os.set_inheritable(descriptor, True)
        command = pack.plan["command"]
        os.execve(command[0], command, environment)  # noqa: S606 - exact source-validated argv, foreground exec.
    finally:
        os.close(descriptor)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--inspect-infrastructure", action="store_true")
    mode.add_argument("--serve", action="store_true")
    args = parser.parse_args()
    try:
        pack = load_application(args.plan)
        if args.serve:
            serve(pack)
        elif args.inspect_infrastructure:
            observe(pack)
            print("Original infrastructure and initial identity observed; no API or model started.")
        else:
            print(
                "Application plan validated offline; no Docker, database, API or model contacted."
            )
    except Exception as error:
        print(f"M3 API preparation stopped ({type(error).__name__}); inspect private observations.")
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
