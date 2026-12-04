"""Revalidate the preserved S5 test project without persisting container credentials."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if __package__ in {None, ""}:
    sys.path.insert(0, str(ROOT))

from scripts.verification_support import merged_environment  # noqa: E402

PROJECT = "gridcrew-m1-m2s3"


def _environment(container: dict[str, Any]) -> dict[str, str]:
    return dict(entry.split("=", 1) for entry in container["Config"]["Env"] if "=" in entry)


def _port(container: dict[str, Any], port: str) -> str:
    bindings = container["NetworkSettings"]["Ports"].get(f"{port}/tcp")
    if not bindings or len(bindings) != 1 or bindings[0]["HostIp"] != "127.0.0.1":
        raise ValueError("existing test services must have a unique loopback binding")
    return str(bindings[0]["HostPort"])


def existing_project_environment(project: str, database_name: str) -> dict[str, str]:
    if project != PROJECT or not re.fullmatch(r"gridcrew_test(?:_[a-z0-9_]+)?", database_name):
        raise ValueError("only the preserved project and isolated test database are allowed")
    services = ("postgres", "seaweedfs", "temporal", "keycloak")
    names = [f"{project}-{service}-1" for service in services]
    containers = json.loads(subprocess.check_output(["docker", "inspect", *names]))
    for container, service, name in zip(containers, services, names, strict=True):
        labels = container["Config"]["Labels"]
        if (
            container["Name"] != f"/{name}"
            or labels.get("com.docker.compose.project") != project
            or labels.get("com.docker.compose.service") != service
            or not container["State"]["Running"]
            or container["State"]["Paused"]
            or container["State"].get("Health", {}).get("Status") != "healthy"
        ):
            raise ValueError("the exact preserved isolated project must be running and healthy")
    postgres, object_store, temporal, keycloak = containers
    database_values = _environment(postgres)
    storage_values = _environment(object_store)
    identity_values = _environment(keycloak)
    pg_port = _port(postgres, "5432")
    environment = merged_environment({})
    environment.update(
        {
            "GRIDCREW_TEST_DATABASE_URL": (
                "postgresql+asyncpg://gridcrew_migrator:"
                f"{database_values['GRIDCREW_MIGRATION_POSTGRES_PASSWORD']}"
                f"@127.0.0.1:{pg_port}/{database_name}"
            ),
            "GRIDCREW_TEST_APP_DATABASE_URL": (
                f"postgresql+asyncpg://gridcrew:{database_values['GRIDCREW_POSTGRES_PASSWORD']}"
                f"@127.0.0.1:{pg_port}/{database_name}"
            ),
            "GRIDCREW_TEST_S3_ENDPOINT": f"http://127.0.0.1:{_port(object_store, '8333')}",
            "GRIDCREW_TEST_S3_ACCESS_KEY": storage_values["GRIDCREW_S3_ACCESS_KEY"],
            "GRIDCREW_TEST_S3_SECRET_KEY": storage_values["GRIDCREW_S3_SECRET_KEY"],
            "GRIDCREW_TEST_TEMPORAL_ADDRESS": f"127.0.0.1:{_port(temporal, '7233')}",
            "GRIDCREW_TEST_KEYCLOAK_URL": f"http://127.0.0.1:{_port(keycloak, '8080')}",
            **{
                key: identity_values[key]
                for key in (
                    "GRIDCREW_OIDC_CLIENT_SECRET",
                    "GRIDCREW_KEYCLOAK_SERVICE_CLIENT_SECRET",
                    "GRIDCREW_KEYCLOAK_DENIED_SERVICE_CLIENT_SECRET",
                    "GRIDCREW_KEYCLOAK_LOCAL_ADMIN_PASSWORD",
                    "GRIDCREW_KEYCLOAK_LOCAL_MEMBER_PASSWORD",
                )
            },
        }
    )
    return environment


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--project", required=True, choices=[PROJECT])
    parser.add_argument("--database-name", required=True)
    parser.add_argument("tests", nargs="+")
    args = parser.parse_args()
    for test in args.tests:
        path = Path(test)
        if path.parent != Path("tests/integration") or not (ROOT / path).is_file():
            parser.error("only existing repository integration test files are allowed")
    environment = existing_project_environment(args.project, args.database_name)
    print(f"Verifying existing isolated project {args.project}, database {args.database_name}")
    return subprocess.call(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "--tb=short",
            "-p",
            "scripts.pytest_no_skip",
            *args.tests,
        ],
        cwd=ROOT,
        env=environment,
    )


if __name__ == "__main__":
    raise SystemExit(main())
