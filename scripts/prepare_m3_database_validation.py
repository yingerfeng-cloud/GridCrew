"""Prepare a fresh private PostgreSQL-only gate; never start Docker or read model keys."""

from __future__ import annotations

import argparse
import hashlib
import json
import secrets
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

from scripts.m3_database_support import (
    DATABASE_MODULES,
    EMPTY_UPGRADE,
    PASSWORDS,
    ROOT,
    locked_image,
    migration_head,
    names,
    source_fingerprint,
    write_private,
)


def compose_document(root: Path, run: str, port: int) -> dict[str, Any]:
    owned = names(run)
    labels = {"gridcrew.m3.database.run": run, "gridcrew.m3.s1.run": run}
    return {
        "name": owned["project"],
        "services": {
            "postgres": {
                "image": locked_image(root),
                "container_name": owned["container"],
                "restart": "no",
                "labels": labels,
                "environment": {
                    "POSTGRES_DB": "postgres",
                    "POSTGRES_USER": "postgres",
                    "POSTGRES_PASSWORD": "${GRIDCREW_POSTGRES_ADMIN_PASSWORD:?required}",
                    **{name: "${" + name + ":?required}" for name in PASSWORDS[1:]},
                },
                "ports": [f"127.0.0.1:{port}:5432"],
                "volumes": [
                    {"type": "volume", "source": "data", "target": "/var/lib/postgresql"},
                    {
                        "type": "bind",
                        "source": str(root / "infra/postgres/init/001-create-databases.sh"),
                        "target": "/docker-entrypoint-initdb.d/001-create-databases.sh",
                        "read_only": True,
                    },
                ],
                "healthcheck": {
                    "test": ["CMD-SHELL", "pg_isready -U postgres -d postgres"],
                    "interval": "3s",
                    "timeout": "3s",
                    "retries": 40,
                },
                "networks": ["private"],
            }
        },
        "volumes": {"data": {"name": owned["volume"], "labels": labels}},
        "networks": {"private": {"name": owned["network"], "driver": "bridge", "labels": labels}},
    }


def initialization(run: str) -> str:
    database = names(run)["database"]
    return (
        f"CREATE DATABASE {database} OWNER gridcrew_migrator;\n"
        f"REVOKE CONNECT ON DATABASE {database} FROM PUBLIC;\n"
        f"GRANT CONNECT ON DATABASE {database} TO gridcrew,gridcrew_migrator;\n"
        f"\\connect {database}\n"
        "REVOKE CREATE ON SCHEMA public FROM PUBLIC;\n"
        "GRANT USAGE ON SCHEMA public TO gridcrew;\n"
        "ALTER DEFAULT PRIVILEGES FOR ROLE gridcrew_migrator IN SCHEMA public\n"
        "  GRANT SELECT,INSERT,UPDATE ON TABLES TO gridcrew;\n"
    )


def prepare(root: Path, output: Path) -> dict[str, Any]:
    if output.is_symlink() or output.exists() or not output.parent.is_dir():
        raise ValueError("database output must be a new directory with an existing parent")
    if any(parent.is_symlink() for parent in output.parents):
        raise ValueError("database output must not traverse symlinks")
    root, output = root.resolve(), output.absolute()
    run = secrets.token_hex(6)
    port = 20000 + secrets.randbelow(40000)  # Chosen offline; checked again before execution.
    owned = names(run)
    password_values = {key: secrets.token_hex(24) for key in PASSWORDS}
    plan = {
        "schema_version": 1,
        "status": "prepared_not_run",
        **owned,
        "root": str(root),
        "port": port,
        "image": locked_image(root),
        "migration_head": migration_head(root),
        "source_sha256": source_fingerprint(root),
        "database_modules": list(DATABASE_MODULES),
        "empty_upgrade_case": EMPTY_UPGRADE,
        "model_keys_loaded": False,
        "model_calls_enabled": False,
        "frontend_started": False,
        "requires_user_resume": True,
    }
    compose = yaml.safe_dump(compose_document(root, run, port), sort_keys=True)
    sql = initialization(run)
    plan["compose_sha256"] = hashlib.sha256(compose.encode()).hexdigest()
    plan["initialization_sha256"] = hashlib.sha256(sql.encode()).hexdigest()
    output.mkdir(mode=0o700)
    write_private(output / "private.env", "".join(f"{k}={v}\n" for k, v in password_values.items()))
    migration_password = password_values["GRIDCREW_MIGRATION_POSTGRES_PASSWORD"]
    url = (
        f"postgresql+asyncpg://gridcrew_migrator:{migration_password}"
        f"@127.0.0.1:{port}/{owned['database']}"
    )
    write_private(output / "host.env", "GRIDCREW_M3_S1_TEST_DATABASE_URL=" + url + "\n")
    write_private(output / "compose.database.yaml", compose)
    write_private(output / "002-m3-database.sql", sql)
    write_private(output / "plan.json", json.dumps(plan, indent=2, ensure_ascii=False) + "\n")
    return plan


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    arguments = parser.parse_args()
    prepare(ROOT, arguments.output)
    print("Private database plan prepared. Docker, PostgreSQL and model calls were not run.")
    print(f"Review: {arguments.output / 'plan.json'}")


if __name__ == "__main__":
    main()
