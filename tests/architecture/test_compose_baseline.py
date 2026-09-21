from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any, cast

import yaml  # type: ignore[import-untyped]

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = ROOT / "infra/compose/compose.yaml"


def compose_document() -> dict[str, Any]:
    return cast(dict[str, Any], yaml.safe_load(COMPOSE.read_text(encoding="utf-8")))


def test_published_ports_are_loopback_only() -> None:
    services = compose_document()["services"]
    for service_name, service in services.items():
        for port in service.get("ports", []):
            assert str(port).startswith("127.0.0.1:"), service_name


def test_external_images_are_digest_pinned_and_never_latest() -> None:
    services = compose_document()["services"]
    for service_name, service in services.items():
        image = service.get("image")
        if not image or service.get("build"):
            continue
        assert ":latest" not in image, service_name
        assert "@sha256:" in image, service_name


def test_m0_service_topology_has_one_api_and_three_worker_boundaries() -> None:
    services = compose_document()["services"]
    assert {"api", "worker-agent", "worker-tool", "worker-artifact"} <= services.keys()
    assert services["worker-agent"]["environment"]["GRIDCREW_SERVICE_NAME"] == (
        "gridcrew-worker-agent"
    )
    assert services["worker-tool"]["environment"]["GRIDCREW_SERVICE_NAME"] == (
        "gridcrew-worker-tool"
    )
    assert services["worker-artifact"]["environment"]["GRIDCREW_SERVICE_NAME"] == (
        "gridcrew-worker-artifact"
    )


def test_m1_event_publisher_is_an_independent_non_temporal_process() -> None:
    services = compose_document()["services"]
    publisher = services["event-publisher"]
    package = tomllib.loads(
        (ROOT / "workers/event_publisher/pyproject.toml").read_text(encoding="utf-8")
    )

    assert publisher["command"] == ["gridcrew-event-publisher"]
    assert publisher["environment"]["GRIDCREW_SERVICE_NAME"] == "gridcrew-event-publisher"
    assert publisher["depends_on"] == {"migrate": {"condition": "service_completed_successfully"}}
    assert "temporalio==1.30.0" not in package["project"]["dependencies"]
    assert "gridcrew-temporal-workflows" not in package["project"]["dependencies"]


def test_api_image_contains_the_container_safe_migration_runtime() -> None:
    api_package = tomllib.loads((ROOT / "apps/api/pyproject.toml").read_text(encoding="utf-8"))
    dependencies = api_package["project"]["dependencies"]
    dockerfile = (ROOT / "infra/docker/Dockerfile.python").read_text(encoding="utf-8")

    assert "alembic==1.20.0" in dependencies
    assert "COPY migrations migrations" in dockerfile


def test_migrations_use_a_one_shot_service_and_separate_database_identity() -> None:
    services = compose_document()["services"]
    migrate = services["migrate"]
    api = services["api"]
    init_script = (ROOT / "infra/postgres/init/001-create-databases.sh").read_text(encoding="utf-8")

    assert migrate["restart"] == "no"
    assert migrate["environment"]["GRIDCREW_DATABASE_URL"].startswith(
        "${GRIDCREW_MIGRATION_DATABASE_URL:"
    )
    assert "GRIDCREW_MIGRATION_DATABASE_URL" not in api["environment"]
    assert api["depends_on"]["migrate"]["condition"] == "service_completed_successfully"
    assert "CREATE USER gridcrew_migrator" in init_script
    assert "CREATE DATABASE gridcrew_test OWNER gridcrew_migrator" in init_script
    assert "GRANT SELECT, INSERT, UPDATE ON TABLES TO gridcrew" in init_script
    assert "GRANT SELECT, INSERT, UPDATE, DELETE" not in init_script


def test_compose_requires_explicit_smoke_opt_in() -> None:
    environment = compose_document()["services"]["api"]["environment"]
    assert environment["GRIDCREW_ENABLE_SMOKE_ENDPOINT"] == (
        "${GRIDCREW_ENABLE_SMOKE_ENDPOINT:-false}"
    )


def test_keycloak_has_an_isolated_database_and_idempotent_init_boundary() -> None:
    services = compose_document()["services"]
    keycloak = services["keycloak"]
    initializer = services["keycloak-init"]
    init_script = (ROOT / "infra/postgres/init/001-create-databases.sh").read_text(encoding="utf-8")

    assert keycloak["environment"]["KC_DB_USERNAME"] == "keycloak"
    assert keycloak["command"] == ["start-dev", "--import-realm"]
    assert keycloak["environment"]["KC_HOSTNAME"] == "http://127.0.0.1:8081"
    assert initializer["restart"] == "no"
    assert initializer["depends_on"]["keycloak"]["condition"] == "service_healthy"
    assert services["api"]["depends_on"]["keycloak-init"]["condition"] == (
        "service_completed_successfully"
    )
    assert "CREATE USER keycloak" in init_script
    assert "CREATE DATABASE keycloak OWNER keycloak" in init_script
    assert "GRANT CONNECT ON DATABASE keycloak TO keycloak" in init_script
    assert "GRANT CONNECT ON DATABASE keycloak TO gridcrew" not in init_script


def test_keycloak_secrets_are_environment_placeholders() -> None:
    realm = (ROOT / "infra/keycloak/gridcrew-local-realm.json").read_text(encoding="utf-8")

    assert '"secret": "${GRIDCREW_OIDC_CLIENT_SECRET}"' in realm
    assert '"value": "${GRIDCREW_KEYCLOAK_LOCAL_ADMIN_PASSWORD}"' in realm
    assert "change-me" not in realm


def test_seaweedfs_has_explicit_bounded_local_volume_capacity() -> None:
    start_script = (ROOT / "infra/seaweedfs/start.sh").read_text(encoding="utf-8")

    assert "-volume.max=100" in start_script
