"""Current source and Artifact byte verification before an atomic provenance association."""

import hashlib
from dataclasses import replace
from typing import Protocol
from uuid import UUID

from gridcrew_contracts.source_reads import SourceReadView
from gridcrew_contracts.source_registrations import RegisterSourceRequest, SourceRegistrationView
from gridcrew_domain.assembly import AssetScope

from gridcrew_application import (
    ActorContext,
    ArtifactRecord,
    ArtifactService,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationSubject,
    InvalidMutation,
    ResourceNotFound,
    ResourceScope,
)
from gridcrew_application.policy import Action, AuthorizationService, ResourceAttributes
from gridcrew_application.registry_resolution import scope_allows


class SourceObservationReader(Protocol):
    async def get(self, subject: AuthorizationSubject, identity: UUID) -> SourceReadView: ...


class SourceRegistrationStore(Protocol):
    async def save(
        self,
        context: ActorContext,
        source: SourceReadView,
        artifact: ArtifactRecord,
        request: RegisterSourceRequest,
    ) -> SourceRegistrationView: ...

    async def get(
        self, tenant: UUID, actor: UUID, identity: UUID
    ) -> SourceRegistrationView | None: ...


class SourceRegistrationService:
    def __init__(
        self,
        authorization: AuthorizationService,
        sources: SourceObservationReader,
        artifacts: ArtifactService,
        store: SourceRegistrationStore,
    ) -> None:
        self._authorization, self._sources, self._artifacts, self._store = (
            authorization,
            sources,
            artifacts,
            store,
        )

    async def register(
        self, subject: AuthorizationSubject, request: RegisterSourceRequest
    ) -> SourceRegistrationView:
        source = await self._sources.get(subject, request.source_read_id)
        artifact = await self._artifacts.get_artifact(subject, request.artifact.artifact_id)
        if (
            source.tenant_id != subject.tenant_id
            or source.actor_id != subject.principal_id
            or artifact.tenant_id != subject.tenant_id
            or artifact.status != "active"
            or not scope_allows(
                AssetScope(artifact.tenant_id, artifact.organization_id, artifact.workspace_id),
                AssetScope(
                    source.environment.scope.tenant_id,
                    source.environment.scope.organization_id,
                    source.environment.scope.workspace_id,
                ),
            )
            or source.input.expected_checksum != request.artifact.checksum
        ):
            raise InvalidMutation("Source and Artifact identities or scopes do not match")
        context: ActorContext | None = None
        versions: set[str] = set()
        for action in (Action.EVIDENCE_CREATE, Action.EVIDENCE_READ, Action.ARTIFACT_EVIDENCE_LINK):
            context, decision = await self._authorization.authorize(
                principal_id=subject.principal_id,
                actor_type=subject.actor_type,
                authentication_method=subject.authentication_method,
                tenant_id=subject.tenant_id,
                request=AuthorizationRequest(
                    action.value,
                    "artifact" if action is Action.ARTIFACT_EVIDENCE_LINK else "evidence",
                    artifact.id if action is Action.ARTIFACT_EVIDENCE_LINK else None,
                    ResourceScope(
                        artifact.tenant_id, artifact.organization_id, artifact.workspace_id
                    ),
                ),
                resource=ResourceAttributes(status="active"),
                source_fingerprint=subject.source_fingerprint,
                correlation_id=subject.correlation_id,
                trace_id=subject.trace_id,
            )
            if context is None or not decision.allowed:
                raise AuthorizationDenied(
                    "Source evidence creation, read and association must all be allowed"
                )
            versions.update(decision.policy_versions)
        assert context is not None
        # This actual authorized storage read verifies bytes; no client outcome is accepted.
        download = await self._artifacts.download(
            subject, artifact.id, request.artifact.artifact_version
        )
        if (
            download.checksum != source.input.expected_checksum
            or download.size_bytes != source.size_bytes
            or download.media_type != source.media_type
            or len(download.content) != source.size_bytes
            or hashlib.sha256(download.content).hexdigest() != source.input.expected_checksum
        ):
            raise InvalidMutation("Stored Artifact bytes do not match the observed source")
        return await self._store.save(
            replace(
                context, policy_versions=tuple(sorted(versions)), trace_parent=subject.trace_parent
            ),
            source,
            artifact,
            request,
        )

    async def get(self, subject: AuthorizationSubject, identity: UUID) -> SourceRegistrationView:
        result = await self._store.get(subject.tenant_id, subject.principal_id, identity)
        if result is None:
            raise ResourceNotFound("Source registration not found")
        await self._sources.get(subject, result.source_read_id)
        artifact = await self._artifacts.get_artifact(subject, result.artifact.artifact_id)
        evidence = await self._artifacts.get_evidence(subject, result.evidence_id)
        if (artifact.tenant_id, artifact.organization_id, artifact.workspace_id) != (
            result.tenant_id,
            result.organization_id,
            result.workspace_id,
        ) or evidence.checksum != result.artifact.checksum:
            raise InvalidMutation("Source registration endpoints do not match")
        return result
