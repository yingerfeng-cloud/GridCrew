"""Transactional capability metadata/version storage with existing Audit/Outbox semantics."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict
from typing import cast
from uuid import UUID, uuid4

from gridcrew_application.authorization import ActorContext
from gridcrew_application.platform import (
    AuthorizationDenied,
    InvalidMutation,
    MutationMetadata,
    ResourceConflict,
    ResourceNotFound,
    VersionConflict,
)
from gridcrew_application.registry import (
    NAMES,
    RegistryObjectRecord,
    RegistrySnapshotInvalid,
    version_from_snapshot,
)
from gridcrew_contracts.registry import CreateRegistryObjectRequest, UpdateRegistryObjectRequest
from gridcrew_domain.assembly import AssetKind, AssetScope, AssetVersionReference
from gridcrew_domain.registry import RegistryVersion
from sqlalchemy import select, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridcrew_persistence.change_log import append_change, lock_idempotency, replay_result
from gridcrew_persistence.models import Organization, Principal, Tenant, TenantMembership, Workspace
from gridcrew_persistence.registry_models import (
    Connector,
    ConnectorVersion,
    Skill,
    SkillVersion,
    Tool,
    ToolVersion,
    WorkflowDefinition,
    WorkflowDefinitionVersion,
)

type ObjectModel = Skill | WorkflowDefinition | Tool | Connector
type VersionModel = SkillVersion | WorkflowDefinitionVersion | ToolVersion | ConnectorVersion
OBJECTS: dict[AssetKind, type[ObjectModel]] = {
    AssetKind.SKILL: Skill,
    AssetKind.WORKFLOW: WorkflowDefinition,
    AssetKind.TOOL: Tool,
    AssetKind.CONNECTOR: Connector,
}
VERSIONS: dict[AssetKind, type[VersionModel]] = {
    AssetKind.SKILL: SkillVersion,
    AssetKind.WORKFLOW: WorkflowDefinitionVersion,
    AssetKind.TOOL: ToolVersion,
    AssetKind.CONNECTOR: ConnectorVersion,
}


class SqlRegistryStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    @classmethod
    def from_engine(cls, engine: AsyncEngine) -> SqlRegistryStore:
        return cls(async_sessionmaker(engine, expire_on_commit=False))

    async def list_objects(
        self, tenant_id: UUID, kind: AssetKind
    ) -> tuple[RegistryObjectRecord, ...]:
        cls = OBJECTS[kind]
        async with self._sessions() as session:
            rows = (
                await session.scalars(
                    select(cls).where(cls.tenant_id == tenant_id).order_by(cls.business_key, cls.id)
                )
            ).all()
            return tuple(_record(kind, row) for row in cast(Sequence[ObjectModel], rows))

    async def get_object(
        self, tenant_id: UUID, kind: AssetKind, object_id: UUID
    ) -> RegistryObjectRecord | None:
        cls = OBJECTS[kind]
        async with self._sessions() as session:
            row = cast(
                ObjectModel | None,
                await session.scalar(
                    select(cls).where(cls.tenant_id == tenant_id, cls.id == object_id)
                ),
            )
            return _record(kind, row) if row else None

    async def get_objects(
        self, tenant_id: UUID, keys: tuple[tuple[AssetKind, UUID], ...]
    ) -> tuple[RegistryObjectRecord, ...]:
        if len(keys) > 128 or any(kind not in OBJECTS for kind, _ in keys):
            raise RegistrySnapshotInvalid("Capability batch is invalid")
        records: list[RegistryObjectRecord] = []
        async with self._sessions() as session:
            for kind, cls in OBJECTS.items():
                ids = {object_id for key_kind, object_id in keys if key_kind is kind}
                if not ids:
                    continue
                rows = (
                    await session.scalars(
                        select(cls).where(cls.tenant_id == tenant_id, cls.id.in_(ids))
                    )
                ).all()
                records.extend(_record(kind, row) for row in cast(Sequence[ObjectModel], rows))
        return tuple(records)

    async def scope_is_active(self, scope: AssetScope) -> bool:
        async with self._sessions() as session:
            return await _active_scope(session, scope)

    async def owner_is_active_human(self, tenant_id: UUID, principal_id: UUID) -> bool:
        async with self._sessions() as session:
            return await _active_owner(session, tenant_id, principal_id)

    async def create_object(
        self,
        *,
        context: ActorContext,
        kind: AssetKind,
        payload: CreateRegistryObjectRequest,
        metadata: MutationMetadata,
    ) -> RegistryObjectRecord:
        cls = OBJECTS[kind]
        scope = AssetScope(context.tenant_id, payload.organization_id, payload.workspace_id)
        try:
            async with self._sessions() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                await _guard(session, context, scope, payload.owner_principal_id)
                replay = await replay_result(session, context, metadata, NAMES[kind])
                if replay is not None:
                    return _from_payload(kind, replay)
                model = cls(
                    id=uuid4(),
                    tenant_id=context.tenant_id,
                    organization_id=scope.organization_id,
                    workspace_id=scope.workspace_id,
                    owner_principal_id=payload.owner_principal_id,
                    business_key=payload.business_key,
                    name=payload.name,
                    status="active",
                    revision=1,
                    current_version=None,
                    created_by=context.principal_id,
                    updated_by=context.principal_id,
                )
                session.add(model)
                await session.flush()
                record = _record(kind, model)
                await _change(session, context, metadata, record, _payload(record), None)
                return record
        except IntegrityError as error:
            raise ResourceConflict(
                "Capability identity or scope conflicts with persisted facts"
            ) from error

    async def update_object(
        self,
        *,
        context: ActorContext,
        kind: AssetKind,
        object_id: UUID,
        expected_revision: int,
        payload: UpdateRegistryObjectRequest,
        metadata: MutationMetadata,
    ) -> RegistryObjectRecord:
        cls = OBJECTS[kind]
        async with self._sessions() as session, session.begin():
            await lock_idempotency(session, context, metadata)
            row = cast(
                ObjectModel | None,
                await session.scalar(
                    select(cls)
                    .where(cls.tenant_id == context.tenant_id, cls.id == object_id)
                    .with_for_update()
                ),
            )
            if row is None:
                raise ResourceNotFound("Capability not found")
            previous = _record(kind, row)
            owner = payload.owner_principal_id or row.owner_principal_id
            await _guard(session, context, previous.scope, owner)
            replay = await replay_result(session, context, metadata, NAMES[kind])
            if replay is not None:
                return _from_payload(kind, replay)
            if row.revision != expected_revision:
                raise VersionConflict("Capability revision does not match If-Match")
            if payload.name is not None:
                row.name = payload.name
            if payload.status is not None:
                row.status = payload.status
            row.owner_principal_id = owner
            row.revision += 1
            row.updated_by = context.principal_id
            await session.flush()
            record = _record(kind, row)
            await _change(session, context, metadata, record, _payload(record), _payload(previous))
            return record

    async def list_versions(
        self, tenant_id: UUID, kind: AssetKind, object_id: UUID
    ) -> tuple[RegistryVersion, ...]:
        cls = VERSIONS[kind]
        async with self._sessions() as session:
            parent = cast(
                ObjectModel | None,
                await session.scalar(
                    select(OBJECTS[kind]).where(
                        OBJECTS[kind].tenant_id == tenant_id, OBJECTS[kind].id == object_id
                    )
                ),
            )
            if parent is None or parent.tenant_id != tenant_id:
                return ()
            rows = (
                await session.scalars(
                    select(cls)
                    .where(cls.tenant_id == tenant_id, cls.object_id == object_id)
                    .order_by(cls.version)
                )
            ).all()
            return tuple(_version(kind, row, parent) for row in cast(Sequence[VersionModel], rows))

    async def get_version(
        self, tenant_id: UUID, kind: AssetKind, object_id: UUID, version: int
    ) -> RegistryVersion | None:
        cls = VERSIONS[kind]
        async with self._sessions() as session:
            parent = cast(
                ObjectModel | None,
                await session.scalar(
                    select(OBJECTS[kind]).where(
                        OBJECTS[kind].tenant_id == tenant_id, OBJECTS[kind].id == object_id
                    )
                ),
            )
            if parent is None:
                return None
            row = cast(
                VersionModel | None,
                await session.scalar(
                    select(cls).where(
                        cls.tenant_id == tenant_id,
                        cls.object_id == object_id,
                        cls.version == version,
                    )
                ),
            )
            return _version(kind, row, parent) if row else None

    async def get_versions(
        self, tenant_id: UUID, references: tuple[AssetVersionReference, ...]
    ) -> tuple[RegistryVersion, ...]:
        if len(references) > 128 or any(
            ref.kind not in VERSIONS or ref.scope.tenant_id != tenant_id for ref in references
        ):
            raise RegistrySnapshotInvalid("Capability version batch is invalid")
        values: list[RegistryVersion] = []
        async with self._sessions() as session:
            for kind, cls in VERSIONS.items():
                pins = {(ref.object_id, ref.version) for ref in references if ref.kind is kind}
                if not pins:
                    continue
                parent = OBJECTS[kind]
                rows = (
                    await session.execute(
                        select(cls, parent)
                        .join(
                            parent,
                            (parent.tenant_id == cls.tenant_id) & (parent.id == cls.object_id),
                        )
                        .where(
                            cls.tenant_id == tenant_id,
                            parent.tenant_id == tenant_id,
                            tuple_(cls.object_id, cls.version).in_(pins),
                        )
                    )
                ).all()
                values.extend(
                    _version(kind, version, record)
                    for version, record in cast(Sequence[tuple[VersionModel, ObjectModel]], rows)
                )
        return tuple(values)

    async def create_version(
        self,
        *,
        context: ActorContext,
        value: RegistryVersion,
        expected_revision: int,
        expected_current_version: int,
        metadata: MutationMetadata,
    ) -> RegistryVersion:
        reference = value.reference
        kind, cls = reference.kind, OBJECTS[reference.kind]
        if (
            reference.scope.tenant_id != context.tenant_id
            or reference.version != expected_current_version + 1
        ):
            raise InvalidMutation("Capability version identity is invalid")
        try:
            async with self._sessions() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                parent = cast(
                    ObjectModel | None,
                    await session.scalar(
                        select(cls)
                        .where(cls.tenant_id == context.tenant_id, cls.id == reference.object_id)
                        .with_for_update()
                    ),
                )
                if parent is None:
                    raise ResourceNotFound("Capability not found")
                previous = _record(kind, parent)
                await _guard(session, context, previous.scope, previous.owner_principal_id)
                replay = await replay_result(session, context, metadata, NAMES[kind])
                if replay is not None:
                    return version_from_snapshot(replay["snapshot"], str(replay["checksum"]))  # type: ignore[arg-type]
                if (
                    parent.revision != expected_revision
                    or (parent.current_version or 0) != expected_current_version
                ):
                    raise VersionConflict("Capability revision or current version does not match")
                if parent.status != "active" or previous.scope != reference.scope:
                    raise InvalidMutation(
                        "Capability scope or status no longer permits a new version"
                    )
                for dep in sorted(
                    value.definition.dependencies, key=lambda d: d.reference.identity
                ):
                    dep_cls = OBJECTS.get(dep.reference.kind)
                    if dep_cls is None:
                        raise InvalidMutation("Unsupported capability dependency type")
                    dependency = cast(
                        ObjectModel | None,
                        await session.scalar(
                            select(dep_cls)
                            .where(
                                dep_cls.tenant_id == context.tenant_id,
                                dep_cls.id == dep.reference.object_id,
                            )
                            .with_for_update(read=True)
                        ),
                    )
                    if dependency is None or dependency.status != "active":
                        raise InvalidMutation("Capability dependency is no longer active")
                model = VERSIONS[kind](
                    tenant_id=context.tenant_id,
                    object_id=reference.object_id,
                    version=reference.version,
                    schema_version=reference.schema_version,
                    snapshot=value.snapshot_payload(),
                    checksum=reference.checksum,
                    created_by=context.principal_id,
                )
                session.add(model)
                await session.flush()
                parent.current_version = reference.version
                parent.revision += 1
                parent.updated_by = context.principal_id
                await session.flush()
                record = _record(kind, parent)
                await _change(
                    session,
                    context,
                    metadata,
                    record,
                    {"snapshot": value.snapshot_payload(), "checksum": reference.checksum},
                    _payload(previous),
                )
                return value
        except IntegrityError as error:
            raise ResourceConflict("Capability version conflicts with persisted facts") from error


async def _active_scope(session: AsyncSession, scope: AssetScope, *, lock: bool = False) -> bool:
    query = select(Tenant).where(Tenant.id == scope.tenant_id, Tenant.status == "active")
    if lock:
        query = query.with_for_update(read=True)
    if await session.scalar(query) is None:
        return False
    if scope.organization_id is not None:
        org = select(Organization).where(
            Organization.tenant_id == scope.tenant_id,
            Organization.id == scope.organization_id,
            Organization.status == "active",
        )
        if await session.scalar(org.with_for_update(read=True) if lock else org) is None:
            return False
    if scope.workspace_id is not None:
        workspace = select(Workspace).where(
            Workspace.tenant_id == scope.tenant_id,
            Workspace.id == scope.workspace_id,
            Workspace.organization_id == scope.organization_id,
            Workspace.status == "active",
        )
        if (
            await session.scalar(workspace.with_for_update(read=True) if lock else workspace)
            is None
        ):
            return False
    return True


async def _active_owner(
    session: AsyncSession, tenant_id: UUID, principal_id: UUID, *, lock: bool = False
) -> bool:
    query = (
        select(TenantMembership)
        .join(Principal, Principal.id == TenantMembership.principal_id)
        .where(
            TenantMembership.tenant_id == tenant_id,
            TenantMembership.principal_id == principal_id,
            TenantMembership.status == "active",
            Principal.status == "active",
            Principal.actor_type == "human",
        )
    )
    return await session.scalar(query.with_for_update(read=True) if lock else query) is not None


async def _guard(
    session: AsyncSession, context: ActorContext, scope: AssetScope, owner: UUID
) -> None:
    actor = await session.scalar(
        select(TenantMembership)
        .join(Principal, Principal.id == TenantMembership.principal_id)
        .where(
            TenantMembership.id == context.membership_id,
            TenantMembership.tenant_id == context.tenant_id,
            TenantMembership.principal_id == context.principal_id,
            TenantMembership.status == "active",
            Principal.status == "active",
            Principal.actor_type == context.actor_type.value,
        )
        .with_for_update(read=True)
    )
    if actor is None:
        raise AuthorizationDenied("Capability actor membership is no longer active")
    if not await _active_scope(session, scope, lock=True) or not await _active_owner(
        session, context.tenant_id, owner, lock=True
    ):
        raise InvalidMutation("Capability scope or owner is no longer active")


def _record(kind: AssetKind, model: ObjectModel) -> RegistryObjectRecord:
    return RegistryObjectRecord(
        kind,
        model.id,
        model.tenant_id,
        model.organization_id,
        model.workspace_id,
        model.owner_principal_id,
        model.business_key,
        model.name,
        model.status,
        model.revision,
        model.current_version,
    )


def _payload(record: RegistryObjectRecord) -> dict[str, object]:
    return {
        key: (str(value) if isinstance(value, (UUID, AssetKind)) else value)
        for key, value in asdict(record).items()
    }


def _from_payload(kind: AssetKind, payload: dict[str, object]) -> RegistryObjectRecord:
    return RegistryObjectRecord(
        kind,
        UUID(str(payload["id"])),
        UUID(str(payload["tenant_id"])),
        UUID(str(payload["organization_id"])) if payload["organization_id"] else None,
        UUID(str(payload["workspace_id"])) if payload["workspace_id"] else None,
        UUID(str(payload["owner_principal_id"])),
        str(payload["business_key"]),
        str(payload["name"]),
        str(payload["status"]),
        int(str(payload["revision"])),
        int(str(payload["current_version"])) if payload["current_version"] else None,
    )


def _version(kind: AssetKind, model: VersionModel, parent: ObjectModel) -> RegistryVersion:
    value = version_from_snapshot(model.snapshot, model.checksum)
    if (
        value.reference.kind != kind
        or value.reference.object_id != parent.id
        or value.reference.version != model.version
        or value.reference.scope != _record(kind, parent).scope
    ):
        raise RegistrySnapshotInvalid("Persisted capability version identity is invalid")
    return value


async def _change(
    session: AsyncSession,
    context: ActorContext,
    metadata: MutationMetadata,
    record: RegistryObjectRecord,
    result: dict[str, object],
    before: dict[str, object] | None,
) -> None:
    await append_change(
        session,
        context=context,
        metadata=metadata,
        object_type=NAMES[record.kind],
        object_id=record.id,
        object_version=record.revision,
        result=result,
        before=before,
        organization_id=record.organization_id,
        workspace_id=record.workspace_id,
    )
