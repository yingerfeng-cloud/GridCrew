"""Current M1 pin checks for pre-dispatch evaluation journal boundaries."""

from uuid import UUID

from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_journals import opening_snapshot_checksum
from gridcrew_contracts.evaluation_journals import journal_scope_visible_from
from gridcrew_contracts.evaluation_runs import EvaluationRunSnapshot
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.models import Artifact, ArtifactVersion, Evidence


async def require_opening_pin(
    session: AsyncSession, snapshot: EvaluationRunSnapshot, requester: UUID
) -> None:
    opening = snapshot.journal_opening
    if (
        opening is None
        or opening.captured_by != requester
        or opening.run_id != snapshot.run_id
        or opening.snapshot_checksum != opening_snapshot_checksum(snapshot)
        or any(
            not journal_scope_visible_from(snapshot.scope, a.source_scope) for a in opening.anchors
        )
    ):
        raise InvalidMutation("Evaluation requires its original pre-dispatch journal boundary")
    scope = snapshot.scope
    pin = opening.artifact
    artifact = await session.get(Artifact, pin.artifact_id)
    version = await session.get(
        ArtifactVersion, (scope.tenant_id, pin.artifact_id, pin.artifact_version)
    )
    evidence = await session.get(Evidence, opening.upload_evidence_id)
    if (
        artifact is None
        or version is None
        or evidence is None
        or (artifact.tenant_id, artifact.workspace_id, artifact.status)
        != (scope.tenant_id, scope.workspace_id, "active")
        or (version.checksum, version.size_bytes, version.media_type, version.created_by)
        != (pin.checksum, opening.size_bytes, "application/json", requester)
        or version.storage_status != "available"
        or version.scan_status not in {"not_scanned", "clean"}
        or (evidence.tenant_id, evidence.organization_id, evidence.workspace_id, evidence.actor_id)
        != (scope.tenant_id, scope.organization_id, scope.workspace_id, requester)
        or evidence.source_kind != "user_upload"
        or evidence.verification_status != "verified"
        or evidence.checksum != pin.checksum
    ):
        raise InvalidMutation("Evaluation journal archive or original M1 upload Evidence changed")
