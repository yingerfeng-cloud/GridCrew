"""Packaged code/schema checks and ASGI doubles; no worker or database availability claim."""

from dataclasses import replace
from types import SimpleNamespace
from typing import cast
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from gridcrew_api.app import _register_exception_handlers
from gridcrew_api.registry_catalog import (
    describe_registry_implementation,
    server_deployment_catalog,
)
from gridcrew_api.registry_routes import register_registry_routes
from gridcrew_application import AuthenticationMethod, AuthorizationDenied, AuthorizationSubject
from gridcrew_application.registry import RegistryNotReady, RegistryService
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import AssetKind, AssetScope
from gridcrew_domain.registry import DeploymentBinding

KINDS = (AssetKind.SKILL, AssetKind.WORKFLOW, AssetKind.TOOL, AssetKind.CONNECTOR)
ROUTES = ("skills", "workflow-definitions", "tools", "connectors")


@pytest.mark.parametrize("kind", KINDS)
def test_catalog_describes_exact_packaged_schemas_and_dependency_bindings(kind: AssetKind) -> None:
    catalog = server_deployment_catalog()
    for binding in catalog.bindings(kind):
        description = describe_registry_implementation(binding)
        assert description.schemas.input_schema_checksum == binding.input_schema_checksum
        assert description.schemas.output_schema_checksum == binding.output_schema_checksum
        assert description.implementation_digest == binding.implementation_digest
        assert description.availability == "packaged_runtime_unverified"
        for child in description.required_bindings:
            assert catalog.lookup(AssetKind(child.kind), child.binding_id)
    assert len([value for key in KINDS for value in catalog.bindings(key)]) == 11


def test_drifted_or_unknown_binding_cannot_be_returned_as_an_installed_implementation() -> None:
    original = server_deployment_catalog().bindings(AssetKind.SKILL)[0]
    for binding in (
        replace(original, implementation_digest="f" * 64),
        replace(original, binding_id="software.unknown.v1"),
    ):
        with pytest.raises(RegistryNotReady):
            describe_registry_implementation(binding)


class Service:
    def __init__(self) -> None:
        self.calls: list[tuple[AssetKind, AssetScope]] = []
        self.denied = False

    async def authoring_bindings(
        self, _: AuthorizationSubject, kind: AssetKind, scope: AssetScope
    ) -> tuple[DeploymentBinding, ...]:
        self.calls.append((kind, scope))
        if self.denied:
            raise AuthorizationDenied("Current capability manage permission denied")
        return server_deployment_catalog().bindings(kind)


def fixture() -> tuple[TestClient, Service, UUID]:
    app, service, tenant = FastAPI(), Service(), uuid4()
    app.state.runtime = SimpleNamespace(registry=cast(RegistryService, service))

    async def subject() -> AuthorizationSubject:
        return AuthorizationSubject(
            uuid4(),
            ActorType.HUMAN,
            AuthenticationMethod.TRUSTED_SYSTEM,
            tenant,
            "software",
            "software",
            "a" * 32,
        )

    register_registry_routes(app, subject)
    _register_exception_handlers(app)
    return TestClient(app), service, tenant


@pytest.mark.parametrize("route,kind", zip(ROUTES, KINDS, strict=True))
def test_static_implementation_route_uses_explicit_target_scope_and_no_store(
    route: str, kind: AssetKind
) -> None:
    client, service, tenant = fixture()
    org, workspace = uuid4(), uuid4()
    with client:
        response = client.get(
            f"/api/v1/{route}/implementations",
            params={"organization_id": str(org), "workspace_id": str(workspace)},
        )
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["scope"]["tenant_id"] == str(tenant)
    assert service.calls == [(kind, AssetScope(tenant, org, workspace))]


@pytest.mark.parametrize("route", ROUTES)
def test_current_denial_does_not_return_implementation_metadata(route: str) -> None:
    client, service, _ = fixture()
    service.denied = True
    with client:
        response = client.get(f"/api/v1/{route}/implementations")
    assert response.status_code == 403 and len(service.calls) == 1
    assert "binding_id" not in response.text


@pytest.mark.parametrize(
    "params", [{"workspace_id": str(uuid4())}, {"organization_id": str(UUID(int=0))}]
)
def test_malformed_scope_is_rejected_before_catalog_access(params: dict[str, str]) -> None:
    client, service, _ = fixture()
    with client:
        response = client.get("/api/v1/skills/implementations", params=params)
    assert response.status_code == 422 and not service.calls
