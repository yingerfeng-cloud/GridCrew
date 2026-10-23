"""Final in-transaction M1 pins for the immutable pre-dispatch source plan."""

from uuid import UUID

from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_privacy_sources import compile_run_privacy_plan
from gridcrew_contracts.evaluation_runs import EvaluationRunSnapshot
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.models import Artifact, ArtifactVersion, Evidence, Workspace


async def require_privacy_opening_pin(
    session: AsyncSession, snapshot: EvaluationRunSnapshot, requester: UUID
) -> None:
    opening = snapshot.privacy_opening
    plan = compile_run_privacy_plan(snapshot)
    if opening is None or (
        opening.run_id,
        opening.scope,
        opening.plan_checksum,
        opening.captured_by,
    ) != (snapshot.run_id, snapshot.scope, plan.checksum, requester):
        raise InvalidMutation("Evaluation privacy source plan is unavailable or changed")
    scope, pin = snapshot.scope, opening.artifact
    artifact = await session.get(Artifact, pin.artifact_id)
    workspace = await session.get(Workspace, scope.workspace_id)
    version = await session.get(
        ArtifactVersion, (scope.tenant_id, pin.artifact_id, pin.artifact_version)
    )
    evidence = await session.get(Evidence, opening.upload_evidence_id)
    if (
        artifact is None
        or workspace is None
        or version is None
        or evidence is None
        or (artifact.tenant_id, artifact.workspace_id, artifact.status)
        != (scope.tenant_id, scope.workspace_id, "active")
        or (workspace.tenant_id, workspace.id, workspace.organization_id)
        != (scope.tenant_id, scope.workspace_id, scope.organization_id)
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
        raise InvalidMutation("Privacy source archive or original upload Evidence changed")
