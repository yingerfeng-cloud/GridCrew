"""Transactional M1 Artifact upload persistence."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import cast
from uuid import UUID, uuid4

from gridcrew_application import (
    ActorContext,
    ArtifactEvidenceLinkRecord,
    ArtifactRecord,
    ArtifactUploadRecord,
    ArtifactVersionRecord,
    AuthenticationMethod,
    EvidenceRecord,
    IdempotencyConflict,
    MutationMetadata,
    ResourceConflict,
    ResourceNotFound,
    ValidatedArtifactUpload,
)
from gridcrew_domain import ActorType
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridcrew_persistence.change_log import append_change, lock_idempotency, replay_result
from gridcrew_persistence.models import (
    AccessRole,
    Artifact,
    ArtifactEvidenceLink,
    ArtifactUpload,
    ArtifactVersion,
    AuditEvent,
    Evidence,
    Principal,
    RoleAssignment,
    Tenant,
    TenantMembership,
    Workspace,
)


class SqlArtifactStore:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    @classmethod
    def from_engine(cls, engine: AsyncEngine) -> SqlArtifactStore:
        return cls(async_sessionmaker(engine, expire_on_commit=False))

    async def load_maintenance_actor(
        self,
        *,
        tenant_id: UUID,
        principal_id: UUID,
        correlation_id: str,
        trace_id: str,
    ) -> ActorContext | None:
        async with self._session_factory() as session:
            row = (
                await session.execute(
                    select(TenantMembership.id, Principal.actor_type)
                    .join(Tenant, Tenant.id == TenantMembership.tenant_id)
                    .join(Principal, Principal.id == TenantMembership.principal_id)
                    .join(
                        RoleAssignment,
                        (RoleAssignment.tenant_id == TenantMembership.tenant_id)
                        & (RoleAssignment.principal_id == TenantMembership.principal_id),
                    )
                    .join(
                        AccessRole,
                        (AccessRole.tenant_id == RoleAssignment.tenant_id)
                        & (AccessRole.id == RoleAssignment.role_id),
                    )
                    .where(
                        TenantMembership.tenant_id == tenant_id,
                        TenantMembership.principal_id == principal_id,
                        TenantMembership.status == "active",
                        Tenant.status == "active",
                        Principal.status == "active",
                        Principal.actor_type == ActorType.HUMAN.value,
                        RoleAssignment.status == "active",
                        RoleAssignment.scope_type == "tenant",
                        AccessRole.status == "active",
                        AccessRole.business_key == "tenant_admin",
                    )
                )
            ).one_or_none()
        if row is None:
            return None
        return ActorContext(
            principal_id=principal_id,
            actor_type=ActorType(row.actor_type),
            authentication_method=AuthenticationMethod.TRUSTED_SYSTEM,
            tenant_id=tenant_id,
            membership_id=row.id,
            policy_versions=("maintenance:artifact-reconcile",),
            correlation_id=correlation_id,
            trace_id=trace_id,
        )

    async def get_reconcilable_upload(
        self, tenant_id: UUID, operation_id: UUID
    ) -> ArtifactUploadRecord | None:
        async with self._session_factory() as session:
            upload = (
                await session.scalars(
                    select(ArtifactUpload).where(
                        ArtifactUpload.tenant_id == tenant_id,
                        ArtifactUpload.operation_id == operation_id,
                    )
                )
            ).one_or_none()
            return await _upload_record(session, upload) if upload else None

    async def complete_reconciled_upload(
        self,
        *,
        context: ActorContext,
        operation_id: UUID,
        expected_checksum: str,
        reason: str,
        now: datetime,
    ) -> ArtifactUploadRecord:
        async with self._session_factory() as session, session.begin():
            upload = (
                await session.scalars(
                    select(ArtifactUpload)
                    .where(
                        ArtifactUpload.tenant_id == context.tenant_id,
                        ArtifactUpload.operation_id == operation_id,
                    )
                    .with_for_update()
                )
            ).one_or_none()
            if upload is None:
                raise ResourceNotFound("artifact upload not found")
            if upload.checksum != expected_checksum:
                raise ResourceConflict("artifact upload checksum does not match operation")
            if upload.state == "committed":
                return await _upload_record(session, upload)
            if upload.state != "pending_storage":
                raise ResourceConflict("artifact upload cannot be reconciled")
            version_number = _metadata_version(upload.requested_metadata)
            version = await session.scalar(
                select(ArtifactVersion)
                .where(
                    ArtifactVersion.tenant_id == context.tenant_id,
                    ArtifactVersion.artifact_id == upload.artifact_id,
                    ArtifactVersion.version == version_number,
                )
                .with_for_update()
            )
            row = (
                await session.execute(
                    select(Artifact, Workspace.organization_id)
                    .join(
                        Workspace,
                        (Workspace.tenant_id == Artifact.tenant_id)
                        & (Workspace.id == Artifact.workspace_id),
                    )
                    .where(
                        Artifact.tenant_id == context.tenant_id,
                        Artifact.id == upload.artifact_id,
                    )
                    .with_for_update()
                )
            ).one_or_none()
            if version is None or row is None:
                raise ResourceConflict("artifact upload references are incomplete")
            artifact, organization_id = row
            version.storage_status = "available"
            upload.state = "committed"
            upload.error_code = None
            if artifact.current_version is None or version_number > artifact.current_version:
                artifact.current_version = version_number
                artifact.updated_by = context.principal_id
            session.add(
                AuditEvent(
                    id=uuid4(),
                    tenant_id=context.tenant_id,
                    organization_id=organization_id,
                    workspace_id=artifact.workspace_id,
                    actor_id=context.principal_id,
                    actor_type=context.actor_type.value,
                    action="artifact:reconcile",
                    object_type="artifact_upload",
                    object_id=upload.id,
                    before_summary={
                        "state": "pending_storage",
                        "storage_status": "pending_storage",
                    },
                    after_summary={"state": "committed", "storage_status": "available"},
                    reason=reason,
                    result="success",
                    policy_versions=list(context.policy_versions),
                    schema_version=1,
                    correlation_id=context.correlation_id,
                    trace_id=context.trace_id,
                    occurred_at=now,
                )
            )
            await session.flush()
            return await _upload_record(session, upload)

    async def workspace_organization(self, tenant_id: UUID, workspace_id: UUID) -> UUID | None:
        async with self._session_factory() as session:
            return cast(
                UUID | None,
                await session.scalar(
                    select(Workspace.organization_id).where(
                        Workspace.tenant_id == tenant_id,
                        Workspace.id == workspace_id,
                        Workspace.status == "active",
                    )
                ),
            )

    async def list_artifacts(
        self, tenant_id: UUID, *, workspace_id: UUID | None = None
    ) -> tuple[ArtifactRecord, ...]:
        statement = (
            select(Artifact, Workspace.organization_id)
            .join(
                Workspace,
                (Workspace.tenant_id == Artifact.tenant_id)
                & (Workspace.id == Artifact.workspace_id),
            )
            .where(Artifact.tenant_id == tenant_id)
            .order_by(Artifact.business_key, Artifact.id)
        )
        if workspace_id is not None:
            statement = statement.where(Artifact.workspace_id == workspace_id)
        async with self._session_factory() as session:
            rows = (await session.execute(statement)).all()
            return tuple(
                _artifact_record(model, organization_id) for model, organization_id in rows
            )

    async def get_artifact(self, tenant_id: UUID, artifact_id: UUID) -> ArtifactRecord | None:
        async with self._session_factory() as session:
            row = (
                await session.execute(
                    select(Artifact, Workspace.organization_id)
                    .join(
                        Workspace,
                        (Workspace.tenant_id == Artifact.tenant_id)
                        & (Workspace.id == Artifact.workspace_id),
                    )
                    .where(Artifact.tenant_id == tenant_id, Artifact.id == artifact_id)
                )
            ).one_or_none()
            return _artifact_record(row[0], row[1]) if row else None

    async def create_artifact(
        self,
        *,
        context: ActorContext,
        workspace_id: UUID,
        business_key: str,
        title: str,
        metadata: MutationMetadata,
    ) -> ArtifactRecord:
        try:
            async with self._session_factory() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                replay = await replay_result(session, context, metadata, "artifact")
                if replay is not None:
                    return _artifact_from_payload(replay)
                organization_id = await session.scalar(
                    select(Workspace.organization_id).where(
                        Workspace.tenant_id == context.tenant_id,
                        Workspace.id == workspace_id,
                        Workspace.status == "active",
                    )
                )
                if organization_id is None:
                    raise ResourceNotFound("workspace not found")
                model = Artifact(
                    id=uuid4(),
                    tenant_id=context.tenant_id,
                    workspace_id=workspace_id,
                    business_key=business_key,
                    title=title,
                    status="active",
                    current_version=None,
                    version=1,
                    created_by=context.principal_id,
                    updated_by=context.principal_id,
                )
                session.add(model)
                await session.flush()
                record = _artifact_record(model, organization_id)
                await append_change(
                    session,
                    context=context,
                    metadata=metadata,
                    object_type="artifact",
                    object_id=model.id,
                    object_version=model.version,
                    result=_artifact_payload(record),
                    before=None,
                    organization_id=organization_id,
                    workspace_id=workspace_id,
                )
                return record
        except IntegrityError as error:
            raise ResourceConflict("artifact conflicts with persisted facts") from error

    async def list_versions(
        self, tenant_id: UUID, artifact_id: UUID
    ) -> tuple[ArtifactVersionRecord, ...]:
        async with self._session_factory() as session:
            models = (
                await session.scalars(
                    select(ArtifactVersion)
                    .where(
                        ArtifactVersion.tenant_id == tenant_id,
                        ArtifactVersion.artifact_id == artifact_id,
                    )
                    .order_by(ArtifactVersion.version)
                )
            ).all()
            return tuple(_version_record(model) for model in models)

    async def get_version(
        self, tenant_id: UUID, artifact_id: UUID, version: int
    ) -> ArtifactVersionRecord | None:
        async with self._session_factory() as session:
            model = await session.scalar(
                select(ArtifactVersion).where(
                    ArtifactVersion.tenant_id == tenant_id,
                    ArtifactVersion.artifact_id == artifact_id,
                    ArtifactVersion.version == version,
                )
            )
            return _version_record(model) if model else None

    async def list_evidence(self, tenant_id: UUID) -> tuple[EvidenceRecord, ...]:
        async with self._session_factory() as session:
            models = (
                await session.scalars(
                    select(Evidence)
                    .where(Evidence.tenant_id == tenant_id)
                    .order_by(Evidence.created_at, Evidence.id)
                )
            ).all()
            return tuple(_evidence_record(model) for model in models)

    async def get_evidence(self, tenant_id: UUID, evidence_id: UUID) -> EvidenceRecord | None:
        async with self._session_factory() as session:
            model = await session.scalar(
                select(Evidence).where(
                    Evidence.tenant_id == tenant_id,
                    Evidence.id == evidence_id,
                )
            )
            return _evidence_record(model) if model else None

    async def create_evidence(
        self,
        *,
        context: ActorContext,
        organization_id: UUID | None,
        workspace_id: UUID | None,
        source_kind: str,
        source: str,
        request_id: str | None,
        service_or_model_version: str | None,
        data_time: datetime | None,
        checksum: str,
        metadata: MutationMetadata,
    ) -> EvidenceRecord:
        try:
            async with self._session_factory() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                replay = await replay_result(session, context, metadata, "evidence")
                if replay is not None:
                    return _evidence_from_payload(replay)
                if workspace_id is not None:
                    persisted_organization = await session.scalar(
                        select(Workspace.organization_id).where(
                            Workspace.tenant_id == context.tenant_id,
                            Workspace.id == workspace_id,
                            Workspace.status == "active",
                        )
                    )
                    if persisted_organization is None or persisted_organization != organization_id:
                        raise ResourceNotFound("workspace not found")
                model = Evidence(
                    id=uuid4(),
                    tenant_id=context.tenant_id,
                    organization_id=organization_id,
                    workspace_id=workspace_id,
                    source_kind=source_kind,
                    source=source,
                    request_id=request_id,
                    service_or_model_version=service_or_model_version,
                    data_time=data_time,
                    checksum=checksum,
                    verification_status="unverified",
                    verification_details={
                        "user_claim": {
                            "source_kind": source_kind,
                            "source": source,
                            "checksum": checksum,
                        },
                        "system_verification": {"status": "not_performed"},
                    },
                    schema_version=1,
                    actor_id=context.principal_id,
                    correlation_id=context.correlation_id,
                    trace_id=context.trace_id,
                )
                session.add(model)
                await session.flush()
                record = _evidence_record(model)
                await append_change(
                    session,
                    context=context,
                    metadata=metadata,
                    object_type="evidence",
                    object_id=model.id,
                    object_version=1,
                    result=_evidence_payload(record),
                    before=None,
                    organization_id=organization_id,
                    workspace_id=workspace_id,
                )
                return record
        except IntegrityError as error:
            raise ResourceConflict("evidence conflicts with persisted facts") from error

    async def get_link(self, tenant_id: UUID, link_id: UUID) -> ArtifactEvidenceLinkRecord | None:
        async with self._session_factory() as session:
            model = await session.scalar(
                select(ArtifactEvidenceLink).where(
                    ArtifactEvidenceLink.tenant_id == tenant_id,
                    ArtifactEvidenceLink.id == link_id,
                )
            )
            return _link_record(model) if model else None

    async def create_link(
        self,
        *,
        context: ActorContext,
        artifact_id: UUID,
        artifact_version: int,
        evidence_id: UUID,
        relation_type: str,
        organization_id: UUID,
        workspace_id: UUID,
        metadata: MutationMetadata,
    ) -> ArtifactEvidenceLinkRecord:
        try:
            async with self._session_factory() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                replay = await replay_result(session, context, metadata, "artifact_evidence_link")
                if replay is not None:
                    return _link_from_payload(replay)
                version_exists = await session.scalar(
                    select(ArtifactVersion.version).where(
                        ArtifactVersion.tenant_id == context.tenant_id,
                        ArtifactVersion.artifact_id == artifact_id,
                        ArtifactVersion.version == artifact_version,
                    )
                )
                evidence_exists = await session.scalar(
                    select(Evidence.id).where(
                        Evidence.tenant_id == context.tenant_id,
                        Evidence.id == evidence_id,
                    )
                )
                if version_exists is None or evidence_exists is None:
                    raise ResourceNotFound("artifact version or evidence not found")
                model = ArtifactEvidenceLink(
                    id=uuid4(),
                    tenant_id=context.tenant_id,
                    artifact_id=artifact_id,
                    artifact_version=artifact_version,
                    evidence_id=evidence_id,
                    relation_type=relation_type,
                    status="active",
                    created_by=context.principal_id,
                    revoked_by=None,
                    revoked_at=None,
                )
                session.add(model)
                await session.flush()
                record = _link_record(model)
                await append_change(
                    session,
                    context=context,
                    metadata=metadata,
                    object_type="artifact_evidence_link",
                    object_id=model.id,
                    object_version=1,
                    result=_link_payload(record),
                    before=None,
                    organization_id=organization_id,
                    workspace_id=workspace_id,
                )
                return record
        except IntegrityError as error:
            raise ResourceConflict(
                "artifact evidence link conflicts with persisted facts"
            ) from error

    async def revoke_link(
        self,
        *,
        context: ActorContext,
        link_id: UUID,
        organization_id: UUID,
        workspace_id: UUID,
        metadata: MutationMetadata,
    ) -> ArtifactEvidenceLinkRecord:
        async with self._session_factory() as session, session.begin():
            await lock_idempotency(session, context, metadata)
            replay = await replay_result(session, context, metadata, "artifact_evidence_link")
            if replay is not None:
                return _link_from_payload(replay)
            model = await session.scalar(
                select(ArtifactEvidenceLink)
                .where(
                    ArtifactEvidenceLink.tenant_id == context.tenant_id,
                    ArtifactEvidenceLink.id == link_id,
                )
                .with_for_update()
            )
            if model is None:
                raise ResourceNotFound("artifact evidence link not found")
            if model.status != "active":
                raise ResourceConflict("artifact evidence link is already revoked")
            before = _link_payload(_link_record(model))
            model.status = "revoked"
            model.revoked_by = context.principal_id
            model.revoked_at = datetime.now(UTC)
            await session.flush()
            record = _link_record(model)
            await append_change(
                session,
                context=context,
                metadata=metadata,
                object_type="artifact_evidence_link",
                object_id=model.id,
                object_version=2,
                result=_link_payload(record),
                before=before,
                organization_id=organization_id,
                workspace_id=workspace_id,
            )
            return record

    async def prepare_upload(
        self,
        *,
        context: ActorContext,
        artifact_id: UUID,
        operation_id: UUID,
        upload: ValidatedArtifactUpload,
        staging_key: str,
        final_key_prefix: str,
        metadata: MutationMetadata,
    ) -> ArtifactUploadRecord:
        try:
            async with self._session_factory() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                existing = await session.scalar(
                    select(ArtifactUpload)
                    .where(
                        ArtifactUpload.tenant_id == context.tenant_id,
                        ArtifactUpload.actor_id == context.principal_id,
                        ArtifactUpload.operation_id == operation_id,
                    )
                    .with_for_update()
                )
                if existing is not None:
                    _validate_upload_retry(existing, artifact_id, metadata.request_digest)
                    return await _upload_record(session, existing)

                artifact = await session.scalar(
                    select(Artifact)
                    .where(
                        Artifact.tenant_id == context.tenant_id,
                        Artifact.id == artifact_id,
                        Artifact.status == "active",
                    )
                    .with_for_update()
                )
                if artifact is None:
                    raise ResourceNotFound("artifact not found")
                organization_id = await session.scalar(
                    select(Workspace.organization_id).where(
                        Workspace.tenant_id == context.tenant_id,
                        Workspace.id == artifact.workspace_id,
                    )
                )
                if organization_id is None:
                    raise ResourceNotFound("artifact workspace not found")
                highest_version = await session.scalar(
                    select(func.max(ArtifactVersion.version)).where(
                        ArtifactVersion.tenant_id == context.tenant_id,
                        ArtifactVersion.artifact_id == artifact.id,
                    )
                )
                next_version = int(highest_version or 0) + 1
                extension = {
                    "text/plain": ".txt",
                    "application/json": ".json",
                    "application/pdf": ".pdf",
                }[upload.media_type]
                final_key = f"{final_key_prefix}/{next_version}/content{extension}"
                evidence_id = uuid4()
                upload_model = ArtifactUpload(
                    id=uuid4(),
                    tenant_id=context.tenant_id,
                    actor_id=context.principal_id,
                    operation_id=operation_id,
                    artifact_id=artifact.id,
                    requested_metadata={
                        "request_digest": metadata.request_digest,
                        "filename": upload.filename,
                        "media_type": upload.media_type,
                        "artifact_version": next_version,
                        "evidence_id": str(evidence_id),
                        "final_key": final_key,
                    },
                    schema_version=1,
                    staging_key=staging_key,
                    state="pending_storage",
                    checksum=upload.checksum,
                    size_bytes=upload.size_bytes,
                    error_code=None,
                )
                version_model = ArtifactVersion(
                    tenant_id=context.tenant_id,
                    artifact_id=artifact.id,
                    version=next_version,
                    object_key=final_key,
                    checksum=upload.checksum,
                    size_bytes=upload.size_bytes,
                    media_type=upload.media_type,
                    storage_status="pending_storage",
                    scan_status="not_scanned",
                    created_by=context.principal_id,
                )
                evidence_model = Evidence(
                    id=evidence_id,
                    tenant_id=context.tenant_id,
                    organization_id=organization_id,
                    workspace_id=artifact.workspace_id,
                    source_kind="user_upload",
                    source=upload.filename,
                    request_id=str(operation_id),
                    service_or_model_version="gridcrew-api:0.0.0",
                    data_time=None,
                    checksum=upload.checksum,
                    verification_status="verified",
                    verification_details={
                        "user_claim": {
                            "filename": upload.filename,
                            "declared_media_type": upload.media_type,
                        },
                        "system_verification": {
                            "checksum_algorithm": "sha256",
                            "size_bytes": upload.size_bytes,
                            "content_type_validated": True,
                            "malware_scan": "not_scanned",
                        },
                    },
                    schema_version=1,
                    actor_id=context.principal_id,
                    correlation_id=context.correlation_id,
                    trace_id=context.trace_id,
                )
                session.add_all((upload_model, version_model, evidence_model))
                await session.flush()
                session.add(
                    ArtifactEvidenceLink(
                        id=uuid4(),
                        tenant_id=context.tenant_id,
                        artifact_id=artifact.id,
                        artifact_version=next_version,
                        evidence_id=evidence_id,
                        relation_type="upload_source",
                        status="active",
                        created_by=context.principal_id,
                        revoked_by=None,
                        revoked_at=None,
                    )
                )
                await session.flush()
                result = await _upload_record(session, upload_model)
                await append_change(
                    session,
                    context=context,
                    metadata=metadata,
                    object_type="artifact_version",
                    object_id=artifact.id,
                    object_version=next_version,
                    result=_upload_payload(result),
                    before=None,
                    organization_id=organization_id,
                    workspace_id=artifact.workspace_id,
                )
                return result
        except IntegrityError as error:
            raise ResourceConflict("artifact upload conflicts with persisted facts") from error

    async def complete_upload(
        self,
        *,
        context: ActorContext,
        operation_id: UUID,
        expected_checksum: str,
    ) -> ArtifactUploadRecord:
        async with self._session_factory() as session, session.begin():
            upload = await _locked_upload(session, context, operation_id)
            if upload.checksum != expected_checksum:
                raise IdempotencyConflict("artifact upload checksum does not match operation")
            if upload.state == "committed":
                return await _upload_record(session, upload)
            if upload.state != "pending_storage":
                raise ResourceConflict("artifact upload cannot be completed from its current state")
            version_number = _metadata_version(upload.requested_metadata)
            version = await session.scalar(
                select(ArtifactVersion)
                .where(
                    ArtifactVersion.tenant_id == context.tenant_id,
                    ArtifactVersion.artifact_id == upload.artifact_id,
                    ArtifactVersion.version == version_number,
                )
                .with_for_update()
            )
            artifact = await session.scalar(
                select(Artifact)
                .where(
                    Artifact.tenant_id == context.tenant_id,
                    Artifact.id == upload.artifact_id,
                )
                .with_for_update()
            )
            if version is None or artifact is None:
                raise ResourceConflict("artifact upload references are incomplete")
            if version.checksum != expected_checksum:
                raise ResourceConflict("artifact version checksum does not match upload")
            version.storage_status = "available"
            upload.state = "committed"
            upload.error_code = None
            if artifact.current_version is None or version_number > artifact.current_version:
                artifact.current_version = version_number
                artifact.updated_by = context.principal_id
            await session.flush()
            return await _upload_record(session, upload)

    async def fail_upload(
        self,
        *,
        context: ActorContext,
        operation_id: UUID,
        error_code: str,
    ) -> None:
        async with self._session_factory() as session, session.begin():
            upload = await _locked_upload(session, context, operation_id)
            if upload.state == "committed":
                raise ResourceConflict("committed artifact upload cannot be failed")
            version_number = _metadata_version(upload.requested_metadata)
            version = await session.scalar(
                select(ArtifactVersion)
                .where(
                    ArtifactVersion.tenant_id == context.tenant_id,
                    ArtifactVersion.artifact_id == upload.artifact_id,
                    ArtifactVersion.version == version_number,
                )
                .with_for_update()
            )
            if version is None:
                raise ResourceConflict("artifact upload version is missing")
            upload.state = "failed"
            upload.error_code = error_code
            version.storage_status = "failed"
            await session.flush()


async def _locked_upload(
    session: AsyncSession, context: ActorContext, operation_id: UUID
) -> ArtifactUpload:
    upload = await session.scalar(
        select(ArtifactUpload)
        .where(
            ArtifactUpload.tenant_id == context.tenant_id,
            ArtifactUpload.actor_id == context.principal_id,
            ArtifactUpload.operation_id == operation_id,
        )
        .with_for_update()
    )
    if upload is None:
        raise ResourceNotFound("artifact upload not found")
    return upload


async def _upload_record(session: AsyncSession, upload: ArtifactUpload) -> ArtifactUploadRecord:
    version_number = _metadata_version(upload.requested_metadata)
    evidence_id = _metadata_uuid(upload.requested_metadata, "evidence_id")
    row = (
        await session.execute(
            select(Artifact, Workspace.organization_id)
            .join(
                Workspace,
                (Workspace.tenant_id == Artifact.tenant_id)
                & (Workspace.id == Artifact.workspace_id),
            )
            .where(
                Artifact.tenant_id == upload.tenant_id,
                Artifact.id == upload.artifact_id,
            )
        )
    ).one_or_none()
    version = await session.scalar(
        select(ArtifactVersion).where(
            ArtifactVersion.tenant_id == upload.tenant_id,
            ArtifactVersion.artifact_id == upload.artifact_id,
            ArtifactVersion.version == version_number,
        )
    )
    evidence = await session.scalar(
        select(Evidence).where(
            Evidence.tenant_id == upload.tenant_id,
            Evidence.id == evidence_id,
        )
    )
    if row is None or version is None or evidence is None or upload.staging_key is None:
        raise ResourceConflict("artifact upload references are incomplete")
    request_digest = upload.requested_metadata.get("request_digest")
    filename = upload.requested_metadata.get("filename")
    if not isinstance(request_digest, str) or not isinstance(filename, str):
        raise ResourceConflict("artifact upload metadata is invalid")
    return ArtifactUploadRecord(
        upload_id=upload.id,
        operation_id=upload.operation_id,
        actor_id=upload.actor_id,
        artifact=_artifact_record(row[0], row[1]),
        artifact_version=_version_record(version),
        evidence=_evidence_record(evidence),
        state=upload.state,
        staging_key=upload.staging_key,
        filename=filename,
        request_digest=request_digest,
    )


def _validate_upload_retry(upload: ArtifactUpload, artifact_id: UUID, request_digest: str) -> None:
    persisted_digest = upload.requested_metadata.get("request_digest")
    if upload.artifact_id != artifact_id or persisted_digest != request_digest:
        raise IdempotencyConflict("Idempotency-Key was already used for another upload")
    if upload.state in {"failed", "aborted"}:
        raise ResourceConflict("artifact upload requires a new Idempotency-Key")


def _metadata_version(metadata: dict[str, object]) -> int:
    value = metadata.get("artifact_version")
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise ResourceConflict("artifact upload version metadata is invalid")
    return value


def _metadata_uuid(metadata: dict[str, object], key: str) -> UUID:
    value = metadata.get(key)
    if not isinstance(value, str):
        raise ResourceConflict("artifact upload identifier metadata is invalid")
    try:
        return UUID(value)
    except ValueError as error:
        raise ResourceConflict("artifact upload identifier metadata is invalid") from error


def _artifact_record(model: Artifact, organization_id: UUID) -> ArtifactRecord:
    return ArtifactRecord(
        id=model.id,
        tenant_id=model.tenant_id,
        organization_id=organization_id,
        workspace_id=model.workspace_id,
        business_key=model.business_key,
        title=model.title,
        status=model.status,
        current_version=model.current_version,
        version=model.version,
    )


def _version_record(model: ArtifactVersion) -> ArtifactVersionRecord:
    return ArtifactVersionRecord(
        artifact_id=model.artifact_id,
        version=model.version,
        object_key=model.object_key,
        checksum=model.checksum,
        size_bytes=model.size_bytes,
        media_type=model.media_type,
        storage_status=model.storage_status,
        scan_status=model.scan_status,
        created_by=model.created_by,
    )


def _evidence_record(model: Evidence) -> EvidenceRecord:
    return EvidenceRecord(
        id=model.id,
        tenant_id=model.tenant_id,
        organization_id=model.organization_id,
        workspace_id=model.workspace_id,
        source_kind=model.source_kind,
        source=model.source,
        request_id=model.request_id,
        service_or_model_version=model.service_or_model_version,
        data_time=model.data_time,
        checksum=model.checksum,
        verification_status=model.verification_status,
        verification_details=model.verification_details,
        schema_version=model.schema_version,
        actor_id=model.actor_id,
        correlation_id=model.correlation_id,
        trace_id=model.trace_id,
        created_at=model.created_at,
    )


def _link_record(model: ArtifactEvidenceLink) -> ArtifactEvidenceLinkRecord:
    return ArtifactEvidenceLinkRecord(
        id=model.id,
        tenant_id=model.tenant_id,
        artifact_id=model.artifact_id,
        artifact_version=model.artifact_version,
        evidence_id=model.evidence_id,
        relation_type=model.relation_type,
        status=model.status,
        created_by=model.created_by,
        revoked_by=model.revoked_by,
        revoked_at=model.revoked_at,
        created_at=model.created_at,
    )


def _artifact_payload(record: ArtifactRecord) -> dict[str, object]:
    return {
        "id": str(record.id),
        "tenant_id": str(record.tenant_id),
        "organization_id": str(record.organization_id),
        "workspace_id": str(record.workspace_id),
        "business_key": record.business_key,
        "title": record.title,
        "status": record.status,
        "current_version": record.current_version,
        "version": record.version,
    }


def _artifact_from_payload(payload: dict[str, object]) -> ArtifactRecord:
    return ArtifactRecord(
        id=UUID(cast(str, payload["id"])),
        tenant_id=UUID(cast(str, payload["tenant_id"])),
        organization_id=UUID(cast(str, payload["organization_id"])),
        workspace_id=UUID(cast(str, payload["workspace_id"])),
        business_key=cast(str, payload["business_key"]),
        title=cast(str, payload["title"]),
        status=cast(str, payload["status"]),
        current_version=cast(int | None, payload["current_version"]),
        version=cast(int, payload["version"]),
    )


def _evidence_payload(record: EvidenceRecord) -> dict[str, object]:
    return {
        "id": str(record.id),
        "tenant_id": str(record.tenant_id),
        "organization_id": str(record.organization_id) if record.organization_id else None,
        "workspace_id": str(record.workspace_id) if record.workspace_id else None,
        "source_kind": record.source_kind,
        "source": record.source,
        "request_id": record.request_id,
        "service_or_model_version": record.service_or_model_version,
        "data_time": record.data_time.isoformat() if record.data_time else None,
        "checksum": record.checksum,
        "verification_status": record.verification_status,
        "verification_details": record.verification_details,
        "schema_version": record.schema_version,
        "actor_id": str(record.actor_id),
        "correlation_id": record.correlation_id,
        "trace_id": record.trace_id,
        "created_at": record.created_at.isoformat(),
    }


def _evidence_from_payload(payload: dict[str, object]) -> EvidenceRecord:
    organization_id = cast(str | None, payload["organization_id"])
    workspace_id = cast(str | None, payload["workspace_id"])
    data_time = cast(str | None, payload["data_time"])
    return EvidenceRecord(
        id=UUID(cast(str, payload["id"])),
        tenant_id=UUID(cast(str, payload["tenant_id"])),
        organization_id=UUID(organization_id) if organization_id else None,
        workspace_id=UUID(workspace_id) if workspace_id else None,
        source_kind=cast(str, payload["source_kind"]),
        source=cast(str, payload["source"]),
        request_id=cast(str | None, payload["request_id"]),
        service_or_model_version=cast(str | None, payload["service_or_model_version"]),
        data_time=datetime.fromisoformat(data_time) if data_time else None,
        checksum=cast(str, payload["checksum"]),
        verification_status=cast(str, payload["verification_status"]),
        verification_details=cast(dict[str, object], payload["verification_details"]),
        schema_version=cast(int, payload["schema_version"]),
        actor_id=UUID(cast(str, payload["actor_id"])),
        correlation_id=cast(str, payload["correlation_id"]),
        trace_id=cast(str, payload["trace_id"]),
        created_at=datetime.fromisoformat(cast(str, payload["created_at"])),
    )


def _link_payload(record: ArtifactEvidenceLinkRecord) -> dict[str, object]:
    return {
        "id": str(record.id),
        "tenant_id": str(record.tenant_id),
        "artifact_id": str(record.artifact_id),
        "artifact_version": record.artifact_version,
        "evidence_id": str(record.evidence_id),
        "relation_type": record.relation_type,
        "status": record.status,
        "created_by": str(record.created_by),
        "revoked_by": str(record.revoked_by) if record.revoked_by else None,
        "revoked_at": record.revoked_at.isoformat() if record.revoked_at else None,
        "created_at": record.created_at.isoformat(),
    }


def _link_from_payload(payload: dict[str, object]) -> ArtifactEvidenceLinkRecord:
    revoked_by = cast(str | None, payload["revoked_by"])
    revoked_at = cast(str | None, payload["revoked_at"])
    return ArtifactEvidenceLinkRecord(
        id=UUID(cast(str, payload["id"])),
        tenant_id=UUID(cast(str, payload["tenant_id"])),
        artifact_id=UUID(cast(str, payload["artifact_id"])),
        artifact_version=cast(int, payload["artifact_version"]),
        evidence_id=UUID(cast(str, payload["evidence_id"])),
        relation_type=cast(str, payload["relation_type"]),
        status=cast(str, payload["status"]),
        created_by=UUID(cast(str, payload["created_by"])),
        revoked_by=UUID(revoked_by) if revoked_by else None,
        revoked_at=datetime.fromisoformat(revoked_at) if revoked_at else None,
        created_at=datetime.fromisoformat(cast(str, payload["created_at"])),
    )


def _upload_payload(record: ArtifactUploadRecord) -> dict[str, object]:
    return {
        "artifact_id": str(record.artifact.id),
        "artifact_version": record.artifact_version.version,
        "checksum": record.artifact_version.checksum,
        "size_bytes": record.artifact_version.size_bytes,
        "media_type": record.artifact_version.media_type,
        "storage_status": record.artifact_version.storage_status,
        "scan_status": record.artifact_version.scan_status,
        "evidence_id": str(record.evidence.id),
        "operation_id": str(record.operation_id),
    }
