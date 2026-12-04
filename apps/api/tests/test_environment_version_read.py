"""Historical environment read composition with structural stores, not OIDC/SQL proof."""

from dataclasses import replace
from types import SimpleNamespace
from typing import cast
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from gridcrew_api.app import _register_exception_handlers
from gridcrew_api.connector_environment_routes import register_connector_environment_routes
from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationService,
    AuthorizationSnapshot,
    AuthorizationSubject,
    PolicyGrant,
    ResourceNotFound,
    ScopeType,
    policy_checksum,
)
from gridcrew_application.assembly import asset_reference_from_contract
from gridcrew_application.authoring import VersionedObjectRecord
from gridcrew_application.connector_environments import (
    ConnectorEnvironmentInvalid,
    ConnectorEnvironmentRecord,
    ConnectorEnvironmentService,
    ConnectorEnvironmentStore,
)
from gridcrew_application.connector_targets import ConnectorTarget, ConnectorTargetCatalog
from gridcrew_application.policy import Action, AuthorizationReader, SecurityAuditWriter
from gridcrew_application.registry import RegistryService
from gridcrew_contracts.assembly import AssetScopeContract, AssetVersionContract, DependencyContract
from gridcrew_contracts.connector_environments import (
    ProtectedConnectorTarget,
    StoredConnectorEnvironmentDefinition,
    StoredConnectorEnvironmentSnapshot,
)
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import AssetKind, AssetScope, DependencyDescriptor, payload_checksum


class Reader:
    def __init__(self, snapshot: AuthorizationSnapshot) -> None:
        self.snapshot = snapshot

    async def load(self, **_: object) -> AuthorizationSnapshot:
        return self.snapshot


class Audit:
    async def record_denial(self, **_: object) -> None:
        pass


class Fixture:
    def __init__(self) -> None:
        scope = AssetScope(UUID(int=1), UUID(int=2))
        contract_scope = AssetScopeContract(
            tenant_id=scope.tenant_id, organization_id=scope.organization_id
        )
        actor = ActorContext(
            UUID(int=6),
            ActorType.HUMAN,
            AuthenticationMethod.BROWSER_SESSION,
            scope.tenant_id,
            UUID(int=7),
            organization_scope=frozenset({UUID(int=2)}),
            correlation_id="software",
            trace_id="a" * 32,
        )
        actions = (Action.CONNECTOR_READ.value,)
        conditions = {"resource_owner": "actor"}
        grant = PolicyGrant(
            UUID(int=8),
            1,
            "allow",
            actions,
            conditions,
            1,
            policy_checksum(effect="allow", actions=actions, conditions=conditions),
            ScopeType.ORGANIZATION,
            organization_scope=actor.organization_scope,
        )
        self.reader = Reader(AuthorizationSnapshot(actor, (grant,)))
        self.subject = AuthorizationSubject(
            actor.principal_id,
            actor.actor_type,
            actor.authentication_method,
            actor.tenant_id,
            "software-only",
            actor.correlation_id,
            actor.trace_id,
        )
        self.parent = VersionedObjectRecord(
            AssetKind.CONNECTOR_ENVIRONMENT,
            UUID(int=4),
            scope.tenant_id,
            scope.organization_id,
            None,
            actor.principal_id,
            "test.environment",
            "Current metadata",
            "active",
            2,
            2,
        )
        self.dep = DependencyContract(
            reference=AssetVersionContract(
                kind="connector",
                object_id=UUID(int=3),
                version=1,
                scope=contract_scope,
                checksum="a" * 64,
            ),
            binding_id="gridcrew.m3.synthetic.documents.connector.v1",
            implementation_digest="b" * 64,
            input_schema_checksum="c" * 64,
            output_schema_checksum="d" * 64,
        )
        self.versions: dict[int, ConnectorEnvironmentRecord] = {}
        for version in (1, 2):
            target = ConnectorTarget(
                f"test.target.v{version}",
                scope,
                f"http://127.0.0.1:{18080 + version}",
                "env:GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN",
            )
            definition = StoredConnectorEnvironmentDefinition(
                name="Frozen environment",
                connector=self.dep,
                dependencies=(self.dep,),
                target=ProtectedConnectorTarget.model_validate(target.payload()),
                target_checksum=target.checksum,
                endpoint_allowlist_checksum=payload_checksum([target.origin]),
            )
            snapshot = StoredConnectorEnvironmentSnapshot(
                scope=contract_scope,
                object_id=self.parent.id,
                version=version,
                definition=definition,
            )
            self.versions[version] = ConnectorEnvironmentRecord(
                self.parent, snapshot, payload_checksum(snapshot.model_dump(mode="json"))
            )
        self.reads: list[int] = []
        self.connector_reads = 0
        self.connector_denied = False
        self.corrupt = False
        self.service = ConnectorEnvironmentService(
            AuthorizationService(
                cast(AuthorizationReader, self.reader), cast(SecurityAuditWriter, Audit())
            ),
            cast(ConnectorEnvironmentStore, self),
            cast(RegistryService, self),
            ConnectorTargetCatalog(()),
        )

    async def get_object(self, tenant: UUID, identity: UUID) -> VersionedObjectRecord | None:
        return (
            self.parent if tenant == self.parent.tenant_id and identity == self.parent.id else None
        )

    async def get_version(
        self, tenant: UUID, identity: UUID, version: int
    ) -> ConnectorEnvironmentRecord | None:
        self.reads.append(version)
        record = self.versions.get(2 if self.corrupt else version)
        return record if tenant == self.parent.tenant_id and identity == self.parent.id else None

    async def get_object_version(
        self, subject: AuthorizationSubject, kind: AssetKind, identity: UUID, version: int
    ) -> tuple[SimpleNamespace, SimpleNamespace]:
        ref = self.dep.reference
        assert (subject, kind, identity, version) == (
            self.subject,
            AssetKind.CONNECTOR,
            ref.object_id,
            ref.version,
        )
        self.connector_reads += 1
        if self.connector_denied:
            raise AuthorizationDenied("Connector read withdrawn")
        descriptor = DependencyDescriptor(
            asset_reference_from_contract(ref),
            self.dep.binding_id,
            self.dep.implementation_digest,
            self.dep.input_schema_checksum,
            self.dep.output_schema_checksum,
        )
        return SimpleNamespace(id=identity, scope=self.parent.scope), SimpleNamespace(
            descriptor=lambda: descriptor
        )

    def client(self) -> TestClient:
        app = FastAPI()
        app.state.runtime = SimpleNamespace(connector_environments=self.service)
        _register_exception_handlers(app)

        async def subject() -> AuthorizationSubject:
            return self.subject  # Explicit software subject; no OIDC assertion.

        register_connector_environment_routes(app, subject)
        return TestClient(app)


@pytest.mark.asyncio
async def test_exact_old_environment_keeps_old_target_and_current_authorization() -> None:
    fixture = Fixture()
    result = await fixture.service.get_environment_version(fixture.subject, fixture.parent.id, 1)
    assert result.reference.version == 1
    assert result.object.current_version == 2
    assert result.snapshot.definition.target.target_key == "test.target.v1"
    assert fixture.reads == [1, 1]
    assert fixture.connector_reads == 1


@pytest.mark.asyncio
async def test_missing_version_does_not_fall_back_to_current() -> None:
    fixture = Fixture()
    with pytest.raises(ResourceNotFound):
        await fixture.service.get_environment_version(fixture.subject, fixture.parent.id, 3)
    assert fixture.reads == [3]
    assert fixture.connector_reads == 0


@pytest.mark.asyncio
async def test_changed_owner_is_denied_before_historical_body_read() -> None:
    fixture = Fixture()
    fixture.parent = replace(fixture.parent, owner_principal_id=UUID(int=99))
    with pytest.raises(AuthorizationDenied):
        await fixture.service.get_environment_version(fixture.subject, fixture.parent.id, 1)
    assert fixture.reads == []


@pytest.mark.asyncio
async def test_withdrawn_connector_read_denies_historical_environment() -> None:
    fixture = Fixture()
    fixture.connector_denied = True
    with pytest.raises(AuthorizationDenied):
        await fixture.service.get_environment_version(fixture.subject, fixture.parent.id, 1)


@pytest.mark.asyncio
async def test_wrong_stored_version_is_not_returned_under_requested_version() -> None:
    fixture = Fixture()
    fixture.corrupt = True
    with pytest.raises(ConnectorEnvironmentInvalid):
        await fixture.service.get_environment_version(fixture.subject, fixture.parent.id, 1)
    assert fixture.connector_reads == 0


def test_http_history_returns_only_public_view_and_frozen_reference() -> None:
    fixture = Fixture()
    with fixture.client() as client:
        response = client.get(
            f"/api/v1/connector-environment-bindings/{fixture.parent.id}/versions/1"
        )
    assert response.status_code == 200, response.text
    value = response.json()
    assert value["reference"]["version"] == 1
    assert value["current_version"] == 2
    assert value["target_key"] == "test.target.v1"
    assert value["credential_reference_configured"] is True
    assert response.headers["ETag"] == '"2"'
    assert "http://127.0.0.1" not in response.text
    assert "env:GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN" not in response.text
    assert "snapshot" not in value


@pytest.mark.parametrize("version", [0, -1, 2147483648])
def test_invalid_http_versions_are_rejected_before_read(version: int) -> None:
    fixture = Fixture()
    with fixture.client() as client:
        response = client.get(
            f"/api/v1/connector-environment-bindings/{fixture.parent.id}/versions/{version}"
        )
    assert response.status_code == 422
    assert fixture.reads == []


def test_foreign_tenant_has_no_environment_or_historical_body() -> None:
    fixture = Fixture()
    fixture.subject = replace(fixture.subject, tenant_id=UUID(int=99))
    with fixture.client() as client:
        response = client.get(
            f"/api/v1/connector-environment-bindings/{fixture.parent.id}/versions/1"
        )
    assert response.status_code == 404
    assert fixture.reads == []
