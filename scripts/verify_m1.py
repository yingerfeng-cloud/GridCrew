"""Run the non-skippable GridCrew M1 acceptance suite against an isolated stack."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if __package__ in {None, ""}:
    sys.path.insert(0, str(ROOT))

from scripts.verification_support import (  # noqa: E402
    VerificationConfigurationError,
    jwt_subject,
    load_env_file,
    merged_environment,
    require_http_ok,
    service_access_token,
)

COMPOSE_FILE = ROOT / "infra/compose/compose.yaml"
PROFILES = ("--profile", "core", "--profile", "observability", "--profile", "web")
PROJECT_PATTERN = re.compile(r"^gridcrew-m1-[a-z0-9][a-z0-9-]{0,39}$")
REQUIRED_RUNNING_SERVICES = {
    "api",
    "event-publisher",
    "jaeger",
    "keycloak",
    "otel-collector",
    "postgres",
    "seaweedfs",
    "temporal",
    "temporal-ui",
    "web",
    "worker-agent",
    "worker-artifact",
    "worker-tool",
}
REQUIRED_SECRETS = (
    "GRIDCREW_POSTGRES_ADMIN_PASSWORD",
    "GRIDCREW_POSTGRES_PASSWORD",
    "GRIDCREW_MIGRATION_POSTGRES_PASSWORD",
    "GRIDCREW_TEMPORAL_POSTGRES_PASSWORD",
    "GRIDCREW_KEYCLOAK_POSTGRES_PASSWORD",
    "GRIDCREW_S3_ACCESS_KEY",
    "GRIDCREW_S3_SECRET_KEY",
    "GRIDCREW_OIDC_CLIENT_SECRET",
    "GRIDCREW_KEYCLOAK_SERVICE_CLIENT_SECRET",
    "GRIDCREW_KEYCLOAK_DENIED_SERVICE_CLIENT_SECRET",
    "GRIDCREW_KEYCLOAK_ADMIN_PASSWORD",
    "GRIDCREW_KEYCLOAK_LOCAL_ADMIN_PASSWORD",
    "GRIDCREW_KEYCLOAK_LOCAL_MEMBER_PASSWORD",
    "GRIDCREW_LOCAL_TENANT_ID",
)


class VerificationError(RuntimeError):
    pass


def run(
    label: str,
    command: Sequence[str],
    *,
    environment: Mapping[str, str] | None = None,
) -> None:
    print(f"\n==> {label}", flush=True)
    completed = subprocess.run(
        command,
        cwd=ROOT,
        env=dict(environment) if environment is not None else None,
        check=False,
    )
    if completed.returncode:
        raise VerificationError(f"{label} failed with exit code {completed.returncode}")


def compose_command(env_file: Path, *arguments: str) -> list[str]:
    return [
        "docker",
        "compose",
        "--env-file",
        str(env_file),
        *PROFILES,
        "-f",
        str(COMPOSE_FILE),
        *arguments,
    ]


def compose(
    label: str,
    env_file: Path,
    *arguments: str,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    print(f"\n==> {label}", flush=True)
    completed = subprocess.run(
        compose_command(env_file, *arguments),
        cwd=ROOT,
        check=False,
        text=True,
        capture_output=not check,
    )
    if check and completed.returncode:
        raise VerificationError(f"{label} failed with exit code {completed.returncode}")
    return completed


def validate_environment(env_file: Path, values: Mapping[str, str]) -> tuple[str, int]:
    project = values.get("GRIDCREW_COMPOSE_PROJECT_NAME", "")
    if not PROJECT_PATTERN.fullmatch(project) or project.endswith("-restore"):
        raise VerificationConfigurationError(
            "GRIDCREW_COMPOSE_PROJECT_NAME must be a dedicated gridcrew-m1-* source project"
        )
    missing = [name for name in REQUIRED_SECRETS if not values.get(name)]
    if missing:
        raise VerificationConfigurationError(
            "required M1 verification settings are missing: " + ", ".join(missing)
        )
    if any("change-me" in value for value in values.values()):
        raise VerificationConfigurationError(
            f"placeholder values are forbidden in M1 verification: {env_file}"
        )
    try:
        postgres_port = int(values.get("GRIDCREW_POSTGRES_PORT", "5432"))
    except ValueError as error:
        raise VerificationConfigurationError("GRIDCREW_POSTGRES_PORT must be an integer") from error
    if not 1024 <= postgres_port <= 65535:
        raise VerificationConfigurationError("GRIDCREW_POSTGRES_PORT is outside the safe range")
    return project, postgres_port


def static_check_environment() -> dict[str, str]:
    return {name: value for name, value in os.environ.items() if not name.startswith("GRIDCREW_")}


def require_services(env_file: Path) -> None:
    completed = compose(
        "Inspect running services",
        env_file,
        "ps",
        "--status",
        "running",
        "--services",
        check=False,
    )
    if completed.returncode:
        raise VerificationError("unable to inspect the M1 verification stack")
    running = set(completed.stdout.splitlines())
    missing = sorted(REQUIRED_RUNNING_SERVICES - running)
    if missing:
        raise VerificationError("required services are not running: " + ", ".join(missing))
    for endpoint in (
        "http://127.0.0.1:8000/health/ready",
        "http://127.0.0.1:5173/health",
        "http://127.0.0.1:8081/realms/gridcrew-local/.well-known/openid-configuration",
        "http://127.0.0.1:8889/metrics",
        "http://127.0.0.1:16686/",
    ):
        try:
            require_http_ok(endpoint)
        except OSError as error:
            raise VerificationError(f"required endpoint is not ready: {endpoint}") from error
    print("All API, Web, IdP, metrics, and trace prerequisites are reachable.")


def integration_environment(
    values: Mapping[str, str],
    *,
    postgres_port: int,
    token: str,
    project: str,
    inherit_gridcrew: bool = True,
) -> dict[str, str]:
    environment = merged_environment(values, inherit_gridcrew=inherit_gridcrew)
    migrator_url = (
        "postgresql+asyncpg://gridcrew_migrator:"
        f"{values['GRIDCREW_MIGRATION_POSTGRES_PASSWORD']}@127.0.0.1:{postgres_port}/gridcrew_test"
    )
    application_url = (
        "postgresql+asyncpg://gridcrew:"
        f"{values['GRIDCREW_POSTGRES_PASSWORD']}@127.0.0.1:{postgres_port}/gridcrew_test"
    )
    environment.update(
        {
            "GRIDCREW_ENV_FILE": str(Path(environment["GRIDCREW_ENV_FILE"]).resolve()),
            "GRIDCREW_TEST_DATABASE_URL": migrator_url,
            "GRIDCREW_TEST_MIGRATION_DATABASE_URL": migrator_url,
            "GRIDCREW_TEST_APP_DATABASE_URL": application_url,
            "GRIDCREW_TEST_S3_ENDPOINT": (
                f"http://127.0.0.1:{values.get('GRIDCREW_S3_PORT', '8333')}"
            ),
            "GRIDCREW_TEST_S3_ACCESS_KEY": values["GRIDCREW_S3_ACCESS_KEY"],
            "GRIDCREW_TEST_S3_SECRET_KEY": values["GRIDCREW_S3_SECRET_KEY"],
            "GRIDCREW_TEST_KEYCLOAK_URL": "http://127.0.0.1:8081",
            "GRIDCREW_INTEGRATION_API_URL": "http://127.0.0.1:8000",
            "GRIDCREW_API_URL": "http://127.0.0.1:8000",
            "GRIDCREW_INTEGRATION_BEARER_TOKEN": token,
            "GRIDCREW_INTEGRATION_TENANT_ID": values["GRIDCREW_LOCAL_TENANT_ID"],
            "GRIDCREW_TEST_OTEL_METRICS_URL": "http://127.0.0.1:8889/metrics",
            "GRIDCREW_TEST_JAEGER_URL": "http://127.0.0.1:16686",
            "GRIDCREW_INTEGRATION_API_CONTAINER": f"{project}-api-1",
        }
    )
    return environment


def bootstrap_local_identity(
    environment: Mapping[str, str], token: str, postgres_port: int
) -> None:
    bootstrap_environment = dict(environment)
    bootstrap_environment["GRIDCREW_DATABASE_URL"] = (
        "postgresql+asyncpg://gridcrew:"
        f"{environment['GRIDCREW_POSTGRES_PASSWORD']}@127.0.0.1:{postgres_port}/gridcrew"
    )
    bootstrap_environment.update(
        {
            "GRIDCREW_ENV": "test",
            "GRIDCREW_OIDC_ENABLE_TEST_PROVIDER": "true",
            "GRIDCREW_OIDC_PROVIDER_MODE": "test-start-dev",
        }
    )
    run(
        "Bootstrap the controlled local identities and tenant fixture",
        [
            "uv",
            "run",
            "python",
            "scripts/bootstrap_local_identity.py",
            "--human",
            "22000000-0000-4000-8000-000000000001=Local Admin=local-admin@gridcrew.invalid",
            "--human",
            "22000000-0000-4000-8000-000000000002=Local Member=local-member@gridcrew.invalid",
            "--service-subject",
            jwt_subject(token),
        ],
        environment=bootstrap_environment,
    )


def run_playwright(
    label: str,
    specs: Sequence[str],
    *,
    environment: Mapping[str, str],
    expected_tests: int,
) -> None:
    print(f"\n==> {label}", flush=True)
    completed = subprocess.run(
        [
            "pnpm",
            "--dir",
            "apps/web",
            "exec",
            "playwright",
            "test",
            "-c",
            "../../playwright.config.ts",
            *specs,
            "--workers=1",
            "--reporter=json",
        ],
        cwd=ROOT,
        env=dict(environment),
        check=False,
        capture_output=True,
        text=True,
    )
    if completed.stderr:
        print(completed.stderr, file=sys.stderr, end="")
    try:
        report = json.loads(completed.stdout)
        stats = report["stats"]
        expected = int(stats["expected"])
        skipped = int(stats["skipped"])
        unexpected = int(stats["unexpected"])
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
        raise VerificationError(f"{label} did not return a valid Playwright JSON report") from error
    print(
        f"Playwright: {expected} expected, {skipped} skipped, {unexpected} unexpected",
        flush=True,
    )
    if completed.returncode or expected != expected_tests or skipped or unexpected:
        raise VerificationError(f"{label} failed or did not execute every required browser test")


def target_values(values: Mapping[str, str], project: str) -> dict[str, str]:
    result = dict(values)
    result.update(
        {
            "GRIDCREW_COMPOSE_PROJECT_NAME": project,
            "GRIDCREW_COMPOSE_NETWORK_NAME": f"{project}-net",
            "GRIDCREW_POSTGRES_PORT": "25432",
            "GRIDCREW_S3_PORT": "18333",
            "GRIDCREW_SEAWEED_MASTER_PORT": "19333",
            "GRIDCREW_S3_BUCKET": f"{project}-bucket",
        }
    )
    return result


def write_env_file(path: Path, values: Mapping[str, str]) -> None:
    path.write_text(
        "".join(f"{name}={value}\n" for name, value in values.items()), encoding="utf-8"
    )
    path.chmod(0o600)


def backup_environment(
    source: Mapping[str, str], target: Mapping[str, str], *, source_port: int
) -> dict[str, str]:
    environment = merged_environment(source)
    environment.update(
        {
            "GRIDCREW_BACKUP_GRIDCREW_DATABASE_URL": (
                "postgresql+asyncpg://gridcrew_migrator:"
                f"{source['GRIDCREW_MIGRATION_POSTGRES_PASSWORD']}@127.0.0.1:{source_port}/gridcrew"
            ),
            "GRIDCREW_BACKUP_KEYCLOAK_DATABASE_URL": (
                "postgresql+asyncpg://keycloak:"
                f"{source['GRIDCREW_KEYCLOAK_POSTGRES_PASSWORD']}@127.0.0.1:{source_port}/keycloak"
            ),
            "GRIDCREW_BACKUP_S3_ENDPOINT": (
                f"http://127.0.0.1:{source.get('GRIDCREW_S3_PORT', '8333')}"
            ),
            "GRIDCREW_BACKUP_S3_ACCESS_KEY": source["GRIDCREW_S3_ACCESS_KEY"],
            "GRIDCREW_BACKUP_S3_SECRET_KEY": source["GRIDCREW_S3_SECRET_KEY"],
            "GRIDCREW_BACKUP_S3_BUCKET": source["GRIDCREW_S3_BUCKET"],
            "GRIDCREW_RESTORE_GRIDCREW_DATABASE_URL": (
                "postgresql+asyncpg://gridcrew_migrator:"
                f"{target['GRIDCREW_MIGRATION_POSTGRES_PASSWORD']}@127.0.0.1:25432/gridcrew"
            ),
            "GRIDCREW_RESTORE_KEYCLOAK_DATABASE_URL": (
                "postgresql+asyncpg://keycloak:"
                f"{target['GRIDCREW_KEYCLOAK_POSTGRES_PASSWORD']}@127.0.0.1:25432/keycloak"
            ),
            "GRIDCREW_RESTORE_S3_ENDPOINT": "http://127.0.0.1:18333",
            "GRIDCREW_RESTORE_S3_ACCESS_KEY": target["GRIDCREW_S3_ACCESS_KEY"],
            "GRIDCREW_RESTORE_S3_SECRET_KEY": target["GRIDCREW_S3_SECRET_KEY"],
            "GRIDCREW_RESTORE_S3_BUCKET": target["GRIDCREW_S3_BUCKET"],
            "GRIDCREW_M1_BACKUP_SOURCE_ID": source["GRIDCREW_COMPOSE_PROJECT_NAME"],
            "GRIDCREW_M1_BACKUP_TARGET_ID": target["GRIDCREW_COMPOSE_PROJECT_NAME"],
        }
    )
    return environment


def store_sanitized_receipt(
    manifest_path: Path, restore_receipt_path: Path, project: str, started: float
) -> None:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    restore = json.loads(restore_receipt_path.read_text(encoding="utf-8"))
    databases = manifest["databases"]
    object_store = manifest["object_store"]
    receipt: dict[str, Any] = {
        "schema_version": 1,
        "source_project": project,
        "restore_project": f"{project}-restore",
        "backup_id": manifest["backup_id"],
        "gridcrew_schema_version": databases["gridcrew"]["schema_version"],
        "gridcrew_table_count": databases["gridcrew"]["table_count"],
        "keycloak_table_count": databases["keycloak"]["table_count"],
        "object_count": object_store["object_count"],
        "object_checksums_verified": restore["object_checksums_verified"],
        "backup_duration_seconds": manifest["duration_seconds"],
        "restore_duration_seconds": restore["duration_seconds"],
        "total_verification_seconds": round(time.monotonic() - started, 3),
        "skipped_tests": 0,
        "sensitive_archives_retained": False,
    }
    output = ROOT / "artifacts/m1-verification-receipt.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Sanitized verification receipt: {output}")


def verify_backup_restore(
    source_env_file: Path,
    source_values: Mapping[str, str],
    *,
    source_project: str,
    source_port: int,
    started: float,
) -> None:
    target_project = f"{source_project}-restore"
    if not PROJECT_PATTERN.fullmatch(source_project) or not target_project.endswith("-restore"):
        raise VerificationError("restore project ownership guard rejected the target")
    temporary = Path(tempfile.mkdtemp(prefix="gridcrew-m1-verify-"))
    target_env_file = temporary / "restore.env"
    pytest_base = temporary / "pytest"
    target = target_values(source_values, target_project)
    write_env_file(target_env_file, target)
    source_stopped = False
    manifest_path: Path | None = None
    receipt_path: Path | None = None
    try:
        compose(
            "Start empty isolated restore databases and object store",
            target_env_file,
            "up",
            "-d",
            "--wait",
            "--wait-timeout",
            "120",
            "postgres",
            "seaweedfs",
        )
        compose(
            "Stop source writers for the coordinated backup",
            source_env_file,
            "stop",
            "api",
            "event-publisher",
            "keycloak",
        )
        backup_env = backup_environment(source_values, target, source_port=source_port)
        run(
            "Back up and restore PostgreSQL, Keycloak, and S3 with no skipped tests",
            [
                "uv",
                "run",
                "python",
                "-m",
                "pytest",
                "-p",
                "scripts.pytest_no_skip",
                "tests/integration/test_m1_backup_restore.py",
                "--basetemp",
                str(pytest_base),
            ],
            environment=backup_env,
        )
        manifests = list(pytest_base.rglob("m1-backup/manifest.json"))
        receipts = list(pytest_base.rglob("restore-receipt.json"))
        if len(manifests) != 1 or len(receipts) != 1:
            raise VerificationError("backup integration did not produce one manifest and receipt")
        manifest_path, receipt_path = manifests[0], receipts[0]

        source_stopped = True
        compose("Stop the source stack without deleting its volumes", source_env_file, "down")
        compose(
            "Start the fully restored isolated stack",
            target_env_file,
            "up",
            "-d",
            "--build",
            "--wait",
            "--wait-timeout",
            "240",
        )
        restore_browser_env = merged_environment(target)
        restore_browser_env.update(
            {
                "GRIDCREW_E2E_M1_RESTORE": "true",
                "GRIDCREW_E2E_M1_RESTORE_MANIFEST": str(manifest_path),
            }
        )
        run_playwright(
            "Verify restored login, authorization, evidence, and artifact bytes",
            ["m1-restored-environment.spec.ts"],
            environment=restore_browser_env,
            expected_tests=1,
        )
        store_sanitized_receipt(manifest_path, receipt_path, source_project, started)
    finally:
        compose(
            "Remove only the owned isolated restore project and volumes",
            target_env_file,
            "down",
            "--volumes",
            "--remove-orphans",
        )
        if source_stopped:
            compose(
                "Restore the source verification stack",
                source_env_file,
                "up",
                "-d",
                "--build",
                "--wait",
                "--wait-timeout",
                "240",
            )
        else:
            compose(
                "Restore source writers after backup attempt",
                source_env_file,
                "start",
                "keycloak",
                "api",
                "event-publisher",
            )
        shutil.rmtree(temporary, ignore_errors=True)


def main() -> int:
    started = time.monotonic()
    env_file = Path(os.environ.get("GRIDCREW_ENV_FILE", ROOT / ".env")).resolve()
    values = load_env_file(env_file)
    values = {**values, "GRIDCREW_ENV_FILE": str(env_file)}
    project, postgres_port = validate_environment(env_file, values)
    environment = merged_environment(values)

    require_services(env_file)
    run(
        "Apply the committed migration head",
        compose_command(env_file, "run", "--rm", "migrate"),
        environment=environment,
    )
    run(
        "Run the complete static, unit, security, license, and baseline gate",
        [sys.executable, "scripts/gridcrew.py", "check"],
        environment=static_check_environment(),
    )

    token = service_access_token(values)
    bootstrap_local_identity(environment, token, postgres_port)
    integration = integration_environment(
        values, postgres_port=postgres_port, token=token, project=project
    )
    run(
        "Run all real M0/M1 integration tests with skips forbidden",
        [
            "uv",
            "run",
            "python",
            "-m",
            "pytest",
            "-p",
            "scripts.pytest_no_skip",
            "-m",
            "integration",
            "tests/integration",
            "--ignore",
            "tests/integration/test_m1_backup_restore.py",
        ],
        environment=integration,
    )
    run(
        "Run the authenticated M0 Temporal smoke workflow",
        ["uv", "run", "python", "scripts/run_smoke.py", "--env-file", str(env_file)],
        environment=integration,
    )
    run(
        "Verify Tool Worker stop and recovery",
        [
            "uv",
            "run",
            "python",
            "scripts/verify_worker_recovery.py",
            "--env-file",
            str(env_file),
        ],
        environment=integration,
    )
    browser_environment = dict(integration)
    browser_environment.update(
        {
            "GRIDCREW_E2E_AUTH": "true",
            "GRIDCREW_E2E_M1_PLATFORM": "true",
        }
    )
    run_playwright(
        "Run the real browser health, identity, and platform workflow",
        ["health.spec.ts", "m1-login.spec.ts", "m1-platform.spec.ts"],
        environment=browser_environment,
        expected_tests=3,
    )
    verify_backup_restore(
        env_file,
        values,
        source_project=project,
        source_port=postgres_port,
        started=started,
    )
    require_services(env_file)
    print("\nM1 verification passed with 0 skipped tests.", flush=True)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (VerificationConfigurationError, VerificationError) as error:
        print(f"M1 verification failed: {error}", file=sys.stderr)
        raise SystemExit(1) from error
