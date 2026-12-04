"""Knowledge authoring pins real sources and reauthorizes every subsequent read."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Protocol
from uuid import UUID, uuid4

from gridcrew_contracts.assembly import AssetScopeContract, AssetVersionContract
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.knowledge import (
    CreateKnowledgeSnapshotRequest,
    KnowledgeDefinition,
    KnowledgeSourceReference,
    StoredKnowledgeItem,
    StoredKnowledgeSnapshot,
)
from gridcrew_domain.assembly import AssetKind, AssetScope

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
from gridcrew_application.authoring import VersionedObjectRecord
from gridcrew_application.policy import Action, AuthorizationService, ResourceAttributes, evaluate
from gridcrew_application.registry import _page, _trimmed, _valid_list_grants
from gridcrew_application.registry_resolution import scope_allows


class KnowledgeSnapshotInvalid(PlatformApplicationError):
    code = "GC-KNOWLEDGE-SNAPSHOT-INVALID"
    status_code = 500


class KnowledgeSourceUnavailable(PlatformApplicationError):
    code = "GC-KNOWLEDGE-SOURCE-UNAVAILABLE"
    status_code = 503


@dataclass(frozen=True, slots=True)
class KnowledgeSourceFact:
    scope: AssetScope
    checksum: str
    data_time: datetime
    status: str
    available: bool


@dataclass(frozen=True, slots=True)
class KnowledgeRecord:
    object: VersionedObjectRecord
    snapshot: StoredKnowledgeSnapshot
    checksum: str

    def __post_init__(self) -> None:
        if (
            self.object.kind is not AssetKind.KNOWLEDGE_SNAPSHOT
            or self.snapshot.object_id != self.object.id
            or self.snapshot.scope.model_dump(mode="json") != self.object.scope.to_payload()
            or hashlib.sha256(assembly_bytes(self.snapshot.model_dump(mode="json"))).hexdigest()
            != self.checksum
        ):
            raise ValueError("knowledge identity or checksum mismatch")


class KnowledgeStore(Protocol):
    async def source_fact(
        self, tenant_id: UUID, source: KnowledgeSourceReference
    ) -> KnowledgeSourceFact | None: ...
    async def scope_is_active(self, scope: AssetScope) -> bool: ...
    async def owner_is_active_human(self, tenant_id: UUID, owner: UUID) -> bool: ...
    async def get_object(
        self, tenant_id: UUID, object_id: UUID
    ) -> VersionedObjectRecord | None: ...
    async def get_snapshot(
        self, tenant_id: UUID, object_id: UUID, *, version: int | None = None
    ) -> KnowledgeRecord | None: ...
    async def list_objects(self, tenant_id: UUID) -> tuple[VersionedObjectRecord, ...]: ...
    async def create_snapshot(
        self,
        *,
        context: ActorContext,
        payload: CreateKnowledgeSnapshotRequest,
        snapshot: StoredKnowledgeSnapshot,
        checksum: str,
        metadata: MutationMetadata,
    ) -> KnowledgeRecord: ...


class KnowledgeService:
    def __init__(self, authorization: AuthorizationService, store: KnowledgeStore) -> None:
        self._authorization, self._store = authorization, store

    async def _require(
        self,
        subject: AuthorizationSubject,
        action: Action,
        identity: UUID,
        scope: AssetScope,
        *,
        owner: UUID | None = None,
        status: str = "active",
        resource_type: str = "knowledge_snapshot",
    ) -> tuple[ActorContext, AuthorizationDecision]:
        context, decision = await self._authorization.authorize(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                action.value,
                resource_type,
                identity,
                ResourceScope(scope.tenant_id, scope.organization_id, scope.workspace_id),
            ),
            resource=ResourceAttributes(owner, status),
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if context is None or not decision.allowed:
            raise AuthorizationDenied("The requested knowledge or source action is not allowed")
        return replace(context, trace_parent=subject.trace_parent), decision

    async def _sources(
        self,
        subject: AuthorizationSubject,
        scope: AssetScope,
        sources: tuple[KnowledgeSourceReference, ...],
    ) -> tuple[StoredKnowledgeItem, ...]:
        items = []
        for source in sorted(sources, key=lambda item: item.item_key):
            fact = await self._store.source_fact(subject.tenant_id, source)
            if fact is None:
                raise ResourceNotFound("Knowledge source not found")
            identity = source.artifact_id if source.kind == "artifact" else source.evidence_id
            assert identity is not None  # Strict contract requires the matching source identity.
            await self._require(
                subject,
                Action.ARTIFACT_READ if source.kind == "artifact" else Action.EVIDENCE_READ,
                identity,
                fact.scope,
                status=fact.status,
                resource_type=source.kind,
            )
            if not scope_allows(scope, fact.scope):
                raise InvalidMutation("Knowledge source is outside the snapshot scope")
            if not fact.available or fact.checksum != source.checksum:
                raise KnowledgeSourceUnavailable("Knowledge source is unavailable or changed")
            if isinstance(source, StoredKnowledgeItem) and source.data_time != fact.data_time:
                raise KnowledgeSourceUnavailable("Knowledge source time no longer matches its pin")
            body = source.model_dump(mode="json", exclude={"data_time"})
            items.append(StoredKnowledgeItem.model_validate({**body, "data_time": fact.data_time}))
        return tuple(items)

    async def _read(self, subject: AuthorizationSubject, record: KnowledgeRecord) -> None:
        await self._require(
            subject,
            Action.KNOWLEDGE_SNAPSHOT_READ,
            record.object.id,
            record.object.scope,
            owner=record.object.owner_principal_id,
            status=record.object.status,
        )
        await self._sources(subject, record.object.scope, record.snapshot.definition.items)

    async def get_snapshot(self, subject: AuthorizationSubject, object_id: UUID) -> KnowledgeRecord:
        await self._read_object(subject, object_id)
        record = await self._store.get_snapshot(subject.tenant_id, object_id)
        if record is None:
            raise ResourceNotFound("Knowledge snapshot not found")
        await self._read(subject, record)
        return record

    async def _read_object(self, subject: AuthorizationSubject, object_id: UUID) -> None:
        obj = await self._store.get_object(subject.tenant_id, object_id)
        if obj is None:
            raise ResourceNotFound("Knowledge snapshot not found")
        await self._require(
            subject,
            Action.KNOWLEDGE_SNAPSHOT_READ,
            obj.id,
            obj.scope,
            owner=obj.owner_principal_id,
            status=obj.status,
        )

    async def get_version(
        self, subject: AuthorizationSubject, reference: AssetVersionContract
    ) -> KnowledgeRecord:
        await self._read_object(subject, reference.object_id)
        record = await self._store.get_snapshot(
            subject.tenant_id, reference.object_id, version=reference.version
        )
        if record is None:
            raise ResourceNotFound("Knowledge snapshot version not found")
        await self._read(subject, record)
        if (
            reference.kind != "knowledge_snapshot"
            or reference.scope != record.snapshot.scope
            or reference.version != record.snapshot.version
            or reference.checksum != record.checksum
            or reference.schema_version != 1
        ):
            raise InvalidMutation("Knowledge version reference does not match its source snapshot")
        return record

    async def list_snapshots(
        self, subject: AuthorizationSubject, *, limit: int, cursor: str | None
    ) -> Page[KnowledgeRecord]:
        trusted = await self._authorization.load_trusted_snapshot(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if trusted is None or not _valid_list_grants(trusted, Action.KNOWLEDGE_SNAPSHOT_READ):
            raise AuthorizationDenied("Knowledge collection is not readable")
        visible = []
        for obj in await self._store.list_objects(subject.tenant_id):
            if not evaluate(
                trusted,
                AuthorizationRequest(
                    Action.KNOWLEDGE_SNAPSHOT_READ.value,
                    "knowledge_snapshot",
                    obj.id,
                    ResourceScope(
                        subject.tenant_id,
                        obj.organization_id,
                        obj.workspace_id,
                    ),
                ),
                ResourceAttributes(obj.owner_principal_id, obj.status),
            ).allowed:
                continue
            try:
                record = await self.get_snapshot(subject, obj.id)
            except (
                AuthorizationDenied,
                ResourceNotFound,
                KnowledgeSourceUnavailable,
                InvalidMutation,
            ):
                continue
            visible.append(record)
        page = _page(
            tuple(record.object for record in visible),
            subject=subject,
            kind=AssetKind.KNOWLEDGE_SNAPSHOT,
            limit=limit,
            cursor=cursor,
        )
        lookup = {record.object.id: record for record in visible}
        return Page(tuple(lookup[item.id] for item in page.items), page.total, page.next_cursor)

    async def create_snapshot(
        self,
        subject: AuthorizationSubject,
        payload: CreateKnowledgeSnapshotRequest,
        *,
        idempotency_key: str,
    ) -> KnowledgeRecord:
        meta = payload.metadata
        scope = AssetScope(subject.tenant_id, meta.organization_id, meta.workspace_id)
        context, decision = await self._require(
            subject,
            Action.KNOWLEDGE_SNAPSHOT_MANAGE,
            meta.workspace_id or meta.organization_id or subject.tenant_id,
            scope,
            owner=meta.owner_principal_id,
        )
        _trimmed(meta.name, meta.reason)
        if not await self._store.scope_is_active(
            scope
        ) or not await self._store.owner_is_active_human(
            subject.tenant_id, meta.owner_principal_id
        ):
            raise InvalidMutation("Knowledge target scope or owner is not active")
        items = await self._sources(subject, scope, payload.sources)
        snapshot = StoredKnowledgeSnapshot(
            scope=AssetScopeContract(
                tenant_id=scope.tenant_id,
                organization_id=scope.organization_id,
                workspace_id=scope.workspace_id,
            ),
            object_id=uuid4(),
            version=1,
            definition=KnowledgeDefinition(name=meta.name, items=items),
        )
        checksum = hashlib.sha256(assembly_bytes(snapshot.model_dump(mode="json"))).hexdigest()
        record = await self._store.create_snapshot(
            context=context,
            payload=payload,
            snapshot=snapshot,
            checksum=checksum,
            metadata=mutation_metadata(
                context,
                decision,
                Action.KNOWLEDGE_SNAPSHOT_MANAGE,
                idempotency_key,
                {"operation": "create_knowledge_snapshot", **payload.model_dump(mode="json")},
                reason=meta.reason,
            ),
        )
        await self._require(
            subject,
            Action.KNOWLEDGE_SNAPSHOT_MANAGE,
            record.object.id,
            record.object.scope,
            owner=record.object.owner_principal_id,
            status=record.object.status,
        )
        await self._sources(subject, record.object.scope, record.snapshot.definition.items)
        return record
