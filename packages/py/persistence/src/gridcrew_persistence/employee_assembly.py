"""Immutable draft revisions with CAS and reference-only transactional Audit/Outbox."""

from __future__ import annotations

import hashlib
from uuid import UUID, uuid4

from gridcrew_application import (
    ActorContext,
    InvalidMutation,
    MutationMetadata,
    ResourceConflict,
    ResourceNotFound,
)
from gridcrew_application.access_control import PolicyVersionRecord
from gridcrew_application.employee_assembly import (
    AssemblyCandidateHeader,
    AssemblyDraftRecord,
    AssemblyEmployeeSource,
    AssemblySnapshotInvalid,
    CandidatePreparation,
)
from gridcrew_application.platform import VersionConflict
from gridcrew_application.registry_resolution import ResolvedDependency
from gridcrew_contracts.assembly import AssetScopeContract, AssetVersionContract
from gridcrew_contracts.employee_assembly import (
    AssemblyCandidateHistoryView,
    AssemblyCandidateView,
    AssemblyContent,
    AssemblyDraftSnapshot,
    EmployeeIdentitySnapshot,
    assembly_bytes,
)
from gridcrew_domain.assembly import AssetScope
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridcrew_persistence.assembly_models import (
    EmployeeAssemblyDraft,
    EmployeeAssemblyDraftRevision,
    PositionVersion,
)
from gridcrew_persistence.change_log import append_change, lock_idempotency, replay_result
from gridcrew_persistence.execution import _VERSIONED_DEPENDENCIES
from gridcrew_persistence.models import (
    Base,
    DigitalEmployee,
    EmployeeRelease,
    Position,
    PositionTemplateVersion,
    Principal,
)
from gridcrew_persistence.position_blueprints import read_blueprint
from gridcrew_persistence.registry import _guard
from gridcrew_persistence.runtime_policies import _permission


class SqlAssemblyDraftStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    @classmethod
    def from_engine(cls, engine: AsyncEngine) -> SqlAssemblyDraftStore:
        return cls(async_sessionmaker(engine, expire_on_commit=False))

    async def candidate_header(
        self, tenant_id: UUID, release_id: UUID
    ) -> AssemblyCandidateHeader | None:
        async with self._sessions() as session:
            values = await _candidate_headers(session, tenant_id, release_id=release_id)
            return values[0] if values else None

    async def candidate_headers(
        self, tenant_id: UUID, employee_id: UUID
    ) -> tuple[AssemblyCandidateHeader, ...]:
        async with self._sessions() as session:
            return await _candidate_headers(session, tenant_id, employee_id=employee_id)

    async def candidate_history(
        self, tenant_id: UUID, release_id: UUID
    ) -> AssemblyCandidateHistoryView | None:
        from gridcrew_persistence.assembly_candidates import candidate_history

        async with self._sessions() as session:
            return await candidate_history(session, tenant_id, release_id)

    async def position_dependency(
        self, tenant_id: UUID, ref: AssetVersionContract
    ) -> ResolvedDependency | None:
        from gridcrew_persistence.assembly_candidates import position_dependency

        async with self._sessions() as session:
            return await position_dependency(session, tenant_id, ref)

    async def candidate_receipt(
        self, context: ActorContext, metadata: MutationMetadata
    ) -> AssemblyCandidateView | None:
        from gridcrew_persistence.assembly_candidates import candidate_receipt

        async with self._sessions() as session:
            return await candidate_receipt(session, context, metadata)

    async def create_candidate(
        self,
        *,
        context: ActorContext,
        source: AssemblyEmployeeSource,
        prepared: CandidatePreparation,
        metadata: MutationMetadata,
    ) -> AssemblyCandidateView:
        from gridcrew_persistence.assembly_candidates import create_candidate

        try:
            async with self._sessions() as session, session.begin():
                return await create_candidate(session, context, source, prepared, metadata)
        except IntegrityError as error:
            raise ResourceConflict(
                "Candidate conflicts with immutable source or isolation facts"
            ) from error

    async def employee_source(
        self, tenant_id: UUID, employee_id: UUID
    ) -> AssemblyEmployeeSource | None:
        async with self._sessions() as session:
            return await _source(session, tenant_id, employee_id)

    async def permission_version(
        self, tenant_id: UUID, ref: AssetVersionContract
    ) -> PolicyVersionRecord | None:
        async with self._sessions() as session:
            return await _permission(session, tenant_id, ref)

    async def position_reference(self, tenant_id: UUID, ref: AssetVersionContract) -> bool:
        async with self._sessions() as session:
            row = await session.scalar(
                select(PositionVersion).where(
                    PositionVersion.tenant_id == tenant_id,
                    PositionVersion.object_id == ref.object_id,
                    PositionVersion.version == ref.version,
                )
            )
            if row is None:
                return False
            _position(row)
            return (
                row.checksum == ref.checksum
                and ref.scope.tenant_id == tenant_id
                and ref.scope.organization_id == UUID(str(row.snapshot["organization_id"]))
                and ref.scope.workspace_id is None
                and ref.schema_version == 1
            )

    async def get_draft(self, tenant_id: UUID, draft_id: UUID) -> AssemblyDraftRecord | None:
        async with self._sessions() as session:
            return await _draft(session, tenant_id, draft_id)

    async def list_drafts(
        self, tenant_id: UUID, employee_id: UUID
    ) -> tuple[AssemblyDraftRecord, ...]:
        async with self._sessions() as session:
            ids = await session.scalars(
                select(EmployeeAssemblyDraft.id)
                .where(
                    EmployeeAssemblyDraft.tenant_id == tenant_id,
                    EmployeeAssemblyDraft.employee_id == employee_id,
                )
                .order_by(EmployeeAssemblyDraft.id)
            )
            result = []
            for draft_id in ids:
                record = await _draft(session, tenant_id, draft_id)
                if record is not None:
                    result.append(record)
            return tuple(result)

    async def create_draft(
        self,
        *,
        context: ActorContext,
        source: AssemblyEmployeeSource,
        content: AssemblyContent,
        metadata: MutationMetadata,
    ) -> AssemblyDraftRecord:
        try:
            async with self._sessions() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                locked = await _locked_source(session, context, source)
                replay = await replay_result(session, context, metadata, "employee_assembly_draft")
                if replay is not None:
                    return await _replay(session, context, replay)
                draft = EmployeeAssemblyDraft(
                    id=uuid4(),
                    tenant_id=context.tenant_id,
                    employee_id=source.identity.employee_id,
                    organization_id=source.scope.organization_id,
                    owner_principal_id=locked.identity.owner_principal_id,
                    current_revision=None,
                    created_by=context.principal_id,
                    updated_by=context.principal_id,
                )
                session.add(draft)
                await session.flush()
                record = await _revision(session, context, draft, locked, content, 1)
                await _change(session, context, metadata, record, None)
                return record
        except IntegrityError as error:
            raise ResourceConflict(
                "Draft identity or reference conflicts with persisted facts"
            ) from error

    async def update_draft(
        self,
        *,
        context: ActorContext,
        source: AssemblyEmployeeSource,
        draft_id: UUID,
        expected_revision: int,
        content: AssemblyContent,
        metadata: MutationMetadata,
    ) -> AssemblyDraftRecord:
        try:
            async with self._sessions() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                # Shared employee/source locks precede draft locks for a stable lock order.
                locked = await _locked_source(session, context, source)
                draft = await session.scalar(
                    select(EmployeeAssemblyDraft)
                    .where(
                        EmployeeAssemblyDraft.tenant_id == context.tenant_id,
                        EmployeeAssemblyDraft.id == draft_id,
                    )
                    .with_for_update()
                )
                if draft is None or draft.employee_id != source.identity.employee_id:
                    raise ResourceNotFound("Assembly draft not found")
                replay = await replay_result(session, context, metadata, "employee_assembly_draft")
                if replay is not None:
                    return await _replay(session, context, replay)
                if draft.current_revision != expected_revision:
                    raise VersionConflict("Draft revision does not match If-Match")
                if draft.organization_id != source.scope.organization_id:
                    raise InvalidMutation("Employee moved outside this draft's organization")
                previous = await _draft(session, context.tenant_id, draft.id)
                if previous is None:
                    raise AssemblySnapshotInvalid("Current draft revision is unavailable")
                record = await _revision(
                    session, context, draft, locked, content, expected_revision + 1
                )
                await _change(session, context, metadata, record, _receipt(previous))
                return record
        except IntegrityError as error:
            raise ResourceConflict(
                "Draft revision or reference conflicts with persisted facts"
            ) from error


async def _candidate_headers(
    session: AsyncSession,
    tenant_id: UUID,
    *,
    employee_id: UUID | None = None,
    release_id: UUID | None = None,
) -> tuple[AssemblyCandidateHeader, ...]:
    # Authorize concrete immutable scope and current ownership before reading any body.
    query = (
        select(
            EmployeeRelease.id,
            EmployeeRelease.digital_employee_id,
            EmployeeRelease.release_version,
            EmployeeRelease.status,
            EmployeeAssemblyDraft.organization_id,
            DigitalEmployee.owner_principal_id,
        )
        .join(
            EmployeeAssemblyDraft,
            (EmployeeAssemblyDraft.tenant_id == EmployeeRelease.tenant_id)
            & (EmployeeAssemblyDraft.id == EmployeeRelease.draft_id)
            & (EmployeeAssemblyDraft.employee_id == EmployeeRelease.digital_employee_id),
        )
        .join(
            DigitalEmployee,
            (DigitalEmployee.tenant_id == EmployeeRelease.tenant_id)
            & (DigitalEmployee.id == EmployeeRelease.digital_employee_id),
        )
        .where(EmployeeRelease.tenant_id == tenant_id, EmployeeRelease.source_kind == "assembly")
    )
    if employee_id is not None:
        query = query.where(EmployeeRelease.digital_employee_id == employee_id)
    if release_id is not None:
        query = query.where(EmployeeRelease.id == release_id)
    rows = (
        await session.execute(
            query.order_by(EmployeeRelease.release_version.desc(), EmployeeRelease.id)
        )
    ).all()
    return tuple(
        AssemblyCandidateHeader(
            row.id,
            row.digital_employee_id,
            AssetScope(tenant_id, row.organization_id),
            row.owner_principal_id,
            row.release_version,
            row.status,
        )
        for row in rows
    )


async def _source(
    session: AsyncSession, tenant_id: UUID, employee_id: UUID, *, lock: bool = False
) -> AssemblyEmployeeSource | None:
    query = (
        select(DigitalEmployee, Position, Principal, PositionVersion, PositionTemplateVersion)
        .join(
            Position,
            (Position.tenant_id == DigitalEmployee.tenant_id)
            & (Position.id == DigitalEmployee.position_id),
        )
        .join(Principal, Principal.id == DigitalEmployee.principal_id)
        .join(
            PositionTemplateVersion,
            (PositionTemplateVersion.tenant_id == Position.tenant_id)
            & (PositionTemplateVersion.template_id == Position.template_id)
            & (PositionTemplateVersion.version == Position.template_version),
        )
        .join(
            PositionVersion,
            (PositionVersion.tenant_id == Position.tenant_id)
            & (PositionVersion.object_id == Position.id)
            & (PositionVersion.version == Position.version),
        )
        .where(DigitalEmployee.tenant_id == tenant_id, DigitalEmployee.id == employee_id)
    )
    row = (
        await session.execute(
            query.with_for_update(read=True, of=(DigitalEmployee, Position, Principal))
            if lock
            else query
        )
    ).one_or_none()
    if row is None:
        return None
    employee, position, principal, version, template = row
    _position(version)
    scope = AssetScope(tenant_id, position.organization_id)
    identity = EmployeeIdentitySnapshot(
        employee_id=employee.id,
        principal_id=employee.principal_id,
        owner_principal_id=employee.owner_principal_id,
        business_key=employee.business_key,
        display_name=principal.display_name,
    )
    reference = AssetVersionContract(
        kind="position",
        scope=AssetScopeContract(tenant_id=tenant_id, organization_id=position.organization_id),
        object_id=position.id,
        version=position.version,
        checksum=version.checksum,
    )
    if version.snapshot.get("organization_id") != str(position.organization_id):
        raise AssemblySnapshotInvalid("Current Position scope differs from its version")
    return AssemblyEmployeeSource(
        scope,
        identity,
        employee.version,
        reference,
        employee.status if principal.status == "active" else "disabled",
        position.status,
        read_blueprint(template),
        tuple(str(v) for v in template.responsibilities.get("items", []))
        if template.schema_version == 2
        else (),
    )


def _position(row: PositionVersion) -> None:
    if (
        hashlib.sha256(assembly_bytes(row.snapshot)).hexdigest() != row.checksum
        or row.snapshot.get("tenant_id") != str(row.tenant_id)
        or row.snapshot.get("object_id") != str(row.object_id)
        or row.snapshot.get("version") != row.version
        or row.snapshot.get("schema_version") != 1
    ):
        raise AssemblySnapshotInvalid("Position version failed integrity checks")


async def _locked_source(
    session: AsyncSession, context: ActorContext, source: AssemblyEmployeeSource
) -> AssemblyEmployeeSource:
    if source.scope.tenant_id != context.tenant_id:
        raise InvalidMutation("Draft source belongs to another tenant")
    current = await _source(session, context.tenant_id, source.identity.employee_id, lock=True)
    if current is None:
        raise ResourceNotFound("Employee assembly source not found")
    if current != source:
        raise VersionConflict("Employee identity or Position changed while saving draft")
    if current.employee_status != "active" or current.position_status != "active":
        raise InvalidMutation("Employee or Position is no longer active")
    await _guard(session, context, current.scope, current.identity.owner_principal_id)
    return current


async def _revision(
    session: AsyncSession,
    context: ActorContext,
    draft: EmployeeAssemblyDraft,
    source: AssemblyEmployeeSource,
    content: AssemblyContent,
    number: int,
) -> AssemblyDraftRecord:
    if content.position != source.position:
        raise InvalidMutation("Draft Position is not the current employee Position")
    await _lock_references(session, context, source.scope, content)
    snapshot = AssemblyDraftSnapshot(
        scope=AssetScopeContract(
            tenant_id=context.tenant_id, organization_id=draft.organization_id
        ),
        draft_id=draft.id,
        employee=source.identity,
        revision=number,
        content=content,
    )
    checksum = hashlib.sha256(assembly_bytes(snapshot.model_dump(mode="json"))).hexdigest()
    revision = EmployeeAssemblyDraftRevision(
        tenant_id=context.tenant_id,
        draft_id=draft.id,
        employee_id=draft.employee_id,
        revision=number,
        position_id=content.position.object_id,
        position_version=content.position.version,
        snapshot=snapshot.model_dump(mode="json"),
        checksum=checksum,
        created_by=context.principal_id,
    )
    session.add(revision)
    await session.flush()
    draft.current_revision = number
    draft.owner_principal_id = source.identity.owner_principal_id
    draft.updated_by = context.principal_id
    await session.flush()
    return AssemblyDraftRecord(snapshot, checksum, number, source.identity.owner_principal_id)


async def _lock_references(
    session: AsyncSession, context: ActorContext, scope: AssetScope, content: AssemblyContent
) -> None:
    refs = [*content.permission_policies, *content.environments, *content.knowledge]
    refs.extend(dep.reference for dep in (*content.skills, *content.tools, *content.connectors))
    if content.workflow is not None:
        refs.append(content.workflow.reference)
    for name in ("model_policy", "autonomy_policy", "memory_policy", "data_scope_policy", "prompt"):
        ref = getattr(content, name)
        if ref is not None:
            refs.append(ref)
    for ref in sorted(refs, key=lambda r: (r.kind, str(r.object_id), r.version)):
        if ref.kind == "permission_policy":
            value = await _permission(session, context.tenant_id, ref, lock=True)
            if value is None or value.checksum != ref.checksum:
                raise InvalidMutation("Draft permission version is no longer available")
            continue
        names = _VERSIONED_DEPENDENCIES.get(ref.kind)
        if names is None:
            raise InvalidMutation("Draft contains an unsupported reference")
        stable, version = (Base.metadata.tables[name] for name in names)
        row = (
            await session.execute(
                select(
                    stable.c.status,
                    stable.c.organization_id,
                    stable.c.workspace_id,
                    version.c.checksum,
                    version.c.snapshot,
                    version.c.schema_version,
                )
                .join_from(
                    stable,
                    version,
                    (stable.c.tenant_id == version.c.tenant_id)
                    & (stable.c.id == version.c.object_id),
                )
                .where(
                    version.c.tenant_id == context.tenant_id,
                    version.c.object_id == ref.object_id,
                    version.c.version == ref.version,
                )
                .with_for_update(read=True, of=stable)
            )
        ).one_or_none()
        if (
            row is None
            or row.status != "active"
            or row.checksum != ref.checksum
            or row.organization_id != ref.scope.organization_id
            or row.workspace_id != ref.scope.workspace_id
            or row.schema_version != ref.schema_version
            or ref.scope.tenant_id != context.tenant_id
            or row.workspace_id is not None
            or (row.organization_id is not None and row.organization_id != scope.organization_id)
            or hashlib.sha256(assembly_bytes(row.snapshot)).hexdigest() != ref.checksum
        ):
            raise InvalidMutation("Draft version reference is unavailable or changed during save")


async def _draft(
    session: AsyncSession, tenant_id: UUID, draft_id: UUID, *, revision: int | None = None
) -> AssemblyDraftRecord | None:
    query = (
        select(
            EmployeeAssemblyDraft, EmployeeAssemblyDraftRevision, DigitalEmployee.owner_principal_id
        )
        .join(
            EmployeeAssemblyDraftRevision,
            (EmployeeAssemblyDraftRevision.tenant_id == EmployeeAssemblyDraft.tenant_id)
            & (EmployeeAssemblyDraftRevision.draft_id == EmployeeAssemblyDraft.id)
            & (
                EmployeeAssemblyDraftRevision.revision
                == (revision if revision is not None else EmployeeAssemblyDraft.current_revision)
            ),
        )
        .join(
            DigitalEmployee,
            (DigitalEmployee.tenant_id == EmployeeAssemblyDraft.tenant_id)
            & (DigitalEmployee.id == EmployeeAssemblyDraft.employee_id),
        )
        .where(EmployeeAssemblyDraft.tenant_id == tenant_id, EmployeeAssemblyDraft.id == draft_id)
    )
    row = (await session.execute(query)).one_or_none()
    if row is None:
        return None
    stable, version, owner = row
    try:
        snapshot = AssemblyDraftSnapshot.model_validate(version.snapshot)
        if (
            snapshot.draft_id != stable.id
            or snapshot.scope.tenant_id != tenant_id
            or snapshot.scope.organization_id != stable.organization_id
            or snapshot.employee.employee_id != stable.employee_id
            or snapshot.revision != version.revision
            or snapshot.content.position.object_id != version.position_id
            or snapshot.content.position.version != version.position_version
        ):
            raise ValueError("draft identity")
        return AssemblyDraftRecord(snapshot, version.checksum, version.revision, owner)
    except (TypeError, ValueError) as error:
        raise AssemblySnapshotInvalid("Persisted draft failed integrity checks") from error


def _receipt(record: AssemblyDraftRecord) -> dict[str, object]:
    return {
        "draft_id": str(record.snapshot.draft_id),
        "revision": record.snapshot.revision,
        "checksum": record.checksum,
    }


async def _replay(
    session: AsyncSession, context: ActorContext, value: dict[str, object]
) -> AssemblyDraftRecord:
    record = await _draft(
        session,
        context.tenant_id,
        UUID(str(value["draft_id"])),
        revision=int(str(value["revision"])),
    )
    if record is None or record.checksum != value["checksum"]:
        raise AssemblySnapshotInvalid("Stored draft replay reference is invalid")
    return record


async def _change(
    session: AsyncSession,
    context: ActorContext,
    metadata: MutationMetadata,
    record: AssemblyDraftRecord,
    before: dict[str, object] | None,
) -> None:
    await append_change(
        session,
        context=context,
        metadata=metadata,
        object_type="employee_assembly_draft",
        object_id=record.snapshot.draft_id,
        object_version=record.snapshot.revision,
        result=_receipt(record),
        before=before,
        organization_id=record.snapshot.scope.organization_id,
        workspace_id=None,
    )
