"""Bounded immutable M1 nodes for journal collection graphs, independent of Task execution."""

import hashlib
from collections.abc import AsyncIterator
from typing import TypeVar
from uuid import UUID

from gridcrew_contracts.assembly import AssetScopeContract, FrozenContract, PayloadReference
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.evaluation_journal_closings import (
    ARCHIVE_MAX_BYTES,
    JournalArchiveReference,
)
from gridcrew_contracts.json_values import decode_json
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application import ArtifactService, AuthorizationSubject, InvalidMutation

T = TypeVar("T", bound=FrozenContract)


def journal_node_identity(collection: UUID, node: str) -> str:
    if (
        not node
        or len(node) > 80
        or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789-" for c in node)
    ):
        raise InvalidMutation("Journal archive requires a bounded internal node identity")
    return payload_checksum({"collection": str(collection), "node": node})


class EvaluationJournalArchives:
    def __init__(self, artifacts: ArtifactService) -> None:
        self._artifacts = artifacts

    async def upload(
        self,
        subject: AuthorizationSubject,
        scope: AssetScopeContract,
        collection: UUID,
        node: str,
        document: T,
        *,
        immutable: bool = False,
    ) -> JournalArchiveReference:
        content = assembly_bytes(document.model_dump(mode="json"))
        if not 1 <= len(content) <= ARCHIVE_MAX_BYTES or scope.workspace_id is None:
            raise InvalidMutation("Journal archive node exceeds its bounded workspace profile")
        digest = hashlib.sha256(content).hexdigest()
        identity = journal_node_identity(collection, node)
        artifact = await self._artifacts.create_artifact(
            subject,
            workspace_id=scope.workspace_id,
            business_key="eval-journal-" + identity,
            title="M3 evaluation journal source",
            idempotency_key=f"eval-journal:{identity}:artifact",
        )

        async def chunks() -> AsyncIterator[bytes]:
            yield content

        upload_key = (
            identity
            if immutable
            else payload_checksum({"collection": str(collection), "node": node, "checksum": digest})
        )
        upload = await self._artifacts.upload_version(
            subject,
            artifact.id,
            filename="evaluation-journal-source.json",
            media_type="application/json",
            chunks=chunks(),
            expected_checksum=digest,
            idempotency_key=f"eval-journal:{upload_key}:version",
        )
        if (
            upload.state != "committed"
            or upload.actor_id != subject.principal_id
            or upload.artifact_version.artifact_id != artifact.id
            or (upload.artifact_version.checksum, upload.artifact_version.size_bytes)
            != (digest, len(content))
            or upload.evidence.actor_id != subject.principal_id
            or upload.evidence.checksum != digest
            or upload.evidence.verification_status != "verified"
            or upload.evidence.source_kind != "user_upload"
        ):
            raise InvalidMutation("Journal source requires its actual committed M1 upload")
        reference = JournalArchiveReference(
            artifact=PayloadReference(
                artifact_id=artifact.id,
                artifact_version=upload.artifact_version.version,
                checksum=digest,
            ),
            upload_evidence_id=upload.evidence.id,
            uploaded_by=subject.principal_id,
            size_bytes=len(content),
        )
        saved = await self.read(subject, scope, reference, type(document))
        if saved != document:
            raise InvalidMutation("Journal source readback differs from actual collected bytes")
        return reference

    async def read(
        self,
        subject: AuthorizationSubject,
        scope: AssetScopeContract,
        reference: JournalArchiveReference,
        schema: type[T],
    ) -> T:
        p = reference.artifact
        artifact = await self._artifacts.get_artifact(subject, p.artifact_id)
        evidence = await self._artifacts.get_evidence(subject, reference.upload_evidence_id)
        expected_scope = (scope.tenant_id, scope.organization_id, scope.workspace_id)
        if (
            subject.tenant_id != scope.tenant_id
            or (artifact.tenant_id, artifact.organization_id, artifact.workspace_id)
            != expected_scope
            or artifact.status != "active"
            or (evidence.tenant_id, evidence.organization_id, evidence.workspace_id)
            != expected_scope
            or evidence.actor_id != reference.uploaded_by
            or evidence.checksum != p.checksum
            or evidence.source_kind != "user_upload"
            or evidence.verification_status != "verified"
        ):
            raise InvalidMutation(
                "Journal archive or upload Evidence differs from its current scope"
            )
        stored = await self._artifacts.download_bounded(
            subject, p.artifact_id, p.artifact_version, max_bytes=ARCHIVE_MAX_BYTES
        )
        if (
            stored.size_bytes != reference.size_bytes
            or stored.checksum != p.checksum
            or stored.media_type != "application/json"
            or hashlib.sha256(stored.content).hexdigest() != p.checksum
        ):
            raise InvalidMutation("Journal archive bytes differ from their immutable M1 pin")
        try:
            result = schema.model_validate(
                decode_json(
                    stored.content, max_bytes=ARCHIVE_MAX_BYTES, max_depth=48, max_nodes=32768
                )
            )
        except ValueError:
            raise InvalidMutation(
                "Journal archive does not match its private source contract"
            ) from None
        current_artifact = await self._artifacts.get_artifact(subject, artifact.id)
        current_evidence = await self._artifacts.get_evidence(subject, evidence.id)
        if current_artifact != artifact or current_evidence != evidence:
            raise InvalidMutation("Journal archive or Evidence changed during readback")
        return result
