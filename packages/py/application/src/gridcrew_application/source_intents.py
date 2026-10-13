"""Authoring intent and current read projection, without autonomous execution or task state."""

from dataclasses import dataclass, replace
from typing import Protocol
from uuid import UUID

from gridcrew_contracts.source_intents import CreateSourceIntent, SourceIntentView
from gridcrew_contracts.source_reads import SourceReadView
from gridcrew_contracts.source_registrations import SourceRegistrationView
from gridcrew_domain.assembly import AssetScope

from gridcrew_application import (
    ActorContext,
    ArtifactRecord,
    ArtifactService,
    ArtifactUploadRecord,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationSubject,
    InvalidMutation,
    PlatformService,
    ResourceNotFound,
    ResourceScope,
    WorkspaceRecord,
)
from gridcrew_application.policy import Action, AuthorizationService, ResourceAttributes
from gridcrew_application.registry_resolution import scope_allows
from gridcrew_application.source_registrations import (
    SourceObservationReader,
    SourceRegistrationService,
)


@dataclass(frozen=True, slots=True)
class SourceIntentFacts:
    artifact_id: UUID | None = None
    upload: ArtifactUploadRecord | None = None
    provenance_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class SourceIntentProjection:
    intent: SourceIntentView
    source: SourceReadView
    workspace: WorkspaceRecord
    artifact: ArtifactRecord | None
    upload: ArtifactUploadRecord | None
    provenance: SourceRegistrationView | None


class SourceIntentStore(Protocol):
    async def create(
        self, context: ActorContext, request: CreateSourceIntent, organization: UUID
    ) -> SourceIntentView: ...
    async def get(self, tenant: UUID, actor: UUID, identity: UUID) -> SourceIntentView | None: ...
    async def recent(
        self, tenant: UUID, actor: UUID, limit: int
    ) -> tuple[SourceIntentView, ...]: ...
    async def facts(
        self, tenant: UUID, actor: UUID, intent: SourceIntentView
    ) -> SourceIntentFacts: ...


class SourceIntentService:
    def __init__(
        self,
        authorization: AuthorizationService,
        sources: SourceObservationReader,
        platform: PlatformService,
        artifacts: ArtifactService,
        provenance: SourceRegistrationService,
        store: SourceIntentStore,
    ) -> None:
        self._authorization, self._sources, self._platform = authorization, sources, platform
        self._artifacts, self._provenance, self._store = artifacts, provenance, store

    async def create(
        self, subject: AuthorizationSubject, request: CreateSourceIntent
    ) -> SourceIntentView:
        source = await self._sources.get(subject, request.source_read_id)
        workspace = await self._platform.get_workspace(subject, request.workspace_id)
        self._scope(subject, source, workspace)
        if not request.title.strip() or request.title != request.title.strip():
            raise InvalidMutation("Intent title must be nonblank and trimmed")
        context, decision = await self._authorization.authorize(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                Action.ARTIFACT_CREATE.value,
                "artifact",
                None,
                ResourceScope(workspace.tenant_id, workspace.organization_id, workspace.id),
            ),
            resource=ResourceAttributes(status="active"),
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if (
            context is None
            or not decision.allowed
            or context.principal_id != subject.principal_id
            or context.tenant_id != subject.tenant_id
        ):
            raise AuthorizationDenied("Source registration intent creation is not allowed")
        return await self._store.create(
            replace(context, trace_parent=subject.trace_parent), request, workspace.organization_id
        )

    @staticmethod
    def _scope(
        subject: AuthorizationSubject, source: SourceReadView, workspace: WorkspaceRecord
    ) -> None:
        if (
            source.tenant_id != subject.tenant_id
            or source.actor_id != subject.principal_id
            or workspace.status != "active"
            or not scope_allows(
                AssetScope(workspace.tenant_id, workspace.organization_id, workspace.id),
                AssetScope(
                    source.environment.scope.tenant_id,
                    source.environment.scope.organization_id,
                    source.environment.scope.workspace_id,
                ),
            )
        ):
            raise InvalidMutation("Source registration intent scope does not match")

    async def get(self, subject: AuthorizationSubject, identity: UUID) -> SourceIntentProjection:
        intent = await self._store.get(subject.tenant_id, subject.principal_id, identity)
        if intent is None:
            raise ResourceNotFound("Source registration intent not found")
        return await self._project(subject, intent)

    async def recent(
        self, subject: AuthorizationSubject, limit: int
    ) -> tuple[tuple[SourceIntentProjection, ...], bool]:
        if not 1 <= limit <= 50:
            raise InvalidMutation("Source registration history limit is invalid")
        candidates = await self._store.recent(subject.tenant_id, subject.principal_id, limit + 1)
        visible: list[SourceIntentProjection] = []
        for candidate in candidates[:limit]:
            try:
                visible.append(await self._project(subject, candidate))
            except (AuthorizationDenied, ResourceNotFound):
                continue
        return tuple(visible), len(candidates) > limit

    async def _project(
        self, subject: AuthorizationSubject, intent: SourceIntentView
    ) -> SourceIntentProjection:
        if intent.tenant_id != subject.tenant_id or intent.actor_id != subject.principal_id:
            raise ResourceNotFound("Source registration intent not found")
        source = await self._sources.get(subject, intent.source_read_id)
        workspace = await self._platform.get_workspace(subject, intent.workspace_id)
        self._scope(subject, source, workspace)
        facts = await self._store.facts(subject.tenant_id, subject.principal_id, intent)
        artifact = (
            await self._artifacts.get_artifact(subject, facts.artifact_id)
            if facts.artifact_id
            else None
        )
        if artifact is not None and (
            artifact.tenant_id,
            artifact.organization_id,
            artifact.workspace_id,
            artifact.business_key,
        ) != (intent.tenant_id, intent.organization_id, intent.workspace_id, intent.business_key):
            raise InvalidMutation("Intent creation receipt differs from current Artifact")
        upload = facts.upload
        if upload is not None:
            if (
                artifact is None
                or upload.actor_id != subject.principal_id
                or upload.artifact.id != artifact.id
                or upload.artifact_version.checksum != source.input.expected_checksum
            ):
                raise InvalidMutation("Intent upload receipt differs from source or Artifact")
            await self._artifacts.get_evidence(subject, upload.evidence.id)
        provenance = (
            await self._provenance.get(subject, facts.provenance_id)
            if facts.provenance_id
            else None
        )
        return SourceIntentProjection(intent, source, workspace, artifact, upload, provenance)
