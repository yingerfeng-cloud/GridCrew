"""Shared lineage reads require current Artifact/Evidence/Connector rights."""

import hashlib
from typing import Protocol
from uuid import UUID

from gridcrew_contracts.evaluation import SyntheticFixture
from gridcrew_contracts.evaluation_datasets import (
    EvaluationFixtureBinding,
    VerifiedEvaluationFixture,
)
from gridcrew_contracts.source_reads import SourceReadView
from gridcrew_contracts.source_registrations import SourceRegistrationView
from gridcrew_domain.assembly import AssetScope

from gridcrew_application import (
    ArtifactService,
    AuthorizationSubject,
    InvalidMutation,
    ResourceNotFound,
    WorkspaceRecord,
)
from gridcrew_application.connector_environments import ConnectorEnvironmentService
from gridcrew_application.registry_resolution import scope_allows


class EvaluationSourceProofStore(Protocol):
    async def get(
        self, tenant: UUID, identity: UUID
    ) -> tuple[SourceRegistrationView, SourceReadView] | None: ...


class EvaluationSourceReader:
    def __init__(
        self,
        store: EvaluationSourceProofStore,
        artifacts: ArtifactService,
        environments: ConnectorEnvironmentService,
    ) -> None:
        self._store, self._artifacts, self._environments = store, artifacts, environments

    async def resolve(
        self,
        subject: AuthorizationSubject,
        workspace: WorkspaceRecord,
        binding: EvaluationFixtureBinding,
        expected: SyntheticFixture,
        *,
        verify_bytes: bool,
    ) -> VerifiedEvaluationFixture:
        proof = await self._store.get(subject.tenant_id, binding.source_registration_id)
        if proof is None:
            raise ResourceNotFound("Evaluation fixture source proof not found")
        registration, source = proof
        artifact = await self._artifacts.get_artifact(subject, registration.artifact.artifact_id)
        evidence = await self._artifacts.get_evidence(subject, registration.evidence_id)
        environment = await self._environments.get_version(subject, source.environment)
        if (
            registration.tenant_id != subject.tenant_id
            or source.tenant_id != subject.tenant_id
            or registration.source_read_id != source.id
            or registration.link_status != "active"
            or registration.evidence_verification_status != "verified"
            or artifact.status != "active"
            or evidence.verification_status != "verified"
            or evidence.source_kind != "connector_diagnostic_read"
            or evidence.checksum != expected.checksum
            or environment.snapshot.definition.connector.reference != source.connector
            or not scope_allows(
                AssetScope(workspace.tenant_id, workspace.organization_id, workspace.id),
                AssetScope(artifact.tenant_id, artifact.organization_id, artifact.workspace_id),
            )
            or (binding.fixture_key, binding.source_version)
            != (expected.fixture_key, expected.version)
            or (
                source.input.document_key,
                source.input.document_version,
                source.input.expected_checksum,
                source.size_bytes,
                source.media_type,
            )
            != (
                expected.fixture_key,
                expected.version,
                expected.checksum,
                expected.byte_length,
                expected.media_type,
            )
            or registration.artifact.checksum != expected.checksum
        ):
            raise InvalidMutation(
                "Evaluation source lineage differs from its exact authorized fixture"
            )
        if verify_bytes:
            content = await self._artifacts.download(
                subject, artifact.id, registration.artifact.artifact_version
            )
            if (
                content.content != expected.content_utf8.encode("utf-8")
                or content.checksum != expected.checksum
                or content.size_bytes != expected.byte_length
                or content.media_type != expected.media_type
                or hashlib.sha256(content.content).hexdigest() != expected.checksum
            ):
                raise InvalidMutation("Evaluation fixture stored bytes differ from frozen source")
        return VerifiedEvaluationFixture(
            **binding.model_dump(),
            artifact=registration.artifact,
            evidence_id=evidence.id,
            source_read_id=source.id,
            checksum=expected.checksum,
            size_bytes=expected.byte_length,
            media_type=expected.media_type,
            data_time=source.data_time,
        )
