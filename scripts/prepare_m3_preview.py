"""Prepare private local preview configuration without contacting Docker or existing secrets."""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
from pathlib import Path
from typing import TypedDict

import yaml  # type: ignore[import-untyped]
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
PROJECT = "gridcrew-m3-preview-20261014"


class PreviewPlan(TypedDict):
    schema_version: int
    status: str
    project: str
    network: str
    volumes: list[str]
    web: str
    api: str
    oidc: str
    migration_head: str
    model_keys_loaded: bool
    model_calls_enabled: bool
    private_files: list[str]
    start_command: list[str]
    requires_before_start: list[str]
    not_performed: list[str]


def _write(path: Path, content: str) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "w") as stream:
        stream.write(content)


def prepare(root: Path, output: Path, project: str = PROJECT) -> PreviewPlan:
    if not re.fullmatch(r"gridcrew-m3-preview-[a-z0-9-]{1,48}", project):
        raise ValueError("an explicit dedicated preview project is required")
    if output.is_symlink() or output.exists():
        raise ValueError("preview output must be a new private directory")
    root = root.resolve()
    compose_path = root / "infra/compose/compose.yaml"
    source = compose_path.read_text()
    compose = yaml.safe_load(source)
    if compose["networks"]["gridcrew"].get("external") or any(
        value and value.get("external") for value in compose["volumes"].values()
    ):
        raise ValueError("preview must not reuse external networks or volumes")
    for service in compose["services"].values():
        if service.get("network_mode") or service.get("networks") != ["gridcrew"]:
            raise ValueError("every preview service must use the dedicated project network")
        if any(not port.startswith("127.0.0.1:") for port in service.get("ports", [])):
            raise ValueError("preview ports must be loopback only")
    # Read the public template only. Never copy .env, .env.m3 or existing account credentials.
    template = dotenv_values(root / ".env.example")
    values = {name: value or "" for name, value in template.items()}
    for name, value in tuple(values.items()):
        if "change-me" in value and not value.startswith("postgresql+"):
            values[name] = secrets.token_hex(24)
    values.update(
        GRIDCREW_ENV="development",
        GRIDCREW_COMPOSE_PROJECT_NAME=project,
        GRIDCREW_COMPOSE_NETWORK_NAME=project + "-net",
        GRIDCREW_S3_BUCKET=project + "-bucket",
        GRIDCREW_ENABLE_SMOKE_ENDPOINT="false",
    )
    for key, user, password in (
        ("GRIDCREW_DATABASE_URL", "gridcrew", "GRIDCREW_POSTGRES_PASSWORD"),
        (
            "GRIDCREW_MIGRATION_DATABASE_URL",
            "gridcrew_migrator",
            "GRIDCREW_MIGRATION_POSTGRES_PASSWORD",
        ),
    ):
        values[key] = f"postgresql+asyncpg://{user}:{values[password]}@postgres:5432/gridcrew"
    required = set(re.findall(r"\$\{([A-Z][A-Z0-9_]*):\?", source))
    if any(not values.get(name) for name in required) or any(
        "change-me" in v for v in values.values()
    ):
        raise ValueError("public template cannot satisfy required preview configuration")
    if any(name.startswith("GRIDCREW_M3_") for name in values):
        raise ValueError("model configuration must remain separate from preview configuration")
    host_values = dict(values)
    for name in ("GRIDCREW_DATABASE_URL", "GRIDCREW_MIGRATION_DATABASE_URL"):
        host_values[name] = host_values[name].replace("@postgres:5432/", "@127.0.0.1:5432/")
    host_values.update(
        {
            "GRIDCREW_TEMPORAL_ADDRESS": "127.0.0.1:7233",
            "GRIDCREW_S3_ENDPOINT": "http://127.0.0.1:8333",
            "GRIDCREW_OTEL_EXPORTER_OTLP_ENDPOINT": "http://127.0.0.1:4317",
            "GRIDCREW_OTEL_PROMETHEUS_METRICS_URL": "http://127.0.0.1:8889/metrics",
            "GRIDCREW_OIDC_ENABLE_TEST_PROVIDER": "true",
            "GRIDCREW_OIDC_PROVIDER_MODE": "test-start-dev",
            "GRIDCREW_OIDC_TOKEN_ENDPOINT": "http://127.0.0.1:8081/realms/gridcrew-local/protocol/openid-connect/token",
            "GRIDCREW_OIDC_JWKS_URI": "http://127.0.0.1:8081/realms/gridcrew-local/protocol/openid-connect/certs",
        }
    )
    overrides: dict[str, object] = {}
    for name, service in compose["services"].items():
        entry: dict[str, object] = {"labels": {"gridcrew.m3.preview": project}}
        if service.get("build"):
            image = name if name.startswith("worker-") or name == "web" else "api"
            entry["image"] = f"{project}/{image}:local"
        overrides[name] = entry
    output.mkdir(mode=0o700)
    _write(output / "preview.env", "".join(f"{k}={v}\n" for k, v in values.items()))
    _write(output / "host.env", "".join(f"{k}={v}\n" for k, v in host_values.items()))
    override_path = output / "compose.preview.yaml"
    _write(override_path, yaml.safe_dump({"services": overrides}, sort_keys=True))
    command = [
        "docker",
        "compose",
        "--env-file",
        str((output / "preview.env").resolve()),
        "--project-name",
        project,
        "-f",
        str(compose_path),
        "-f",
        str(override_path.resolve()),
        "--profile",
        "core",
        "--profile",
        "observability",
        "up",
        "-d",
        "--build",
        "--wait",
        "--wait-timeout",
        "240",
    ]
    plan: PreviewPlan = {
        "schema_version": 1,
        "status": "prepared_not_started",
        "project": project,
        "network": project + "-net",
        "volumes": [project + "_gridcrew-postgres", project + "_gridcrew-seaweedfs"],
        "web": "existing_host_frontend_127.0.0.1:5173",
        "api": "http://127.0.0.1:8000",
        "oidc": "http://127.0.0.1:8081/realms/gridcrew-local",
        "migration_head": "0037_m3_capability_registrations",
        "model_keys_loaded": False,
        "model_calls_enabled": False,
        "private_files": ["preview.env", "host.env"],
        "start_command": command,
        "requires_before_start": [
            "user_scope_confirmation",
            "read_only_resource_inventory",
            "free_ports",
            "project_network_volume_names_absent",
            "controlled_compose_environment_without_shell_overrides",
        ],
        "not_performed": [
            "docker",
            "migrations",
            "identity_bootstrap",
            "browser_login",
            "model_calls",
        ],
    }
    _write(output / "plan.json", json.dumps(plan, ensure_ascii=False, indent=2) + "\n")
    return plan


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--project", default=PROJECT)
    args = parser.parse_args()
    prepare(ROOT, args.output, args.project)
    print("Private preview files prepared; Docker was not contacted.")
    print(f"Review plan: {args.output / 'plan.json'}")


if __name__ == "__main__":
    main()
