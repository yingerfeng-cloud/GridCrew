"""Atomic source Evidence/link facts with stored source and Artifact version checks."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal, cast
from uuid import UUID, uuid4

from gridcrew_application import (
    ActorContext,
    ArtifactRecord,
    InvalidMutation,
    MutationMetadata,
    ResourceConflict,
)
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.source_reads import SourceReadView
from gridcrew_contracts.source_registrations import RegisterSourceRequest, SourceRegistrationView
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridcrew_persistence.artifacts import (
    _evidence_payload,
    _evidence_record,
    _link_payload,
    _link_record,
)
from gridcrew_persistence.change_log import append_change, lock_idempotency
from gridcrew_persistence.models import (
    Artifact,
    ArtifactEvidenceLink,
    ArtifactVersion,
    Evidence,
    Workspace,
)
from gridcrew_persistence.source_read_models import ConnectorSourceRead, ConnectorSourceRegistration
from gridcrew_persistence.source_reads import _view as source_view

SOURCE_KIND = "connector_diagnostic_read"
RELATION = "source"


class SqlSourceRegistrationStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    @classmethod
    def from_engine(cls, engine: AsyncEngine) -> SqlSourceRegistrationStore:
        return cls(async_sessionmaker(engine, expire_on_commit=False))

    async def get(self, tenant: UUID, actor: UUID, identity: UUID) -> SourceRegistrationView | None:
        async with self._sessions() as session:
            row = await session.scalar(
                select(ConnectorSourceRegistration).where(
                    ConnectorSourceRegistration.tenant_id == tenant,
                    ConnectorSourceRegistration.actor_id == actor,
                    ConnectorSourceRegistration.id == identity,
                )
            )
            return await _view(session, row) if row is not None else None

    async def save(
        self,
        context: ActorContext,
        source: SourceReadView,
        artifact: ArtifactRecord,
        request: RegisterSourceRequest,
    ) -> SourceRegistrationView:
        if (
            source.tenant_id != context.tenant_id
            or source.actor_id != context.principal_id
            or artifact.tenant_id != context.tenant_id
            or source.id != request.source_read_id
            or artifact.id != request.artifact.artifact_id
            or source.input.expected_checksum != request.artifact.checksum
        ):
            raise InvalidMutation("Source registration actor or endpoint identity is invalid")
        digest = payload_checksum(
            {"actor": str(context.principal_id), **request.model_dump(mode="json")}
        )
        metadata = MutationMetadata(
            "connector:source_register",
            "source-registration:" + digest,
            digest,
            context.policy_versions,
        )
        async with self._sessions() as session, session.begin():
            await lock_idempotency(session, context, metadata)
            persisted_source = await session.scalar(
                select(ConnectorSourceRead).where(
                    ConnectorSourceRead.tenant_id == context.tenant_id,
                    ConnectorSourceRead.id == source.id,
                )
            )
            if persisted_source is None or source_view(persisted_source) != source:
                raise ResourceConflict("Source observation is missing or changed")
            stored = await session.scalar(
                select(ArtifactVersion)
                .where(
                    ArtifactVersion.tenant_id == context.tenant_id,
                    ArtifactVersion.artifact_id == artifact.id,
                    ArtifactVersion.version == request.artifact.artifact_version,
                )
                .with_for_update()
            )
            parent = await session.scalar(
                select(Artifact)
                .where(Artifact.tenant_id == context.tenant_id, Artifact.id == artifact.id)
                .with_for_update()
            )
            workspace = await session.scalar(
                select(Workspace).where(
                    Workspace.tenant_id == context.tenant_id, Workspace.id == artifact.workspace_id
                )
            )
            if (
                stored is None
                or parent is None
                or workspace is None
                or parent.status != "active"
                or parent.workspace_id != artifact.workspace_id
                or workspace.organization_id != artifact.organization_id
                or workspace.status != "active"
                or stored.storage_status != "available"
                or stored.scan_status in {"blocked", "failed"}
                or (stored.checksum, stored.size_bytes, stored.media_type)
                != (source.input.expected_checksum, source.size_bytes, source.media_type)
            ):
                raise ResourceConflict("Artifact version is unavailable or differs from source")
            prior = await session.scalar(
                select(ConnectorSourceRegistration).where(
                    ConnectorSourceRegistration.tenant_id == context.tenant_id,
                    ConnectorSourceRegistration.actor_id == context.principal_id,
                    ConnectorSourceRegistration.source_read_id == source.id,
                    ConnectorSourceRegistration.artifact_id == artifact.id,
                    ConnectorSourceRegistration.artifact_version == stored.version,
                )
            )
            if prior is not None:
                return await _view(session, prior)
            now = datetime.now(UTC)
            proof: dict[str, object] = {
                "source_read_id": str(source.id),
                "receipt_id": str(source.receipt_id),
                "request_checksum": source.request_checksum,
                "response_checksum": source.response_checksum,
                "artifact_id": str(artifact.id),
                "artifact_version": stored.version,
                "checksum": stored.checksum,
                "size_bytes": stored.size_bytes,
                "media_type": stored.media_type,
                "purpose": "registry_diagnostic",
                "verification": "server_stored_bytes_match_observed_source",
            }
            evidence = Evidence(
                id=uuid4(),
                tenant_id=context.tenant_id,
                organization_id=artifact.organization_id,
                workspace_id=artifact.workspace_id,
                source_kind=SOURCE_KIND,
                source=f"connector-source-read:{source.id}",
                request_id=str(source.receipt_id),
                service_or_model_version=source.service_version,
                data_time=source.data_time,
                checksum=stored.checksum,
                verification_status="verified",
                verification_details=proof,
                schema_version=1,
                actor_id=context.principal_id,
                correlation_id=context.correlation_id,
                trace_id=context.trace_id,
                created_at=now,
            )
            link = ArtifactEvidenceLink(
                id=uuid4(),
                tenant_id=context.tenant_id,
                artifact_id=artifact.id,
                artifact_version=stored.version,
                evidence_id=evidence.id,
                relation_type=RELATION,
                status="active",
                created_by=context.principal_id,
                created_at=now,
            )
            row = ConnectorSourceRegistration(
                id=uuid4(),
                tenant_id=context.tenant_id,
                actor_id=context.principal_id,
                source_read_id=source.id,
                artifact_id=artifact.id,
                artifact_version=stored.version,
                checksum=stored.checksum,
                evidence_id=evidence.id,
                link_id=link.id,
                created_at=now,
            )
            session.add(evidence)
            await session.flush()
            session.add(link)
            await session.flush()
            session.add(row)
            await session.flush()
            result = await _view(session, row)
            for action, kind, identity, suffix, event_result in (
                (
                    "evidence:create",
                    "evidence",
                    evidence.id,
                    ".evidence",
                    _evidence_payload(_evidence_record(evidence)),
                ),
                (
                    "artifact_evidence:link",
                    "artifact_evidence_link",
                    link.id,
                    ".link",
                    _link_payload(_link_record(link)),
                ),
                (
                    metadata.action,
                    "connector_source_registration",
                    row.id,
                    "",
                    result.model_dump(mode="json"),
                ),
            ):
                await append_change(
                    session,
                    context=context,
                    metadata=MutationMetadata(
                        action, metadata.idempotency_key + suffix, digest, context.policy_versions
                    ),
                    object_type=kind,
                    object_id=identity,
                    object_version=1,
                    result=event_result,
                    before=None,
                    organization_id=artifact.organization_id,
                    workspace_id=artifact.workspace_id,
                )
            await session.flush()
            return result


async def _view(session: AsyncSession, row: ConnectorSourceRegistration) -> SourceRegistrationView:
    evidence = await session.scalar(
        select(Evidence).where(Evidence.tenant_id == row.tenant_id, Evidence.id == row.evidence_id)
    )
    link = await session.scalar(
        select(ArtifactEvidenceLink).where(
            ArtifactEvidenceLink.tenant_id == row.tenant_id, ArtifactEvidenceLink.id == row.link_id
        )
    )
    if (
        evidence is None
        or link is None
        or evidence.checksum != row.checksum
        or evidence.source_kind != SOURCE_KIND
        or evidence.actor_id != row.actor_id
        or evidence.verification_details.get("source_read_id") != str(row.source_read_id)
        or (link.artifact_id, link.artifact_version, link.evidence_id, link.relation_type)
        != (row.artifact_id, row.artifact_version, row.evidence_id, RELATION)
        or evidence.organization_id is None
        or evidence.workspace_id is None
    ):
        raise ResourceConflict("Source registration endpoints are missing or damaged")
    return SourceRegistrationView(
        id=row.id,
        tenant_id=row.tenant_id,
        organization_id=evidence.organization_id,
        workspace_id=evidence.workspace_id,
        actor_id=row.actor_id,
        source_read_id=row.source_read_id,
        artifact=PayloadReference(
            artifact_id=row.artifact_id,
            artifact_version=row.artifact_version,
            checksum=row.checksum,
        ),
        evidence_id=row.evidence_id,
        evidence_verification_status=cast(
            Literal["verified", "unverified", "failed"], evidence.verification_status
        ),
        link_id=row.link_id,
        link_status=cast(Literal["active", "revoked"], link.status),
        created_at=row.created_at,
    )
