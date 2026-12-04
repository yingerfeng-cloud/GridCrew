"""Private immutable environment bodies with CAS, concrete connector locks, and small receipts."""

from __future__ import annotations

from uuid import UUID

from gridcrew_application import (
    ActorContext,
    InvalidMutation,
    MutationMetadata,
    ResourceConflict,
    ResourceNotFound,
)
from gridcrew_application.authoring import VersionedObjectRecord
from gridcrew_application.connector_environments import (
    ConnectorEnvironmentInvalid,
    ConnectorEnvironmentRecord,
)
from gridcrew_application.platform import VersionConflict
from gridcrew_application.registry import version_from_snapshot
from gridcrew_contracts.connector_environments import (
    CreateConnectorEnvironmentRequest,
    StoredConnectorEnvironmentSnapshot,
)
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_domain.assembly import AssetKind, AssetScope, DependencyDescriptor, payload_checksum
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridcrew_persistence.change_log import append_change, lock_idempotency, replay_result
from gridcrew_persistence.registry import OBJECTS, VERSIONS, _active_owner, _active_scope, _guard
from gridcrew_persistence.registry_models import ConnectorEnvironment, ConnectorEnvironmentBinding


class SqlConnectorEnvironmentStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    @classmethod
    def from_engine(cls, engine: AsyncEngine) -> SqlConnectorEnvironmentStore:
        return cls(async_sessionmaker(engine, expire_on_commit=False))

    async def scope_is_active(self, scope: AssetScope) -> bool:
        async with self._sessions() as session:
            return await _active_scope(session, scope)

    async def owner_is_active_human(self, tenant: UUID, owner: UUID) -> bool:
        async with self._sessions() as session:
            return await _active_owner(session, tenant, owner)

    async def get_object(self, tenant: UUID, identity: UUID) -> VersionedObjectRecord | None:
        async with self._sessions() as session:
            row = await session.scalar(
                select(ConnectorEnvironment).where(
                    ConnectorEnvironment.tenant_id == tenant, ConnectorEnvironment.id == identity
                )
            )
            return _object(row) if row is not None else None

    async def list_objects(self, tenant: UUID) -> tuple[VersionedObjectRecord, ...]:
        async with self._sessions() as session:
            rows = await session.scalars(
                select(ConnectorEnvironment)
                .where(ConnectorEnvironment.tenant_id == tenant)
                .order_by(ConnectorEnvironment.business_key, ConnectorEnvironment.id)
            )
            return tuple(_object(row) for row in rows)

    async def get_version(
        self, tenant: UUID, identity: UUID, version: int
    ) -> ConnectorEnvironmentRecord | None:
        async with self._sessions() as session:
            return await _record(session, tenant, identity, version)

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
        scope = AssetScope(
            snapshot.scope.tenant_id, snapshot.scope.organization_id, snapshot.scope.workspace_id
        )
        if (
            context.tenant_id != scope.tenant_id
            or snapshot.version != expected_current_version + 1
            or (checksum != payload_checksum(snapshot.model_dump(mode="json")))
        ):
            raise InvalidMutation("Environment version identity is invalid")
        try:
            async with self._sessions() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                if creation is not None:
                    meta = creation.metadata
                    if (
                        expected_revision != 0
                        or expected_current_version != 0
                        or snapshot.definition.name != meta.name
                    ):
                        raise InvalidMutation("Environment creation metadata is invalid")
                    await _guard(session, context, scope, meta.owner_principal_id)
                    replay = await replay_result(
                        session, context, metadata, "connector_environment"
                    )
                    if replay is not None:
                        return await _replay(session, context, replay)
                    row: ConnectorEnvironment | None = ConnectorEnvironment(
                        id=snapshot.object_id,
                        tenant_id=context.tenant_id,
                        organization_id=scope.organization_id,
                        workspace_id=scope.workspace_id,
                        owner_principal_id=meta.owner_principal_id,
                        business_key=meta.business_key,
                        name=meta.name,
                        status="active",
                        revision=1,
                        current_version=None,
                        created_by=context.principal_id,
                        updated_by=context.principal_id,
                    )
                    session.add(row)
                    await session.flush()
                else:
                    row = await session.scalar(
                        select(ConnectorEnvironment)
                        .where(
                            ConnectorEnvironment.tenant_id == context.tenant_id,
                            ConnectorEnvironment.id == snapshot.object_id,
                        )
                        .with_for_update()
                    )
                    if row is None:
                        raise ResourceNotFound("Environment not found")
                    await _guard(session, context, _object(row).scope, row.owner_principal_id)
                    replay = await replay_result(
                        session, context, metadata, "connector_environment"
                    )
                    if replay is not None:
                        return await _replay(session, context, replay)
                    if (
                        row.revision != expected_revision
                        or row.current_version != expected_current_version
                    ):
                        raise VersionConflict(
                            "Environment revision or current version does not match"
                        )
                    if row.status != "active" or _object(row).scope != scope:
                        raise InvalidMutation("Environment scope or status changed before save")
                    row.revision += 1
                    row.updated_by = context.principal_id
                if row is None:
                    raise ConnectorEnvironmentInvalid("Environment object is unavailable")
                definition = snapshot.definition
                from gridcrew_application.assembly import asset_reference_from_contract

                dep = definition.connector
                descriptor = DependencyDescriptor(
                    asset_reference_from_contract(dep.reference),
                    dep.binding_id,
                    dep.implementation_digest,
                    dep.input_schema_checksum,
                    dep.output_schema_checksum,
                )
                await _lock_connector_closure(session, scope, descriptor)
                before: dict[str, object] | None = (
                    {"id": str(row.id), "version": row.current_version}
                    if creation is None
                    else None
                )
                session.add(
                    ConnectorEnvironmentBinding(
                        tenant_id=context.tenant_id,
                        object_id=row.id,
                        version=snapshot.version,
                        schema_version=1,
                        snapshot=snapshot.model_dump(mode="json"),
                        checksum=checksum,
                        created_by=context.principal_id,
                        connector_id=dep.reference.object_id,
                        connector_version=dep.reference.version,
                        endpoint_allowlist=list(definition.target.endpoint_allowlist),
                        endpoint_allowlist_checksum=definition.endpoint_allowlist_checksum,
                        credential_ref=definition.target.credential_ref,
                    )
                )
                await session.flush()
                row.current_version = snapshot.version
                await session.flush()
                record = await _record(session, context.tenant_id, row.id, snapshot.version)
                if record is None:
                    raise ConnectorEnvironmentInvalid("Saved environment is unavailable")
                await append_change(
                    session,
                    context=context,
                    metadata=metadata,
                    object_type="connector_environment",
                    object_id=row.id,
                    object_version=snapshot.version,
                    result={"id": str(row.id), "version": snapshot.version, "checksum": checksum},
                    before=before,
                    organization_id=row.organization_id,
                    workspace_id=row.workspace_id,
                )
                return record
        except IntegrityError:
            raise ResourceConflict(
                "Environment identity or version conflicts with stored facts"
            ) from None


async def _lock_connector_closure(
    session: AsyncSession, scope: AssetScope, root: DependencyDescriptor
) -> None:
    pending = [(root, 0)]
    seen: dict[tuple[AssetKind, object, object, int], DependencyDescriptor] = {}
    pins: dict[tuple[AssetKind, object, object], object] = {}
    while pending:
        expected, depth = pending.pop()
        ref = expected.reference
        if depth > 24 or len(seen) >= 128 or ref.kind not in OBJECTS:
            raise InvalidMutation("Environment connector closure is invalid")
        if ref.identity in seen:
            if seen[ref.identity] != expected:
                raise InvalidMutation("Conflicting connector dependency")
            continue
        prior = pins.get(ref.identity[:3])
        if prior is not None and prior != ref:
            raise InvalidMutation("Conflicting connector version pin")
        pins[ref.identity[:3]] = ref
        stable, version = OBJECTS[ref.kind], VERSIONS[ref.kind]
        row = (
            await session.execute(
                select(stable, version)
                .join(
                    version,
                    (stable.tenant_id == version.tenant_id) & (stable.id == version.object_id),
                )
                .where(
                    stable.tenant_id == scope.tenant_id,
                    stable.id == ref.object_id,
                    version.version == ref.version,
                )
                .with_for_update(read=True, of=stable)
            )
        ).one_or_none()
        if row is None:
            raise InvalidMutation("Environment connector dependency is unavailable")
        obj, value = row
        parsed = version_from_snapshot(value.snapshot, value.checksum)
        if (
            parsed.descriptor() != expected
            or obj.status != "active"
            or (
                ref.scope.organization_id not in (None, scope.organization_id)
                or ref.scope.workspace_id not in (None, scope.workspace_id)
            )
        ):
            raise InvalidMutation("Environment connector dependency changed before save")
        seen[ref.identity] = expected
        pending.extend((dep, depth + 1) for dep in parsed.definition.dependencies)


def _object(row: ConnectorEnvironment) -> VersionedObjectRecord:
    return VersionedObjectRecord(
        AssetKind.CONNECTOR_ENVIRONMENT,
        row.id,
        row.tenant_id,
        row.organization_id,
        row.workspace_id,
        row.owner_principal_id,
        row.business_key,
        row.name,
        row.status,
        row.revision,
        row.current_version,
    )


async def _record(
    session: AsyncSession, tenant: UUID, identity: UUID, version: int
) -> ConnectorEnvironmentRecord | None:
    row = (
        await session.execute(
            select(ConnectorEnvironment, ConnectorEnvironmentBinding)
            .join(
                ConnectorEnvironmentBinding,
                (ConnectorEnvironmentBinding.tenant_id == ConnectorEnvironment.tenant_id)
                & (ConnectorEnvironmentBinding.object_id == ConnectorEnvironment.id),
            )
            .where(
                ConnectorEnvironment.tenant_id == tenant,
                ConnectorEnvironment.id == identity,
                ConnectorEnvironmentBinding.version == version,
            )
        )
    ).one_or_none()
    if row is None:
        return None
    stable, value = row
    try:
        snapshot = StoredConnectorEnvironmentSnapshot.model_validate(value.snapshot)
        definition = snapshot.definition
        if (
            snapshot.version != value.version
            or value.schema_version != 1
            or assembly_bytes(value.snapshot) != assembly_bytes(snapshot.model_dump(mode="json"))
            or definition.connector.reference.object_id != value.connector_id
            or definition.connector.reference.version != value.connector_version
            or list(definition.target.endpoint_allowlist) != value.endpoint_allowlist
            or definition.target.credential_ref != value.credential_ref
            or definition.endpoint_allowlist_checksum != value.endpoint_allowlist_checksum
        ):
            raise ValueError("environment concrete frozen columns mismatch")
        return ConnectorEnvironmentRecord(_object(stable), snapshot, value.checksum)
    except (ValueError, TypeError):
        raise ConnectorEnvironmentInvalid("Persisted environment failed integrity checks") from None


async def _replay(
    session: AsyncSession, context: ActorContext, value: dict[str, object]
) -> ConnectorEnvironmentRecord:
    record = await _record(
        session, context.tenant_id, UUID(str(value["id"])), int(str(value["version"]))
    )
    if record is None or record.checksum != value["checksum"]:
        raise ConnectorEnvironmentInvalid("Stored environment receipt is invalid")
    return record
