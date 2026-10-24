"""Concrete knowledge tables, pinned source rows, and transactional reference-only receipts."""

from __future__ import annotations

import hashlib
from typing import cast
from uuid import UUID

from gridcrew_application import ActorContext, InvalidMutation, MutationMetadata, ResourceConflict
from gridcrew_application.authoring import VersionedObjectRecord
from gridcrew_application.knowledge import (
    KnowledgeRecord,
    KnowledgeSnapshotInvalid,
    KnowledgeSourceFact,
    KnowledgeSourceUnavailable,
)
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.knowledge import (
    CreateKnowledgeSnapshotRequest,
    KnowledgeSourceReference,
    ReadPurpose,
    StoredKnowledgeItem,
    StoredKnowledgeSnapshot,
)
from gridcrew_domain.assembly import AssetKind, AssetScope
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridcrew_persistence.change_log import append_change, lock_idempotency, replay_result
from gridcrew_persistence.models import Artifact, ArtifactVersion, Evidence, Workspace
from gridcrew_persistence.registry import _active_owner, _active_scope, _guard
from gridcrew_persistence.registry_models import (
    KnowledgeSnapshot,
    KnowledgeSnapshotItem,
    KnowledgeSnapshotVersion,
)


class SqlKnowledgeStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    @classmethod
    def from_engine(cls, engine: AsyncEngine) -> SqlKnowledgeStore:
        return cls(async_sessionmaker(engine, expire_on_commit=False))

    async def source_fact(
        self, tenant_id: UUID, source: KnowledgeSourceReference
    ) -> KnowledgeSourceFact | None:
        async with self._sessions() as session:
            return await _source(session, tenant_id, source)

    async def scope_is_active(self, scope: AssetScope) -> bool:
        async with self._sessions() as session:
            return await _active_scope(session, scope)

    async def owner_is_active_human(self, tenant_id: UUID, owner: UUID) -> bool:
        async with self._sessions() as session:
            return await _active_owner(session, tenant_id, owner)

    async def get_object(self, tenant_id: UUID, object_id: UUID) -> VersionedObjectRecord | None:
        async with self._sessions() as session:
            stable = await session.scalar(
                select(KnowledgeSnapshot).where(
                    KnowledgeSnapshot.tenant_id == tenant_id, KnowledgeSnapshot.id == object_id
                )
            )
            return _object(stable) if stable is not None else None

    async def get_snapshot(
        self, tenant_id: UUID, object_id: UUID, *, version: int | None = None
    ) -> KnowledgeRecord | None:
        async with self._sessions() as session:
            return await _record(session, tenant_id, object_id, requested_version=version)

    async def list_objects(self, tenant_id: UUID) -> tuple[VersionedObjectRecord, ...]:
        async with self._sessions() as session:
            objects = tuple(
                await session.scalars(
                    select(KnowledgeSnapshot)
                    .where(KnowledgeSnapshot.tenant_id == tenant_id)
                    .order_by(KnowledgeSnapshot.business_key, KnowledgeSnapshot.id)
                )
            )
            return tuple(_object(stable) for stable in objects)

    async def create_snapshot(
        self,
        *,
        context: ActorContext,
        payload: CreateKnowledgeSnapshotRequest,
        snapshot: StoredKnowledgeSnapshot,
        checksum: str,
        metadata: MutationMetadata,
    ) -> KnowledgeRecord:
        meta = payload.metadata
        scope = AssetScope(context.tenant_id, meta.organization_id, meta.workspace_id)
        if (
            snapshot.scope.model_dump(mode="json") != scope.to_payload()
            or snapshot.version != 1
            or snapshot.definition.name != meta.name
            or tuple(
                KnowledgeSourceReference.model_validate(
                    item.model_dump(mode="json", exclude={"data_time"})
                )
                for item in snapshot.definition.items
            )
            != tuple(sorted(payload.sources, key=lambda source: source.item_key))
            or checksum
            != hashlib.sha256(assembly_bytes(snapshot.model_dump(mode="json"))).hexdigest()
        ):
            raise InvalidMutation("Knowledge snapshot does not match its authoring request")
        try:
            async with self._sessions() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                await _guard(session, context, scope, meta.owner_principal_id)
                replay = await replay_result(session, context, metadata, "knowledge_snapshot")
                if replay is not None:
                    record = await _record(
                        session,
                        context.tenant_id,
                        UUID(str(replay["id"])),
                        requested_version=int(str(replay["version"])),
                    )
                    if record is None or record.checksum != replay["checksum"]:
                        raise KnowledgeSnapshotInvalid("Stored knowledge receipt is invalid")
                    return record
                # Lock source facts before creating any stable object or version.
                for item in snapshot.definition.items:
                    fact = await _source(session, context.tenant_id, item, lock=True)
                    if (
                        fact is None
                        or not fact.available
                        or fact.checksum != item.checksum
                        or fact.data_time != item.data_time
                        or not _within(scope, fact.scope)
                    ):
                        raise KnowledgeSourceUnavailable("Knowledge source changed before save")
                stable = KnowledgeSnapshot(
                    id=snapshot.object_id,
                    tenant_id=context.tenant_id,
                    organization_id=meta.organization_id,
                    workspace_id=meta.workspace_id,
                    owner_principal_id=meta.owner_principal_id,
                    business_key=meta.business_key,
                    name=meta.name,
                    status="active",
                    revision=1,
                    current_version=None,
                    created_by=context.principal_id,
                    updated_by=context.principal_id,
                )
                session.add(stable)
                await session.flush()
                session.add(
                    KnowledgeSnapshotVersion(
                        tenant_id=context.tenant_id,
                        object_id=stable.id,
                        version=1,
                        schema_version=1,
                        snapshot=snapshot.model_dump(mode="json"),
                        checksum=checksum,
                        created_by=context.principal_id,
                    )
                )
                await session.flush()
                for item in snapshot.definition.items:
                    session.add(
                        KnowledgeSnapshotItem(
                            tenant_id=context.tenant_id,
                            snapshot_id=stable.id,
                            snapshot_version=1,
                            item_key=item.item_key,
                            artifact_id=item.artifact_id,
                            artifact_version=item.artifact_version,
                            evidence_id=item.evidence_id,
                            checksum=item.checksum,
                            data_time=item.data_time,
                            read_purpose=item.read_purpose,
                        )
                    )
                await session.flush()
                stable.current_version = 1
                await session.flush()
                record = await _record(session, context.tenant_id, stable.id)
                if record is None:
                    raise KnowledgeSnapshotInvalid("Saved knowledge snapshot is unavailable")
                await append_change(
                    session,
                    context=context,
                    metadata=metadata,
                    object_type="knowledge_snapshot",
                    object_id=stable.id,
                    object_version=1,
                    result={"id": str(stable.id), "version": 1, "checksum": checksum},
                    before=None,
                    organization_id=stable.organization_id,
                    workspace_id=stable.workspace_id,
                )
                return record
        except IntegrityError as error:
            raise ResourceConflict(
                "Knowledge identity or source conflicts with stored facts"
            ) from error


def _within(scope: AssetScope, source: AssetScope) -> bool:
    return (
        scope.tenant_id == source.tenant_id
        and source.organization_id in (None, scope.organization_id)
        and source.workspace_id in (None, scope.workspace_id)
    )


async def _source(
    session: AsyncSession,
    tenant_id: UUID,
    source: KnowledgeSourceReference,
    *,
    lock: bool = False,
) -> KnowledgeSourceFact | None:
    if source.kind == "artifact":
        query = (
            select(Artifact, ArtifactVersion, Workspace)
            .join(
                ArtifactVersion,
                (ArtifactVersion.tenant_id == Artifact.tenant_id)
                & (ArtifactVersion.artifact_id == Artifact.id),
            )
            .join(
                Workspace,
                (Workspace.tenant_id == Artifact.tenant_id)
                & (Workspace.id == Artifact.workspace_id),
            )
            .where(
                Artifact.tenant_id == tenant_id,
                Artifact.id == source.artifact_id,
                ArtifactVersion.version == source.artifact_version,
            )
        )
        row = (
            await session.execute(query.with_for_update(read=True) if lock else query)
        ).one_or_none()
        if row is None:
            return None
        artifact, version, workspace = row
        scope = AssetScope(tenant_id, workspace.organization_id, workspace.id)
        return KnowledgeSourceFact(
            scope,
            version.checksum,
            version.created_at,
            artifact.status,
            artifact.status == "active"
            and version.storage_status == "available"
            and version.scan_status == "clean"
            and await _active_scope(session, scope, lock=lock),
        )
    query_evidence = select(Evidence).where(
        Evidence.tenant_id == tenant_id, Evidence.id == source.evidence_id
    )
    # Evidence is immutable. Lock the mutable scope below, rather than requiring
    # UPDATE permission on an append-only row just to read it.
    evidence = await session.scalar(query_evidence)
    if evidence is None:
        return None
    scope = AssetScope(tenant_id, evidence.organization_id, evidence.workspace_id)
    return KnowledgeSourceFact(
        scope,
        evidence.checksum,
        evidence.data_time or evidence.created_at,
        "active",
        evidence.verification_status == "verified"
        and await _active_scope(session, scope, lock=lock),
    )


async def _record(
    session: AsyncSession, tenant_id: UUID, object_id: UUID, *, requested_version: int | None = None
) -> KnowledgeRecord | None:
    stable = await session.scalar(
        select(KnowledgeSnapshot).where(
            KnowledgeSnapshot.tenant_id == tenant_id, KnowledgeSnapshot.id == object_id
        )
    )
    if stable is None:
        return None
    version = await session.scalar(
        select(KnowledgeSnapshotVersion).where(
            KnowledgeSnapshotVersion.tenant_id == tenant_id,
            KnowledgeSnapshotVersion.object_id == object_id,
            KnowledgeSnapshotVersion.version
            == (stable.current_version if requested_version is None else requested_version),
        )
    )
    if version is None:
        if requested_version is not None:
            return None
        raise KnowledgeSnapshotInvalid("Knowledge snapshot has no immutable version")
    rows = await session.scalars(
        select(KnowledgeSnapshotItem)
        .where(
            KnowledgeSnapshotItem.tenant_id == tenant_id,
            KnowledgeSnapshotItem.snapshot_id == object_id,
            KnowledgeSnapshotItem.snapshot_version == version.version,
        )
        .order_by(KnowledgeSnapshotItem.item_key)
    )
    try:
        snapshot = StoredKnowledgeSnapshot.model_validate(version.snapshot)
        items = tuple(
            StoredKnowledgeItem(
                item_key=row.item_key,
                kind="artifact" if row.artifact_id is not None else "evidence",
                artifact_id=row.artifact_id,
                artifact_version=row.artifact_version,
                evidence_id=row.evidence_id,
                checksum=row.checksum,
                data_time=row.data_time,
                read_purpose=cast(ReadPurpose, row.read_purpose),
            )
            for row in rows
        )
        if (
            snapshot.definition.items != items
            or snapshot.version != version.version
            or version.schema_version != 1
            or assembly_bytes(version.snapshot) != assembly_bytes(snapshot.model_dump(mode="json"))
        ):
            raise ValueError("knowledge source manifest mismatch")
        return KnowledgeRecord(_object(stable), snapshot, version.checksum)
    except (ValueError, TypeError) as error:
        raise KnowledgeSnapshotInvalid("Persisted knowledge failed integrity checks") from error


def _object(stable: KnowledgeSnapshot) -> VersionedObjectRecord:
    return VersionedObjectRecord(
        AssetKind.KNOWLEDGE_SNAPSHOT,
        stable.id,
        stable.tenant_id,
        stable.organization_id,
        stable.workspace_id,
        stable.owner_principal_id,
        stable.business_key,
        stable.name,
        stable.status,
        stable.revision,
        stable.current_version,
    )
