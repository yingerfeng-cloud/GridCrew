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


def test_api_image_contains_the_container_safe_migration_runtime() -> None:
    api_package = tomllib.loads((ROOT / "apps/api/pyproject.toml").read_text(encoding="utf-8"))
    dependencies = api_package["project"]["dependencies"]
    dockerfile = (ROOT / "infra/docker/Dockerfile.python").read_text(encoding="utf-8")

    assert "alembic==1.20.0" in dependencies
    assert "COPY migrations migrations" in dockerfile


def test_compose_requires_explicit_smoke_opt_in() -> None:
    environment = compose_document()["services"]["api"]["environment"]
    assert environment["GRIDCREW_ENABLE_SMOKE_ENDPOINT"] == (
        "${GRIDCREW_ENABLE_SMOKE_ENDPOINT:-false}"
    )
