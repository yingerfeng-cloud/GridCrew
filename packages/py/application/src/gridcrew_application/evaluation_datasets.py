"""Versioned evaluation corpus registration; does not run or approve evaluations."""

from dataclasses import replace
from typing import Protocol
from uuid import UUID, uuid4

from gridcrew_contracts.evaluation_datasets import (
    AppendEvaluationDataset,
    CreateEvaluationDataset,
    EvaluationDatasetPreset,
    EvaluationDatasetSnapshot,
    EvaluationDatasetVersionView,
    EvaluationDatasetView,
    EvaluationFixtureBinding,
    EvaluationFixtureRequirement,
)
from gridcrew_contracts.evaluation_requests import EvaluationRequestManifestVersion

from gridcrew_application import (
    ActorContext,
    AuthorizationDecision,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationSubject,
    InvalidMutation,
    MutationMetadata,
    PlatformService,
    ResourceNotFound,
    ResourceScope,
    WorkspaceRecord,
)
from gridcrew_application.evaluation_catalog import PRESET_CHECKSUM, evaluation_preset
from gridcrew_application.evaluation_request_inputs import compiled_request_manifest
from gridcrew_application.evaluation_sources import EvaluationSourceReader
from gridcrew_application.platform import mutation_metadata
from gridcrew_application.policy import Action, AuthorizationService, ResourceAttributes


class EvaluationDatasetStore(Protocol):
    async def get(self, tenant: UUID, identity: UUID) -> EvaluationDatasetView | None: ...
    async def recent(self, tenant: UUID, limit: int) -> tuple[EvaluationDatasetView, ...]: ...
    async def get_version(
        self, tenant: UUID, identity: UUID, version: int
    ) -> EvaluationDatasetVersionView | None: ...
    async def save(
        self,
        context: ActorContext,
        snapshot: EvaluationDatasetSnapshot,
        metadata: MutationMetadata,
        creation: CreateEvaluationDataset | None,
        expected_version: int,
    ) -> EvaluationDatasetVersionView: ...


class EvaluationDatasetService:
    def __init__(
        self,
        authorization: AuthorizationService,
        platform: PlatformService,
        sources: EvaluationSourceReader,
        store: EvaluationDatasetStore,
    ) -> None:
        self._authorization, self._platform, self._sources, self._store = (
            authorization,
            platform,
            sources,
            store,
        )

    async def preset(
        self, subject: AuthorizationSubject, workspace_id: UUID
    ) -> EvaluationDatasetPreset:
        workspace = await self._platform.get_workspace(subject, workspace_id)
        await self._require(subject, workspace, Action.EVALUATION_READ, None, subject.principal_id)
        preset = evaluation_preset()
        return EvaluationDatasetPreset(
            key=preset.dataset_key,
            checksum=PRESET_CHECKSUM,
            fixtures=tuple(
                EvaluationFixtureRequirement(
                    fixture_key=f.fixture_key,
                    source_version=f.version,
                    display_name=f.display_name,
                    checksum=f.checksum,
                    size_bytes=f.byte_length,
                    media_type=f.media_type,
                )
                for f in preset.fixtures
            ),
        )

    async def _require(
        self,
        subject: AuthorizationSubject,
        workspace: WorkspaceRecord,
        action: Action,
        identity: UUID | None,
        owner: UUID,
        status: str = "active",
    ) -> tuple[ActorContext, AuthorizationDecision]:
        context, decision = await self._authorization.authorize(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                action.value,
                "evaluation_dataset",
                identity,
                ResourceScope(workspace.tenant_id, workspace.organization_id, workspace.id),
            ),
            resource=ResourceAttributes(owner, status),
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if context is None or not decision.allowed:
            raise AuthorizationDenied("Evaluation dataset action is not allowed")
        return replace(context, trace_parent=subject.trace_parent), decision

    async def _object(
        self, subject: AuthorizationSubject, identity: UUID, action: Action
    ) -> tuple[EvaluationDatasetView, WorkspaceRecord, ActorContext, AuthorizationDecision]:
        obj = await self._store.get(subject.tenant_id, identity)
        if obj is None:
            raise ResourceNotFound("Evaluation dataset not found")
        workspace = await self._platform.get_workspace(subject, obj.workspace_id)
        context, decision = await self._require(
            subject, workspace, action, obj.id, obj.owner_principal_id, obj.status
        )
        return obj, workspace, context, decision

    async def _snapshot(
        self,
        subject: AuthorizationSubject,
        workspace: WorkspaceRecord,
        identity: UUID,
        version: int,
        bindings: tuple[EvaluationFixtureBinding, ...],
        *,
        verify_bytes: bool,
        request_manifest: EvaluationRequestManifestVersion | None = None,
    ) -> EvaluationDatasetSnapshot:
        preset = evaluation_preset()
        if request_manifest is not None and not compiled_request_manifest(request_manifest):
            raise InvalidMutation("Dataset requests differ from the compiled input-only manifest")
        expected = {(v.fixture_key, v.version): v for v in preset.fixtures}
        if len(bindings) != 20 or {(v.fixture_key, v.source_version) for v in bindings} != set(
            expected
        ):
            raise InvalidMutation("Evaluation dataset must bind all 20 frozen fixture versions")
        fixtures = tuple(
            [
                await self._sources.resolve(
                    subject,
                    workspace,
                    v,
                    expected[(v.fixture_key, v.source_version)],
                    verify_bytes=verify_bytes,
                )
                for v in sorted(bindings, key=lambda b: (b.fixture_key, b.source_version))
            ]
        )
        return EvaluationDatasetSnapshot(
            schema_version=2 if request_manifest is not None else 1,
            dataset_id=identity,
            tenant_id=workspace.tenant_id,
            organization_id=workspace.organization_id,
            workspace_id=workspace.id,
            version=version,
            preset_checksum=PRESET_CHECKSUM,
            fixtures=fixtures,
            request_manifest=request_manifest,
        )

    async def create(
        self, subject: AuthorizationSubject, request: CreateEvaluationDataset, key: str
    ) -> EvaluationDatasetVersionView:
        workspace = await self._platform.get_workspace(subject, request.workspace_id)
        context, decision = await self._require(
            subject, workspace, Action.EVALUATION_MANAGE, None, subject.principal_id
        )
        snapshot = await self._snapshot(
            subject,
            workspace,
            uuid4(),
            1,
            request.fixtures,
            verify_bytes=True,
            request_manifest=request.request_manifest,
        )
        # Generated dataset ID is not a retry digest input.
        metadata = mutation_metadata(
            context,
            decision,
            Action.EVALUATION_MANAGE,
            key,
            {"operation": "create", **request.model_dump(mode="json")},
        )
        return await self._store.save(context, snapshot, metadata, request, 0)

    async def append(
        self,
        subject: AuthorizationSubject,
        identity: UUID,
        request: AppendEvaluationDataset,
        key: str,
    ) -> EvaluationDatasetVersionView:
        obj, workspace, context, decision = await self._object(
            subject, identity, Action.EVALUATION_MANAGE
        )
        if obj.status != "active":
            raise InvalidMutation("Disabled dataset cannot receive a new version")
        previous = await self._store.get_version(
            subject.tenant_id, identity, request.expected_version
        )
        manifest = request.request_manifest
        if previous is not None and previous.snapshot.schema_version == 2 and manifest is None:
            if "request_manifest" in request.model_fields_set:
                raise InvalidMutation("Appending a dataset cannot remove its explicit requests")
            manifest = previous.snapshot.request_manifest
        snapshot = await self._snapshot(
            subject,
            workspace,
            obj.id,
            request.expected_version + 1,
            request.fixtures,
            verify_bytes=True,
            request_manifest=manifest,
        )
        metadata = mutation_metadata(
            context,
            decision,
            Action.EVALUATION_MANAGE,
            key,
            {"operation": "append", "dataset_id": str(identity), **request.model_dump(mode="json")},
        )
        return await self._store.save(context, snapshot, metadata, None, request.expected_version)

    async def get_version(
        self, subject: AuthorizationSubject, identity: UUID, version: int
    ) -> EvaluationDatasetVersionView:
        obj, workspace, _, _ = await self._object(subject, identity, Action.EVALUATION_READ)
        record = await self._store.get_version(subject.tenant_id, identity, version)
        if record is None:
            raise ResourceNotFound("Evaluation dataset version not found")
        bindings = tuple(
            EvaluationFixtureBinding(
                fixture_key=v.fixture_key,
                source_version=v.source_version,
                source_registration_id=v.source_registration_id,
            )
            for v in record.snapshot.fixtures
        )
        current = await self._snapshot(
            subject,
            workspace,
            obj.id,
            version,
            bindings,
            verify_bytes=False,
            request_manifest=record.snapshot.request_manifest,
        )
        if current != record.snapshot:
            raise InvalidMutation("Evaluation dataset sources have changed or are no longer valid")
        return record

    async def get(
        self, subject: AuthorizationSubject, identity: UUID
    ) -> EvaluationDatasetVersionView:
        obj, _, _, _ = await self._object(subject, identity, Action.EVALUATION_READ)
        return await self.get_version(subject, identity, obj.current_version)

    async def verify_for_run(
        self, subject: AuthorizationSubject, identity: UUID, version: int
    ) -> EvaluationDatasetVersionView:
        record = await self.get_version(subject, identity, version)
        if record.dataset.status != "active":
            raise InvalidMutation("Disabled evaluation dataset cannot start a run")
        workspace = await self._platform.get_workspace(subject, record.snapshot.workspace_id)
        bindings = tuple(
            EvaluationFixtureBinding(
                fixture_key=v.fixture_key,
                source_version=v.source_version,
                source_registration_id=v.source_registration_id,
            )
            for v in record.snapshot.fixtures
        )
        checked = await self._snapshot(
            subject,
            workspace,
            identity,
            version,
            bindings,
            verify_bytes=True,
            request_manifest=record.snapshot.request_manifest,
        )
        if checked != record.snapshot:
            raise InvalidMutation("Evaluation run dataset bytes or provenance changed")
        return record

    async def recent(
        self, subject: AuthorizationSubject, limit: int
    ) -> tuple[tuple[EvaluationDatasetView, ...], bool]:
        if not 1 <= limit <= 50:
            raise InvalidMutation("Dataset listing limit is invalid")
        rows = await self._store.recent(subject.tenant_id, limit + 1)
        visible: list[EvaluationDatasetView] = []
        for row in rows[:limit]:
            try:
                visible.append((await self.get(subject, row.id)).dataset)
            except (AuthorizationDenied, ResourceNotFound):
                continue
        return tuple(visible), len(rows) > limit
