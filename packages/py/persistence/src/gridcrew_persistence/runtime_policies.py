"""Transactional storage for five separate policy tables and append-only versions."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict
from typing import cast
from uuid import UUID, uuid4

from gridcrew_application import (
    ActorContext,
    InvalidMutation,
    MutationMetadata,
    ResourceConflict,
    ResourceNotFound,
)
from gridcrew_application.access_control import PolicyVersionRecord
from gridcrew_application.authoring import VersionedObjectRecord
from gridcrew_application.platform import VersionConflict
from gridcrew_application.runtime_policies import (
    POLICY_NAMES,
    RuntimePolicySnapshotInvalid,
    RuntimePolicyVersionRecord,
    policy_version_from_snapshot,
)
from gridcrew_contracts.assembly import AssetVersionContract
from gridcrew_contracts.runtime_policies import (
    CreateRuntimePolicyObjectRequest,
    DataScopePolicyDefinition,
)
from gridcrew_domain.assembly import AssetKind, AssetScope
from sqlalchemy import insert, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridcrew_persistence.change_log import append_change, lock_idempotency, replay_result
from gridcrew_persistence.models import Base, PermissionPolicy, PermissionPolicyVersion, Workspace
from gridcrew_persistence.registry import _active_owner, _active_scope, _guard

TABLES = {
    AssetKind.MODEL_POLICY: ("model_policies", "model_policy_versions"),
    AssetKind.AUTONOMY_POLICY: ("autonomy_policies", "autonomy_policy_versions"),
    AssetKind.MEMORY_POLICY: ("memory_policies", "memory_policy_versions"),
    AssetKind.DATA_SCOPE_POLICY: ("data_scope_policies", "data_scope_policy_versions"),
    AssetKind.PROMPT: ("prompt_templates", "prompt_template_versions"),
}


class SqlRuntimePolicyStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    @classmethod
    def from_engine(cls, engine: AsyncEngine) -> SqlRuntimePolicyStore:
        return cls(async_sessionmaker(engine, expire_on_commit=False))

    async def list_objects(
        self, tenant_id: UUID, kind: AssetKind
    ) -> tuple[VersionedObjectRecord, ...]:
        table = Base.metadata.tables[TABLES[kind][0]]
        async with self._sessions() as session:
            rows = await session.execute(
                select(table)
                .where(table.c.tenant_id == tenant_id)
                .order_by(table.c.business_key, table.c.id)
            )
            return tuple(_record(kind, dict(row)) for row in rows.mappings())

    async def get_object(
        self, tenant_id: UUID, kind: AssetKind, object_id: UUID
    ) -> VersionedObjectRecord | None:
        table = Base.metadata.tables[TABLES[kind][0]]
        async with self._sessions() as session:
            row = (
                (
                    await session.execute(
                        select(table).where(table.c.tenant_id == tenant_id, table.c.id == object_id)
                    )
                )
                .mappings()
                .one_or_none()
            )
            return _record(kind, dict(row)) if row is not None else None

    async def scope_is_active(self, scope: AssetScope) -> bool:
        async with self._sessions() as session:
            return await _active_scope(session, scope)

    async def owner_is_active_human(self, tenant_id: UUID, principal_id: UUID) -> bool:
        async with self._sessions() as session:
            return await _active_owner(session, tenant_id, principal_id)

    async def workspace_scope(self, tenant_id: UUID, workspace_id: UUID) -> AssetScope | None:
        async with self._sessions() as session:
            row = await session.scalar(
                select(Workspace).where(
                    Workspace.tenant_id == tenant_id,
                    Workspace.id == workspace_id,
                    Workspace.status == "active",
                )
            )
            return AssetScope(tenant_id, row.organization_id, row.id) if row is not None else None

    async def permission_version(
        self, tenant_id: UUID, reference: AssetVersionContract
    ) -> PolicyVersionRecord | None:
        async with self._sessions() as session:
            row = await _permission(session, tenant_id, reference)
            return row

    async def create_object(
        self,
        *,
        context: ActorContext,
        kind: AssetKind,
        payload: CreateRuntimePolicyObjectRequest,
        metadata: MutationMetadata,
    ) -> VersionedObjectRecord:
        table = Base.metadata.tables[TABLES[kind][0]]
        scope = AssetScope(context.tenant_id, payload.organization_id, payload.workspace_id)
        try:
            async with self._sessions() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                await _guard(session, context, scope, payload.owner_principal_id)
                replay = await replay_result(session, context, metadata, POLICY_NAMES[kind])
                if replay is not None:
                    return _record(kind, replay)
                row = (
                    (
                        await session.execute(
                            insert(table)
                            .values(
                                id=uuid4(),
                                tenant_id=context.tenant_id,
                                organization_id=payload.organization_id,
                                workspace_id=payload.workspace_id,
                                owner_principal_id=payload.owner_principal_id,
                                business_key=payload.business_key,
                                name=payload.name,
                                status="active",
                                revision=1,
                                current_version=None,
                                created_by=context.principal_id,
                                updated_by=context.principal_id,
                            )
                            .returning(*table.c)
                        )
                    )
                    .mappings()
                    .one()
                )
                record = _record(kind, dict(row))
                await _change(session, context, metadata, record, _payload(record), None)
                return record
        except IntegrityError as error:
            raise ResourceConflict(
                "Runtime policy identity or scope conflicts with stored facts"
            ) from error

    async def list_versions(
        self, tenant_id: UUID, kind: AssetKind, object_id: UUID
    ) -> tuple[RuntimePolicyVersionRecord, ...]:
        table = Base.metadata.tables[TABLES[kind][1]]
        parent = await self.get_object(tenant_id, kind, object_id)
        if parent is None:
            return ()
        async with self._sessions() as session:
            rows = await session.execute(
                select(table)
                .where(table.c.tenant_id == tenant_id, table.c.object_id == object_id)
                .order_by(table.c.version)
            )
            return tuple(_version(dict(row), parent) for row in rows.mappings())

    async def get_version(
        self, tenant_id: UUID, kind: AssetKind, object_id: UUID, version: int
    ) -> RuntimePolicyVersionRecord | None:
        table = Base.metadata.tables[TABLES[kind][1]]
        parent = await self.get_object(tenant_id, kind, object_id)
        if parent is None:
            return None
        async with self._sessions() as session:
            row = (
                (
                    await session.execute(
                        select(table).where(
                            table.c.tenant_id == tenant_id,
                            table.c.object_id == object_id,
                            table.c.version == version,
                        )
                    )
                )
                .mappings()
                .one_or_none()
            )
            return _version(dict(row), parent) if row is not None else None

    async def create_version(
        self,
        *,
        context: ActorContext,
        value: RuntimePolicyVersionRecord,
        expected_revision: int,
        expected_current_version: int,
        metadata: MutationMetadata,
    ) -> RuntimePolicyVersionRecord:
        body = value.snapshot
        kind = AssetKind(body.kind)
        stable, versions = (Base.metadata.tables[name] for name in TABLES[kind])
        if (
            body.scope.tenant_id != context.tenant_id
            or body.version != expected_current_version + 1
        ):
            raise InvalidMutation("Policy version identity is invalid")
        try:
            async with self._sessions() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                row = (
                    (
                        await session.execute(
                            select(stable)
                            .where(
                                stable.c.tenant_id == context.tenant_id,
                                stable.c.id == body.object_id,
                            )
                            .with_for_update()
                        )
                    )
                    .mappings()
                    .one_or_none()
                )
                if row is None:
                    raise ResourceNotFound("Runtime policy not found")
                parent = _record(kind, dict(row))
                await _guard(session, context, parent.scope, parent.owner_principal_id)
                replay = await replay_result(session, context, metadata, POLICY_NAMES[kind])
                if replay is not None:
                    stored = (
                        (
                            await session.execute(
                                select(versions).where(
                                    versions.c.tenant_id == context.tenant_id,
                                    versions.c.object_id == body.object_id,
                                    versions.c.version == int(str(replay["version"])),
                                )
                            )
                        )
                        .mappings()
                        .one_or_none()
                    )
                    if stored is None or stored["checksum"] != replay["checksum"]:
                        raise RuntimePolicySnapshotInvalid(
                            "Stored policy replay reference is invalid"
                        )
                    return _version(dict(stored), parent)
                if (
                    parent.revision != expected_revision
                    or (parent.current_version or 0) != expected_current_version
                ):
                    raise VersionConflict("Policy revision or current version does not match")
                if parent.status != "active" or parent.scope != AssetScope(
                    body.scope.tenant_id, body.scope.organization_id, body.scope.workspace_id
                ):
                    raise InvalidMutation("Policy scope or status no longer permits a new version")
                if isinstance(body.definition, DataScopePolicyDefinition):
                    for workspace_id in sorted(body.definition.workspace_ids):
                        workspace = await session.scalar(
                            select(Workspace)
                            .where(
                                Workspace.tenant_id == context.tenant_id,
                                Workspace.id == workspace_id,
                            )
                            .with_for_update(read=True)
                        )
                        if (
                            workspace is None
                            or workspace.status != "active"
                            or (
                                parent.organization_id is not None
                                and workspace.organization_id != parent.organization_id
                            )
                            or (
                                parent.workspace_id is not None
                                and workspace.id != parent.workspace_id
                            )
                        ):
                            raise InvalidMutation("Data scope workspace is no longer available")
                    for ref in body.definition.permission_policies:
                        permission = await _permission(session, context.tenant_id, ref, lock=True)
                        if permission is None or permission.checksum != ref.checksum:
                            raise InvalidMutation(
                                "Data scope permission version is no longer available"
                            )
                await session.execute(
                    insert(versions).values(
                        tenant_id=context.tenant_id,
                        object_id=body.object_id,
                        version=body.version,
                        schema_version=1,
                        snapshot=body.model_dump(mode="json"),
                        checksum=value.checksum,
                        created_by=context.principal_id,
                    )
                )
                if isinstance(body.definition, DataScopePolicyDefinition):
                    for ref in body.definition.permission_policies:
                        target = Base.metadata.tables["data_scope_permission_references"]
                        await session.execute(
                            insert(target).values(
                                tenant_id=context.tenant_id,
                                object_id=body.object_id,
                                version=body.version,
                                permission_policy_id=ref.object_id,
                                permission_version=ref.version,
                            )
                        )
                    for workspace_id in body.definition.workspace_ids:
                        workspace_org = await session.scalar(
                            select(Workspace.organization_id).where(
                                Workspace.tenant_id == context.tenant_id,
                                Workspace.id == workspace_id,
                            )
                        )
                        target = Base.metadata.tables["data_scope_workspace_references"]
                        await session.execute(
                            insert(target).values(
                                tenant_id=context.tenant_id,
                                object_id=body.object_id,
                                version=body.version,
                                organization_id=workspace_org,
                                workspace_id=workspace_id,
                            )
                        )
                await session.execute(
                    update(stable)
                    .where(stable.c.tenant_id == context.tenant_id, stable.c.id == body.object_id)
                    .values(
                        current_version=body.version,
                        revision=parent.revision + 1,
                        updated_by=context.principal_id,
                    )
                )
                updated = VersionedObjectRecord(
                    kind,
                    parent.id,
                    parent.tenant_id,
                    parent.organization_id,
                    parent.workspace_id,
                    parent.owner_principal_id,
                    parent.business_key,
                    parent.name,
                    parent.status,
                    parent.revision + 1,
                    body.version,
                )
                await _change(
                    session,
                    context,
                    metadata,
                    updated,
                    {
                        "kind": kind.value,
                        "object_id": str(body.object_id),
                        "version": body.version,
                        "checksum": value.checksum,
                    },
                    _payload(parent),
                )
                return value
        except IntegrityError as error:
            raise ResourceConflict("Policy version conflicts with persisted facts") from error


async def _permission(
    session: AsyncSession, tenant_id: UUID, ref: AssetVersionContract, *, lock: bool = False
) -> PolicyVersionRecord | None:
    if (
        ref.scope.tenant_id != tenant_id
        or ref.scope.organization_id is not None
        or ref.scope.workspace_id is not None
    ):
        return None
    query = select(PermissionPolicyVersion).where(
        PermissionPolicyVersion.tenant_id == tenant_id,
        PermissionPolicyVersion.policy_id == ref.object_id,
        PermissionPolicyVersion.version == ref.version,
        PermissionPolicyVersion.schema_version == ref.schema_version,
    )
    if lock:
        # Versions are append-only and the runtime role cannot UPDATE them,
        # which PostgreSQL also requires for a row lock. Hold the mutable parent.
        query = query.join(
            PermissionPolicy,
            (PermissionPolicy.tenant_id == PermissionPolicyVersion.tenant_id)
            & (PermissionPolicy.id == PermissionPolicyVersion.policy_id),
        ).with_for_update(read=True, of=PermissionPolicy)
    row = await session.scalar(query)
    return (
        PolicyVersionRecord(
            row.policy_id,
            row.version,
            row.effect,
            tuple(row.actions),
            row.conditions,
            row.schema_version,
            row.checksum,
        )
        if row is not None
        else None
    )


def _record(kind: AssetKind, row: Mapping[str, object]) -> VersionedObjectRecord:
    return VersionedObjectRecord(
        kind,
        UUID(str(row["id"])),
        UUID(str(row["tenant_id"])),
        UUID(str(row["organization_id"])) if row["organization_id"] else None,
        UUID(str(row["workspace_id"])) if row["workspace_id"] else None,
        UUID(str(row["owner_principal_id"])),
        str(row["business_key"]),
        str(row["name"]),
        str(row["status"]),
        int(str(row["revision"])),
        int(str(row["current_version"])) if row["current_version"] else None,
    )


def _payload(record: VersionedObjectRecord) -> dict[str, object]:
    return {
        key: str(value) if isinstance(value, (UUID, AssetKind)) else value
        for key, value in asdict(record).items()
    }


def _version(
    row: Mapping[str, object], parent: VersionedObjectRecord
) -> RuntimePolicyVersionRecord:
    value = policy_version_from_snapshot(
        cast(dict[str, object], row["snapshot"]), str(row["checksum"])
    )
    body = value.snapshot
    if (
        body.object_id != parent.id
        or body.kind != parent.kind.value
        or body.version != row["version"]
        or body.scope.tenant_id != parent.tenant_id
        or body.scope.organization_id != parent.organization_id
        or body.scope.workspace_id != parent.workspace_id
    ):
        raise RuntimePolicySnapshotInvalid("Persisted policy version identity does not match")
    return value


async def _change(
    session: AsyncSession,
    context: ActorContext,
    metadata: MutationMetadata,
    record: VersionedObjectRecord,
    result: dict[str, object],
    before: dict[str, object] | None,
) -> None:
    await append_change(
        session,
        context=context,
        metadata=metadata,
        object_type=POLICY_NAMES[record.kind],
        object_id=record.id,
        object_version=record.revision,
        result=result,
        before=before,
        organization_id=record.organization_id,
        workspace_id=record.workspace_id,
    )
