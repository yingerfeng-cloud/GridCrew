"""Authorized environment revisions over real connector versions and server target enrollment."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Protocol
from uuid import UUID, uuid4

from gridcrew_contracts.assembly import AssetScopeContract, AssetVersionContract, DependencyContract
from gridcrew_contracts.connector_environments import (
    CreateConnectorEnvironmentRequest,
    ProtectedPublicationTarget,
    ReviseConnectorEnvironmentRequest,
    StoredConnectorEnvironmentDefinition,
    StoredConnectorEnvironmentSnapshot,
    protected_target,
)
from gridcrew_domain.assembly import AssetKind, AssetScope, DependencyDescriptor, payload_checksum

from gridcrew_application import (
    ActorContext,
    AuthorizationDecision,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationSubject,
    InvalidMutation,
    MutationMetadata,
    Page,
    PlatformApplicationError,
    ResourceNotFound,
    ResourceScope,
    mutation_metadata,
)
from gridcrew_application.assembly import asset_reference_from_contract
from gridcrew_application.authoring import VersionedObjectRecord
from gridcrew_application.connector_target_discovery import DiscoverableConnectorTargets
from gridcrew_application.connector_targets import ConnectorTarget, ConnectorTargetCatalog
from gridcrew_application.document_publications import PublicationTarget
from gridcrew_application.policy import Action, AuthorizationService, ResourceAttributes, evaluate
from gridcrew_application.registry import RegistryService, _page, _trimmed, _valid_list_grants
from gridcrew_application.registry_resolution import scope_allows


class ConnectorEnvironmentNotReady(PlatformApplicationError):
    code = "GC-CONNECTOR-ENVIRONMENT-NOT-READY"
    status_code = 503


class ConnectorEnvironmentInvalid(PlatformApplicationError):
    code = "GC-CONNECTOR-ENVIRONMENT-INVALID"
    status_code = 500


@dataclass(frozen=True, slots=True)
class ConnectorEnvironmentRecord:
    object: VersionedObjectRecord
    snapshot: StoredConnectorEnvironmentSnapshot
    checksum: str

    def __post_init__(self) -> None:
        if (
            self.object.kind is not AssetKind.CONNECTOR_ENVIRONMENT
            or self.snapshot.object_id != self.object.id
            or self.snapshot.scope.model_dump(mode="json") != self.object.scope.to_payload()
            or payload_checksum(self.snapshot.model_dump(mode="json")) != self.checksum
            or payload_checksum(self.snapshot.definition.target.model_dump(mode="json"))
            != self.snapshot.definition.target_checksum
            or payload_checksum(list(self.snapshot.definition.target.endpoint_allowlist))
            != self.snapshot.definition.endpoint_allowlist_checksum
        ):
            raise ValueError("environment identity, frozen target or checksum mismatch")

    @property
    def reference(self) -> AssetVersionContract:
        return AssetVersionContract(
            kind="connector_environment",
            scope=self.snapshot.scope,
            object_id=self.object.id,
            version=self.snapshot.version,
            checksum=self.checksum,
        )


class ConnectorEnvironmentStore(Protocol):
    async def get_object(self, tenant: UUID, identity: UUID) -> VersionedObjectRecord | None: ...
    async def list_objects(self, tenant: UUID) -> tuple[VersionedObjectRecord, ...]: ...
    async def get_version(
        self, tenant: UUID, identity: UUID, version: int
    ) -> ConnectorEnvironmentRecord | None: ...
    async def scope_is_active(self, scope: AssetScope) -> bool: ...
    async def owner_is_active_human(self, tenant: UUID, owner: UUID) -> bool: ...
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
    ) -> ConnectorEnvironmentRecord: ...


class ConnectorEnvironmentService:
    async def authoring_targets(
        self, subject: AuthorizationSubject, scope: AssetScope
    ) -> tuple[ConnectorTarget, ...]:
        if scope.tenant_id != subject.tenant_id or not await self._store.scope_is_active(scope):
            raise ResourceNotFound("Active target scope not found")
        await self._require(
            subject,
            Action.CONNECTOR_MANAGE,
            scope.workspace_id or scope.organization_id or scope.tenant_id,
            scope,
            subject.principal_id,
            "active",
        )
        if not isinstance(self._targets, DiscoverableConnectorTargets):
            return ()
        return self._targets.scoped_entries(scope)

    def __init__(
        self,
        authorization: AuthorizationService,
        store: ConnectorEnvironmentStore,
        registry: RegistryService,
        targets: ConnectorTargetCatalog,
    ) -> None:
        self._authorization, self._store = authorization, store
        self._registry, self._targets = registry, targets

    async def _require(
        self,
        subject: AuthorizationSubject,
        action: Action,
        identity: UUID,
        scope: AssetScope,
        owner: UUID,
        status: str,
    ) -> tuple[ActorContext, AuthorizationDecision]:
        context, decision = await self._authorization.authorize(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                action.value,
                "connector_environment",
                identity,
                ResourceScope(scope.tenant_id, scope.organization_id, scope.workspace_id),
            ),
            resource=ResourceAttributes(owner, status),
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if context is None or not decision.allowed:
            raise AuthorizationDenied("The requested connector environment action is not allowed")
        return replace(context, trace_parent=subject.trace_parent), decision

    async def _object(
        self, subject: AuthorizationSubject, identity: UUID, action: Action
    ) -> VersionedObjectRecord:
        obj = await self._store.get_object(subject.tenant_id, identity)
        if obj is None:
            raise ResourceNotFound("Connector environment not found")
        await self._require(subject, action, obj.id, obj.scope, obj.owner_principal_id, obj.status)
        return obj

    async def _connector(
        self, subject: AuthorizationSubject, record: ConnectorEnvironmentRecord, *, writing: bool
    ) -> VersionedObjectRecord:
        dep = record.snapshot.definition.connector
        expected = DependencyDescriptor(
            asset_reference_from_contract(dep.reference),
            dep.binding_id,
            dep.implementation_digest,
            dep.input_schema_checksum,
            dep.output_schema_checksum,
        )
        parent, value = await self._registry.get_object_version(
            subject, AssetKind.CONNECTOR, dep.reference.object_id, dep.reference.version
        )
        if value.descriptor() != expected or not scope_allows(record.object.scope, parent.scope):
            raise InvalidMutation("Environment connector version is missing or damaged")
        if writing:
            if parent.status != "active":
                raise InvalidMutation("Environment connector is disabled")
            await self._registry.resolve_dependencies(subject, record.object.scope, (expected,))
            target = self._targets.get(
                record.object.scope, record.snapshot.definition.target.target_key
            )
            if target is None or target.checksum != record.snapshot.definition.target_checksum:
                raise ConnectorEnvironmentNotReady(
                    "Frozen target is not admitted in current configuration"
                )
        return parent

    async def get_version(
        self,
        subject: AuthorizationSubject,
        reference: AssetVersionContract,
        *,
        writing: bool = False,
    ) -> ConnectorEnvironmentRecord:
        record, _ = await self.get_version_with_connector(subject, reference, writing=writing)
        return record

    async def get_version_with_connector(
        self,
        subject: AuthorizationSubject,
        reference: AssetVersionContract,
        *,
        writing: bool = False,
    ) -> tuple[ConnectorEnvironmentRecord, VersionedObjectRecord]:
        await self._object(subject, reference.object_id, Action.CONNECTOR_READ)
        record = await self._store.get_version(
            subject.tenant_id, reference.object_id, reference.version
        )
        if record is None:
            raise ResourceNotFound("Connector environment version not found")
        if record.reference != reference:
            raise InvalidMutation("Environment version reference does not match")
        await self._require(
            subject,
            Action.CONNECTOR_READ,
            record.object.id,
            record.object.scope,
            record.object.owner_principal_id,
            record.object.status,
        )
        if writing and record.object.status != "active":
            raise InvalidMutation("Connector environment is disabled")
        connector = await self._connector(subject, record, writing=writing)
        return record, connector

    async def get_environment(
        self, subject: AuthorizationSubject, identity: UUID
    ) -> ConnectorEnvironmentRecord:
        obj = await self._object(subject, identity, Action.CONNECTOR_READ)
        if obj.current_version is None:
            raise ConnectorEnvironmentNotReady("Environment has no frozen version")
        record = await self._store.get_version(subject.tenant_id, identity, obj.current_version)
        if record is None:
            raise ConnectorEnvironmentInvalid("Current environment version is unavailable")
        return await self.get_version(subject, record.reference)

    async def get_environment_version(
        self, subject: AuthorizationSubject, identity: UUID, version: int
    ) -> ConnectorEnvironmentRecord:
        """Read an exact historical pin with current object and connector authorization."""
        await self._object(subject, identity, Action.CONNECTOR_READ)
        record = await self._store.get_version(subject.tenant_id, identity, version)
        if record is None:
            raise ResourceNotFound("Connector environment version not found")
        if (
            record.object.tenant_id != subject.tenant_id
            or record.snapshot.object_id != identity
            or record.snapshot.version != version
        ):
            raise ConnectorEnvironmentInvalid("Stored environment differs from requested version")
        return await self.get_version(subject, record.reference)

    async def list_environments(
        self, subject: AuthorizationSubject, *, limit: int, cursor: str | None
    ) -> Page[ConnectorEnvironmentRecord]:
        trusted = await self._authorization.load_trusted_snapshot(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if trusted is None or not _valid_list_grants(trusted, Action.CONNECTOR_READ):
            raise AuthorizationDenied("Environment collection is not readable")
        visible = []
        for obj in await self._store.list_objects(subject.tenant_id):
            if not evaluate(
                trusted,
                AuthorizationRequest(
                    Action.CONNECTOR_READ.value,
                    "connector_environment",
                    obj.id,
                    ResourceScope(obj.tenant_id, obj.organization_id, obj.workspace_id),
                ),
                ResourceAttributes(obj.owner_principal_id, obj.status),
            ).allowed:
                continue
            try:
                record = await self.get_environment(subject, obj.id)
            except (AuthorizationDenied, ResourceNotFound, ConnectorEnvironmentNotReady):
                continue
            visible.append(record)
        page = _page(
            tuple(v.object for v in visible),
            subject=subject,
            kind=AssetKind.CONNECTOR_ENVIRONMENT,
            limit=limit,
            cursor=cursor,
        )
        lookup = {v.object.id: v for v in visible}
        return Page(tuple(lookup[v.id] for v in page.items), page.total, page.next_cursor)

    async def _definition(
        self,
        subject: AuthorizationSubject,
        scope: AssetScope,
        name: str,
        connector: DependencyContract,
        target_key: str,
    ) -> StoredConnectorEnvironmentDefinition:
        target = self._targets.get(scope, target_key)
        if target is None:
            raise ConnectorEnvironmentNotReady("Requested target is not admitted for this scope")
        frozen_target = protected_target(target.payload())
        if connector.binding_id != frozen_target.binding_id:
            raise InvalidMutation("Connector does not implement the admitted target profile")
        if not scope_allows(scope, asset_reference_from_contract(connector.reference).scope):
            raise InvalidMutation("Connector is outside the environment scope")
        return StoredConnectorEnvironmentDefinition(
            name=name,
            connector=connector,
            dependencies=(connector,),
            target=frozen_target,
            target_checksum=target.checksum,
            endpoint_allowlist_checksum=payload_checksum([target.origin]),
        )

    async def create_environment(
        self,
        subject: AuthorizationSubject,
        payload: CreateConnectorEnvironmentRequest,
        *,
        idempotency_key: str,
    ) -> ConnectorEnvironmentRecord:
        meta = payload.metadata
        scope = AssetScope(subject.tenant_id, meta.organization_id, meta.workspace_id)
        context, decision = await self._require(
            subject,
            Action.CONNECTOR_MANAGE,
            meta.workspace_id or meta.organization_id or subject.tenant_id,
            scope,
            meta.owner_principal_id,
            "active",
        )
        _trimmed(meta.name, meta.reason)
        if not await self._store.scope_is_active(
            scope
        ) or not await self._store.owner_is_active_human(
            subject.tenant_id, meta.owner_principal_id
        ):
            raise InvalidMutation("Environment scope or owner is inactive")
        snapshot = StoredConnectorEnvironmentSnapshot(
            scope=AssetScopeContract.model_validate(scope.to_payload()),
            object_id=uuid4(),
            version=1,
            definition=await self._definition(
                subject, scope, meta.name, payload.connector, payload.target_key
            ),
        )
        obj = VersionedObjectRecord(
            AssetKind.CONNECTOR_ENVIRONMENT,
            snapshot.object_id,
            subject.tenant_id,
            scope.organization_id,
            scope.workspace_id,
            meta.owner_principal_id,
            meta.business_key,
            meta.name,
            "active",
            1,
            1,
        )
        record = ConnectorEnvironmentRecord(
            obj, snapshot, payload_checksum(snapshot.model_dump(mode="json"))
        )
        await self._connector(subject, record, writing=True)
        result = await self._store.save_version(
            context=context,
            snapshot=snapshot,
            checksum=record.checksum,
            creation=payload,
            expected_revision=0,
            expected_current_version=0,
            metadata=mutation_metadata(
                context,
                decision,
                Action.CONNECTOR_MANAGE,
                idempotency_key,
                {"operation": "create_environment", **payload.model_dump(mode="json")},
                reason=meta.reason,
            ),
        )
        await self._require(
            subject,
            Action.CONNECTOR_MANAGE,
            result.object.id,
            result.object.scope,
            result.object.owner_principal_id,
            result.object.status,
        )
        await self._connector(subject, result, writing=False)
        return result

    async def revise_environment(
        self,
        subject: AuthorizationSubject,
        identity: UUID,
        payload: ReviseConnectorEnvironmentRequest,
        *,
        expected_revision: int,
        idempotency_key: str,
    ) -> ConnectorEnvironmentRecord:
        obj = await self._object(subject, identity, Action.CONNECTOR_MANAGE)
        context, decision = await self._require(
            subject, Action.CONNECTOR_MANAGE, obj.id, obj.scope, obj.owner_principal_id, obj.status
        )
        if (
            obj.status != "active"
            or type(expected_revision) is not int
            or not 1 <= expected_revision <= 2147483646
        ):
            raise InvalidMutation("An active environment and bounded revision are required")
        _trimmed(payload.reason)
        snapshot = StoredConnectorEnvironmentSnapshot(
            scope=AssetScopeContract.model_validate(obj.scope.to_payload()),
            object_id=obj.id,
            version=payload.expected_current_version + 1,
            definition=await self._definition(
                subject, obj.scope, obj.name, payload.connector, payload.target_key
            ),
        )
        record = ConnectorEnvironmentRecord(
            obj, snapshot, payload_checksum(snapshot.model_dump(mode="json"))
        )
        await self._connector(subject, record, writing=True)
        result = await self._store.save_version(
            context=context,
            snapshot=snapshot,
            checksum=record.checksum,
            creation=None,
            expected_revision=expected_revision,
            expected_current_version=payload.expected_current_version,
            metadata=mutation_metadata(
                context,
                decision,
                Action.CONNECTOR_MANAGE,
                idempotency_key,
                {
                    "operation": "revise_environment",
                    "id": str(identity),
                    "expected_revision": expected_revision,
                    **payload.model_dump(mode="json"),
                },
                reason=payload.reason,
            ),
        )
        await self._require(
            subject,
            Action.CONNECTOR_MANAGE,
            result.object.id,
            result.object.scope,
            result.object.owner_principal_id,
            result.object.status,
        )
        await self._connector(subject, result, writing=False)
        return result


def target_from_environment(record: ConnectorEnvironmentRecord) -> ConnectorTarget:
    value = record.snapshot.definition.target
    target_type = (
        PublicationTarget if isinstance(value, ProtectedPublicationTarget) else ConnectorTarget
    )
    return target_type(
        value.target_key,
        AssetScope(value.scope.tenant_id, value.scope.organization_id, value.scope.workspace_id),
        value.endpoint_allowlist[0],
        value.credential_ref,
        value.request_timeout_seconds,
    )
