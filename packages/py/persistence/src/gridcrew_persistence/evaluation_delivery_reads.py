"""Bounded read-only SQL/M1 graph and current authorization fences for final delivery."""

import hashlib
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from gridcrew_application import (
    AuthorizationRequest,
    AuthorizationSubject,
    InvalidMutation,
    ResourceAttributes,
    ResourceScope,
)
from gridcrew_application.artifacts import ArtifactDownload, ArtifactRecord, ArtifactVersionRecord
from gridcrew_application.policy import Action
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.artifacts import _evidence_record
from gridcrew_persistence.evaluation_content_sources import SqlEvaluationContentSources
from gridcrew_persistence.evaluation_model_sources import _EvidenceReads, _value
from gridcrew_persistence.models import Evidence


def rows_checksum(rows: tuple[Any, ...]) -> str:
    return payload_checksum(
        [{k: _value(getattr(r, k)) for k in r.__mapper__.column_attrs.keys()} for r in rows]
    )


@dataclass
class DeliveryReads:
    contents: SqlEvaluationContentSources
    subject: AuthorizationSubject
    scope: ResourceScope
    watched: list[tuple[Select[Any], str]] = field(default_factory=list)
    artifacts: dict[PayloadReference, tuple[ArtifactRecord, ArtifactVersionRecord]] = field(
        default_factory=dict
    )
    targets: list[tuple[AuthorizationRequest, ResourceAttributes]] = field(default_factory=list)
    evidence_reads: _EvidenceReads = field(init=False)

    def __post_init__(self) -> None:
        self.evidence_reads = _EvidenceReads(self.contents._inventory._artifacts, self.subject)

    async def many(self, session: AsyncSession, query: Select[Any], limit: int) -> tuple[Any, ...]:
        query = query.limit(limit + 1).execution_options(populate_existing=True)
        rows = tuple(await session.scalars(query))
        if len(rows) > limit or len(self.watched) > 128:
            raise InvalidMutation("Delivery source exceeds its complete SQL bound")
        self.watched.append((query, rows_checksum(rows)))
        return rows

    async def one(self, session: AsyncSession, query: Select[Any], *, required: bool = True) -> Any:
        rows = await self.many(session, query, 1)
        if not rows and required:
            raise InvalidMutation("Delivery is missing an original graph fact")
        return rows[0] if rows else None

    async def evidence(self, session: AsyncSession, identity: UUID) -> Evidence:
        row: Evidence = await self.one(
            session,
            select(Evidence).where(
                Evidence.tenant_id == self.subject.tenant_id, Evidence.id == identity
            ),
        )
        if await self.evidence_reads.get_evidence(self.subject, identity) != _evidence_record(row):
            raise InvalidMutation("Delivery Evidence differs from its actual authorized read")
        self.targets.append(
            (
                AuthorizationRequest(Action.EVIDENCE_READ.value, "evidence", identity, self.scope),
                ResourceAttributes(status="active"),
            )
        )
        return row

    async def metadata(self, pin: PayloadReference) -> tuple[ArtifactRecord, ArtifactVersionRecord]:
        service = self.contents._inventory._artifacts
        artifact = await service.get_artifact(self.subject, pin.artifact_id)
        versions = await service.list_versions(self.subject, pin.artifact_id)
        versions = tuple(v for v in versions if v.version == pin.artifact_version)
        if len(versions) != 1:
            raise InvalidMutation("Delivery has no unique original Artifact version")
        version = versions[0]
        if (
            (
                artifact.tenant_id,
                artifact.organization_id,
                artifact.workspace_id,
                artifact.status,
            )
            != (
                self.scope.tenant_id,
                self.scope.organization_id,
                self.scope.workspace_id,
                "active",
            )
            or version.scan_status not in {"not_scanned", "clean"}
            or (
                version.artifact_id,
                version.checksum,
                version.storage_status,
            )
            != (pin.artifact_id, pin.checksum, "available")
        ):
            raise InvalidMutation("Delivery Artifact is unavailable or belongs to another scope")
        previous = self.artifacts.setdefault(pin, (artifact, version))
        if previous != (artifact, version):
            raise InvalidMutation("Delivery Artifact metadata changed during source reads")
        for action in (Action.ARTIFACT_READ, Action.ARTIFACT_DOWNLOAD):
            self.targets.append(
                (
                    AuthorizationRequest(action.value, "artifact", pin.artifact_id, self.scope),
                    ResourceAttributes(status="active"),
                )
            )
        return artifact, version

    async def download(self, pin: PayloadReference, bound: int) -> ArtifactDownload:
        _, version = await self.metadata(pin)
        result = await self.contents._inventory._artifacts.download_bounded(
            self.subject, pin.artifact_id, pin.artifact_version, max_bytes=bound
        )
        if (
            (result.checksum, result.media_type, result.size_bytes)
            != (pin.checksum, version.media_type, version.size_bytes)
            or len(result.content) != result.size_bytes
            or hashlib.sha256(result.content).hexdigest() != pin.checksum
        ):
            raise InvalidMutation("Delivery bytes differ from the original Artifact")
        return result

    async def recheck(self, session: AsyncSession) -> None:
        for pin in tuple(self.artifacts):
            await self.metadata(pin)
        await self.evidence_reads.recheck()
        for query, stamp in self.watched:
            if rows_checksum(tuple(await session.scalars(query))) != stamp:
                raise InvalidMutation("Delivery graph changed after content I/O")

    def checksum(self) -> str:
        return payload_checksum(
            {
                "rows": [s for _, s in self.watched],
                "evidence": {str(k): v for k, v in self.evidence_reads.stamps.items()},
            }
        )
