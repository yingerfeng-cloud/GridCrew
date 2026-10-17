"""Real authorization evaluation and safe ASGI projection with explicit store/subject doubles."""

from types import SimpleNamespace
from typing import cast
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from gridcrew_api.app import _register_exception_handlers
from gridcrew_api.connector_environment_routes import register_connector_environment_routes
from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationService,
    AuthorizationSnapshot,
    AuthorizationSubject,
    PolicyGrant,
    ScopeType,
    policy_checksum,
)
from gridcrew_application.connector_environments import (
    ConnectorEnvironmentService,
    ConnectorEnvironmentStore,
)
from gridcrew_application.connector_target_discovery import DiscoverableConnectorTargets
from gridcrew_application.connector_targets import ConnectorTarget, ConnectorTargetCatalog
from gridcrew_application.document_publications import PublicationTarget
from gridcrew_application.policy import AuthorizationReader, SecurityAuditWriter
from gridcrew_application.registry import RegistryService
from gridcrew_contracts.document_publications import (
    PUBLICATION_CONNECTOR_BINDING,
    PUBLICATION_PROFILE,
)
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import AssetScope


class Audit:
    async def record_denial(self, **_: object) -> None:
        pass


class Fixture:
    def __init__(self, scope_type: ScopeType = ScopeType.TENANT) -> None:
        self.tenant, self.org, self.workspace = uuid4(), uuid4(), uuid4()
        self.actor = ActorContext(
            uuid4(),
            ActorType.HUMAN,
            AuthenticationMethod.TRUSTED_SYSTEM,
            self.tenant,
            uuid4(),
            organization_scope=frozenset({self.org}),
            workspace_scope=frozenset({self.workspace}),
            correlation_id="software",
            trace_id="a" * 32,
        )
        self.subject = AuthorizationSubject(
            self.actor.principal_id,
            self.actor.actor_type,
            self.actor.authentication_method,
            self.tenant,
            "software",
            "software",
            "a" * 32,
        )
        actions, conditions = ("connector:manage",), {"resource_owner": "actor"}
        grant = PolicyGrant(
            uuid4(),
            1,
            "allow",
            actions,
            conditions,
            1,
            policy_checksum(effect="allow", actions=actions, conditions=conditions),
            scope_type,
            organization_scope=self.actor.organization_scope,
            workspace_scope=self.actor.workspace_scope,
        )
        self.snapshot = AuthorizationSnapshot(self.actor, (grant,))
        scopes = (
            AssetScope(self.tenant),
            AssetScope(self.tenant, self.org),
            AssetScope(self.tenant, self.org, self.workspace),
        )
        self.entries = tuple(
            ConnectorTarget(
                key,
                scope,
                f"http://127.0.0.1:{18080 + index}",
                "env:GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN" if index == 0 else None,
            )
            for index, (key, scope) in enumerate(
                zip(("tenant.v1", "org.v1", "space.v1"), scopes, strict=True)
            )
        )
        self.catalog = DiscoverableConnectorTargets(
            (
                *self.entries,
                ConnectorTarget("foreign.v1", AssetScope(uuid4()), "http://127.0.0.1:18090"),
            )
        )
        self.service = ConnectorEnvironmentService(
            AuthorizationService(
                cast(AuthorizationReader, self), cast(SecurityAuditWriter, Audit())
            ),
            cast(ConnectorEnvironmentStore, self),
            cast(RegistryService, object()),
            self.catalog,
        )

    async def load(self, **_: object) -> AuthorizationSnapshot:
        return self.snapshot

    async def scope_is_active(self, scope: AssetScope) -> bool:
        return scope.tenant_id == self.tenant

    def client(self) -> TestClient:
        app = FastAPI()
        app.state.runtime = SimpleNamespace(connector_environments=self.service)

        async def subject() -> AuthorizationSubject:
            return self.subject

        register_connector_environment_routes(app, subject)
        _register_exception_handlers(app)
        return TestClient(app)


@pytest.mark.parametrize("level,expected", [("tenant", 1), ("organization", 2), ("workspace", 3)])
def test_targets_are_same_objects_admitted_by_the_original_catalog_and_scope(
    level: str, expected: int
) -> None:
    f = Fixture()
    scope = AssetScope(
        f.tenant,
        f.org if level != "tenant" else None,
        f.workspace if level == "workspace" else None,
    )
    entries = f.catalog.scoped_entries(scope)
    assert len(entries) == expected
    assert all(f.catalog.get(scope, entry.target_key) is entry for entry in entries)
    assert not f.catalog.scoped_entries(AssetScope(uuid4()))


@pytest.mark.parametrize(
    "scope_type", [ScopeType.TENANT, ScopeType.ORGANIZATION, ScopeType.WORKSPACE]
)
def test_actual_scope_authorization_returns_only_safe_metadata(scope_type: ScopeType) -> None:
    f = Fixture(scope_type)
    with f.client() as client:
        response = client.get(
            "/api/v1/connector-environment-bindings/targets",
            params={"organization_id": str(f.org), "workspace_id": str(f.workspace)},
        )
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert response.json()["total"] == 3
    for item in response.json()["items"]:
        assert set(item) == {
            "target_key",
            "scope",
            "target_checksum",
            "protocol_profile",
            "binding_id",
            "credential_reference_configured",
            "availability",
        }
        assert item["availability"] == "configured_health_unverified"
    assert "127.0.0.1" not in response.text and "endpoint_allowlist" not in response.text
    assert "env:GRIDCREW" not in response.text


def test_discovery_preserves_publication_profile_without_private_configuration() -> None:
    f = Fixture(ScopeType.WORKSPACE)
    target = PublicationTarget(
        "publication.v1",
        AssetScope(f.tenant, f.org, f.workspace),
        "http://127.0.0.1:18091",
        "env:GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN",
    )
    f.service._targets = DiscoverableConnectorTargets((*f.entries, target))
    with f.client() as client:
        response = client.get(
            "/api/v1/connector-environment-bindings/targets",
            params={"organization_id": str(f.org), "workspace_id": str(f.workspace)},
        )
    assert response.status_code == 200
    published = next(v for v in response.json()["items"] if v["target_key"] == target.target_key)
    assert published["protocol_profile"] == PUBLICATION_PROFILE
    assert (
        published["binding_id"] == PUBLICATION_CONNECTOR_BINDING
        and published["credential_reference_configured"]
    )
    assert published["availability"] == "configured_health_unverified"
    assert "18091" not in response.text and "env:GRIDCREW" not in response.text


def test_current_revocation_and_cross_scope_refuse_metadata() -> None:
    f = Fixture(ScopeType.WORKSPACE)
    with f.client() as client:
        for params in (
            {},
            {"organization_id": str(f.org)},
            {"organization_id": str(uuid4()), "workspace_id": str(uuid4())},
        ):
            response = client.get("/api/v1/connector-environment-bindings/targets", params=params)
            assert response.status_code == 403 and "target_key" not in response.text
        f.snapshot = AuthorizationSnapshot(f.actor, ())
        response = client.get(
            "/api/v1/connector-environment-bindings/targets",
            params={"organization_id": str(f.org), "workspace_id": str(f.workspace)},
        )
    assert response.status_code == 403 and "target_key" not in response.text


@pytest.mark.parametrize(
    "params", [{"workspace_id": str(uuid4())}, {"organization_id": str(UUID(int=0))}]
)
def test_invalid_scope_is_not_a_target_lookup(params: dict[str, str]) -> None:
    f = Fixture()
    with f.client() as client:
        response = client.get("/api/v1/connector-environment-bindings/targets", params=params)
    assert response.status_code == 422


def test_legacy_nonenumerable_catalog_does_not_invent_target_choices() -> None:
    f = Fixture()
    f.service._targets = ConnectorTargetCatalog(f.entries)
    with f.client() as client:
        response = client.get("/api/v1/connector-environment-bindings/targets")
    assert response.status_code == 200 and response.json()["items"] == []
