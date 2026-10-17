"""Actual environment/Registry/auth services with explicit in-memory persistence ports."""

from dataclasses import replace
from typing import Any, cast
from uuid import UUID, uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from gridcrew_api.app import _register_exception_handlers
from gridcrew_api.connector_environment_routes import register_connector_environment_routes
from gridcrew_api.registry_catalog import server_deployment_catalog
from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationService,
    AuthorizationSnapshot,
    AuthorizationSubject,
    IdempotencyConflict,
    MutationMetadata,
    PolicyGrant,
    ResourceConflict,
    ScopeType,
    policy_checksum,
)
from gridcrew_application.authoring import VersionedObjectRecord
from gridcrew_application.connector_environments import (
    ConnectorEnvironmentRecord,
    ConnectorEnvironmentService,
    ConnectorEnvironmentStore,
)
from gridcrew_application.connector_target_discovery import DiscoverableConnectorTargets
from gridcrew_application.document_publications import PublicationTarget
from gridcrew_application.policy import AuthorizationReader, SecurityAuditWriter
from gridcrew_application.registry import RegistryService, RegistryStore
from gridcrew_contracts.assembly import DependencyContract
from gridcrew_contracts.connector_environments import (
    CreateConnectorEnvironmentRequest,
    StoredConnectorEnvironmentSnapshot,
)
from gridcrew_contracts.document_publications import publication_protocol_schemas
from gridcrew_contracts.registry import RegistryGovernance
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import AssetKind, AssetScope, AssetVersionReference, payload_checksum
from gridcrew_domain.registry import RegistryDefinition, RegistryVersion, canonical_object
from gridcrew_tool_gateway.publication_bindings import publication_bindings


class RegistryRows:
    def __init__(self, parent: VersionedObjectRecord, version: RegistryVersion) -> None:
        self.parent, self.version = parent, version

    async def get_object(
        self, tenant_id: UUID, kind: AssetKind, object_id: UUID
    ) -> VersionedObjectRecord | None:
        return (
            self.parent
            if (tenant_id, kind, object_id)
            == (self.parent.tenant_id, self.parent.kind, self.parent.id)
            else None
        )

    async def get_version(
        self, tenant_id: UUID, kind: AssetKind, object_id: UUID, version: int
    ) -> RegistryVersion | None:
        return (
            self.version
            if (tenant_id, kind, object_id, version)
            == (self.parent.tenant_id, self.parent.kind, self.parent.id, 1)
            else None
        )


class EnvironmentRows:
    """Persistence/CAS/replay stand-in only, not PostgreSQL or transaction acceptance."""

    def __init__(self) -> None:
        self.objects: dict[UUID, VersionedObjectRecord] = {}
        self.records: dict[tuple[UUID, int], ConnectorEnvironmentRecord] = {}
        self.replays: dict[tuple[UUID, UUID, str], tuple[str, UUID, int]] = {}
        self.writes = 0

    async def scope_is_active(self, scope: AssetScope) -> bool:
        return True

    async def owner_is_active_human(self, tenant: UUID, owner: UUID) -> bool:
        return True

    async def get_object(self, tenant: UUID, identity: UUID) -> VersionedObjectRecord | None:
        value = self.objects.get(identity)
        return value if value is not None and value.tenant_id == tenant else None

    async def get_version(
        self, tenant: UUID, identity: UUID, version: int
    ) -> ConnectorEnvironmentRecord | None:
        value = self.records.get((identity, version))
        return (
            replace(value, object=self.objects[identity])
            if value is not None and value.object.tenant_id == tenant
            else None
        )

    async def save_version(
        self,
        *,
        context: ActorContext,
        snapshot: StoredConnectorEnvironmentSnapshot,
        checksum: str,
        metadata: MutationMetadata,
        creation: CreateConnectorEnvironmentRequest | None,
        expected_revision: int,
        expected_current_version: int,
    ) -> ConnectorEnvironmentRecord:
        key = context.tenant_id, context.principal_id, metadata.idempotency_key
        if key in self.replays:
            digest, identity, version = self.replays[key]
            if digest != metadata.request_digest:
                raise IdempotencyConflict("synthetic replay differs")
            previous = await self.get_version(context.tenant_id, identity, version)
            assert previous is not None
            return previous
        old = self.objects.get(snapshot.object_id)
        if creation is not None:
            meta = creation.metadata
            obj = VersionedObjectRecord(
                AssetKind.CONNECTOR_ENVIRONMENT,
                snapshot.object_id,
                snapshot.scope.tenant_id,
                snapshot.scope.organization_id,
                snapshot.scope.workspace_id,
                meta.owner_principal_id,
                meta.business_key,
                meta.name,
                "active",
                1,
                1,
            )
        else:
            if old is None or (old.revision, old.current_version) != (
                expected_revision,
                expected_current_version,
            ):
                raise ResourceConflict("synthetic current revision changed")
            obj = replace(old, revision=old.revision + 1, current_version=snapshot.version)
        result = ConnectorEnvironmentRecord(obj, snapshot, checksum)
        self.objects[obj.id], self.records[obj.id, snapshot.version] = obj, result
        self.replays[key] = metadata.request_digest, obj.id, snapshot.version
        self.writes += 1
        return result


class PublicationEnvironmentFixture:
    def __init__(self) -> None:
        self.scope = AssetScope(uuid4(), uuid4(), uuid4())
        assert self.scope.organization_id is not None and self.scope.workspace_id is not None
        self.actor = ActorContext(
            uuid4(),
            ActorType.HUMAN,
            AuthenticationMethod.BROWSER_SESSION,
            self.scope.tenant_id,
            uuid4(),
            organization_scope=frozenset({self.scope.organization_id}),
            workspace_scope=frozenset({self.scope.workspace_id}),
            correlation_id="synthetic-environment",
            trace_id="a" * 32,
        )
        self.subject = AuthorizationSubject(
            self.actor.principal_id,
            self.actor.actor_type,
            self.actor.authentication_method,
            self.actor.tenant_id,
            "software",
            self.actor.correlation_id,
            self.actor.trace_id,
        )
        self.grant_actions(("connector:read", "connector:manage"))
        self.target = PublicationTarget(
            "publication.target.v1",
            self.scope,
            "http://127.0.0.1:18329",
            "env:GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN",
        )
        binding = publication_bindings()[1]
        inputs, outputs = publication_protocol_schemas()
        definition = RegistryDefinition(
            "Packaged publication connector",
            canonical_object(inputs),
            canonical_object(outputs),
            binding,
            canonical_object(
                RegistryGovernance(
                    summary="Synthetic isolated protocol", maximum_autonomy="L3", risk_level="high"
                ).model_dump(mode="json")
            ),
        )
        identity = uuid4()
        payload = {
            "kind": "connector",
            "scope": self.scope.to_payload(),
            "object_id": str(identity),
            "version": 1,
            "definition": definition.to_payload(),
        }
        version = RegistryVersion(
            AssetVersionReference(
                AssetKind.CONNECTOR, self.scope, identity, 1, payload_checksum(payload)
            ),
            definition,
        )
        parent = VersionedObjectRecord(
            AssetKind.CONNECTOR,
            identity,
            self.scope.tenant_id,
            self.scope.organization_id,
            self.scope.workspace_id,
            self.actor.principal_id,
            "publication.connector",
            "Publication connector",
            "active",
            1,
            1,
        )
        self.registry_rows, self.rows = RegistryRows(parent, version), EnvironmentRows()
        authorization = AuthorizationService(
            cast(AuthorizationReader, self), cast(SecurityAuditWriter, self)
        )
        self.registry = RegistryService(
            authorization, cast(RegistryStore, self.registry_rows), server_deployment_catalog()
        )
        self.service = ConnectorEnvironmentService(
            authorization,
            cast(ConnectorEnvironmentStore, self.rows),
            self.registry,
            DiscoverableConnectorTargets((self.target,)),
        )
        self.connector = DependencyContract.model_validate(version.descriptor().to_payload())

    def grant_actions(self, actions: tuple[str, ...]) -> None:
        conditions = {"resource_owner": "actor"}
        self.snapshot = AuthorizationSnapshot(
            self.actor,
            (
                PolicyGrant(
                    uuid4(),
                    1,
                    "allow",
                    actions,
                    conditions,
                    1,
                    policy_checksum(effect="allow", actions=actions, conditions=conditions),
                    ScopeType.WORKSPACE,
                    organization_scope=self.actor.organization_scope,
                    workspace_scope=self.actor.workspace_scope,
                ),
            ),
        )

    async def load(self, **_: Any) -> AuthorizationSnapshot:
        return self.snapshot

    async def record_denial(self, **_: object) -> None:
        pass

    def body(self) -> dict[str, Any]:
        return {
            "metadata": {
                "business_key": "publication.environment",
                "name": "隔离发布环境",
                "owner_principal_id": str(self.actor.principal_id),
                "organization_id": str(self.scope.organization_id),
                "workspace_id": str(self.scope.workspace_id),
                "reason": "Synthetic environment admission",
            },
            "connector": self.connector.model_dump(mode="json"),
            "target_key": self.target.target_key,
        }

    def client(self) -> TestClient:
        app = FastAPI()
        from types import SimpleNamespace

        app.state.runtime = SimpleNamespace(connector_environments=self.service)

        async def subject() -> AuthorizationSubject:
            return self.subject

        register_connector_environment_routes(app, subject)
        _register_exception_handlers(app)
        return TestClient(app)
