"""Generate a secret-bearing, git-ignored environment for an isolated M1 verification run."""

from __future__ import annotations

import argparse
import os
import re
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if __package__ in {None, ""}:
    sys.path.insert(0, str(ROOT))

from scripts.verification_support import load_env_file  # noqa: E402

PROJECT_PATTERN = re.compile(r"^gridcrew-m1-[a-z0-9][a-z0-9-]{0,39}$")


def generate(
    *,
    output: Path,
    project_name: str,
    postgres_port: int,
    postgres_image: str | None,
    temporal_server_image: str | None,
    temporal_admin_tools_image: str | None,
    temporal_ui_image: str | None,
    postgres_client_image: str | None,
) -> None:
    if output.exists():
        raise SystemExit(f"refusing to overwrite verification environment: {output}")
    if not PROJECT_PATTERN.fullmatch(project_name):
        raise SystemExit("verification project must match gridcrew-m1-[a-z0-9-]")
    if not 1024 <= postgres_port <= 65535:
        raise SystemExit("verification PostgreSQL port must be between 1024 and 65535")

    values = load_env_file(ROOT / ".env.example")
    generated = {
        "GRIDCREW_POSTGRES_ADMIN_PASSWORD": secrets.token_urlsafe(32),
        "GRIDCREW_POSTGRES_PASSWORD": secrets.token_urlsafe(32),
        "GRIDCREW_MIGRATION_POSTGRES_PASSWORD": secrets.token_urlsafe(32),
        "GRIDCREW_TEMPORAL_POSTGRES_PASSWORD": secrets.token_urlsafe(32),
        "GRIDCREW_KEYCLOAK_POSTGRES_PASSWORD": secrets.token_urlsafe(32),
        "GRIDCREW_S3_ACCESS_KEY": secrets.token_urlsafe(24),
        "GRIDCREW_S3_SECRET_KEY": secrets.token_urlsafe(40),
        "GRIDCREW_OIDC_CLIENT_SECRET": secrets.token_urlsafe(40),
        "GRIDCREW_KEYCLOAK_SERVICE_CLIENT_SECRET": secrets.token_urlsafe(40),
        "GRIDCREW_KEYCLOAK_DENIED_SERVICE_CLIENT_SECRET": secrets.token_urlsafe(40),
        "GRIDCREW_KEYCLOAK_ADMIN_PASSWORD": secrets.token_urlsafe(32),
        "GRIDCREW_KEYCLOAK_LOCAL_ADMIN_PASSWORD": secrets.token_urlsafe(24),
        "GRIDCREW_KEYCLOAK_LOCAL_MEMBER_PASSWORD": secrets.token_urlsafe(24),
    }
    values.update(generated)
    values.update(
        {
            "GRIDCREW_ENV": "test",
            "GRIDCREW_DATABASE_URL": (
                "postgresql+asyncpg://gridcrew:"
                f"{generated['GRIDCREW_POSTGRES_PASSWORD']}@postgres:5432/gridcrew"
            ),
            "GRIDCREW_MIGRATION_DATABASE_URL": (
                "postgresql+asyncpg://gridcrew_migrator:"
                f"{generated['GRIDCREW_MIGRATION_POSTGRES_PASSWORD']}@postgres:5432/gridcrew"
            ),
            "GRIDCREW_S3_BUCKET": f"{project_name}-source",
            "GRIDCREW_POSTGRES_PORT": str(postgres_port),
            "GRIDCREW_COMPOSE_PROJECT_NAME": project_name,
            "GRIDCREW_COMPOSE_NETWORK_NAME": f"{project_name}-net",
        }
    )
    overrides = {
        "POSTGRES_IMAGE": postgres_image,
        "TEMPORAL_SERVER_IMAGE": temporal_server_image,
        "TEMPORAL_ADMIN_TOOLS_IMAGE": temporal_admin_tools_image,
        "TEMPORAL_UI_IMAGE": temporal_ui_image,
    }
    for name, value in overrides.items():
        if value:
            values[name] = value
    if postgres_client_image:
        values["GRIDCREW_TEST_POSTGRES_CLIENT_IMAGE"] = postgres_client_image
    if any("change-me" in value for value in values.values()):
        raise SystemExit("verification environment still contains placeholder values")

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        "# Generated for an isolated GridCrew M1 verification run. Do not commit.\n"
        + "".join(f"{name}={value}\n" for name, value in values.items()),
        encoding="utf-8",
    )
    os.chmod(output, 0o600)
    print(f"Generated isolated M1 verification environment: {output}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--project-name", required=True)
    parser.add_argument("--postgres-port", type=int, default=15432)
    parser.add_argument("--postgres-image")
    parser.add_argument("--temporal-server-image")
    parser.add_argument("--temporal-admin-tools-image")
    parser.add_argument("--temporal-ui-image")
    parser.add_argument("--postgres-client-image")
    arguments = parser.parse_args()
    generate(
        output=arguments.output.resolve(),
        project_name=arguments.project_name,
        postgres_port=arguments.postgres_port,
        postgres_image=arguments.postgres_image,
        temporal_server_image=arguments.temporal_server_image,
        temporal_admin_tools_image=arguments.temporal_admin_tools_image,
        temporal_ui_image=arguments.temporal_ui_image,
        postgres_client_image=arguments.postgres_client_image,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
