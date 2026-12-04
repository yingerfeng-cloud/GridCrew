"""Run S3 tests against an explicitly isolated local M2 service project."""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if __package__ in {None, ""}:
    sys.path.insert(0, str(ROOT))

from scripts.verification_support import load_env_file, merged_environment  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--postgres-port", type=int, required=True)
    parser.add_argument("--database-name", default="gridcrew_test")
    parser.add_argument("--s3-port", type=int, required=True)
    parser.add_argument("--temporal-address")
    parser.add_argument("--keycloak-url")
    parser.add_argument(
        "tests", nargs="*", default=["tests/integration/test_m2_approval_delivery.py"]
    )
    args = parser.parse_args()
    if not 1024 <= args.postgres_port <= 65535 or not 1024 <= args.s3_port <= 65535:
        parser.error("test service ports must be unprivileged TCP ports")
    if not re.fullmatch(r"gridcrew_test(?:_[a-z0-9_]+)?", args.database_name):
        parser.error("database name must identify an isolated gridcrew_test database")
    values = load_env_file(args.env_file)
    environment = merged_environment(values)
    environment.update(
        {
            "GRIDCREW_TEST_DATABASE_URL": (
                "postgresql+asyncpg://gridcrew_migrator:"
                f"{values['GRIDCREW_MIGRATION_POSTGRES_PASSWORD']}"
                f"@127.0.0.1:{args.postgres_port}/{args.database_name}"
            ),
            "GRIDCREW_TEST_APP_DATABASE_URL": (
                "postgresql+asyncpg://gridcrew:"
                f"{values['GRIDCREW_POSTGRES_PASSWORD']}"
                f"@127.0.0.1:{args.postgres_port}/{args.database_name}"
            ),
            "GRIDCREW_TEST_S3_ENDPOINT": f"http://127.0.0.1:{args.s3_port}",
            "GRIDCREW_TEST_S3_ACCESS_KEY": values["GRIDCREW_S3_ACCESS_KEY"],
            "GRIDCREW_TEST_S3_SECRET_KEY": values["GRIDCREW_S3_SECRET_KEY"],
        }
    )
    if args.temporal_address:
        environment["GRIDCREW_TEST_TEMPORAL_ADDRESS"] = args.temporal_address
    if args.keycloak_url:
        environment["GRIDCREW_TEST_KEYCLOAK_URL"] = args.keycloak_url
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
        env=environment,
    )


if __name__ == "__main__":
    raise SystemExit(main())
