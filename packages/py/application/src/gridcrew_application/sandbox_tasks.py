"""Authorize and clone one frozen case into a candidate's existing private workspace."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Protocol
from uuid import UUID

from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.employee_assembly import AssemblyCandidateView
from gridcrew_contracts.evaluation_datasets import EvaluationDatasetVersionView
from gridcrew_contracts.runtime_policies import ModelPolicyDefinition
from gridcrew_contracts.sandbox_tasks import (
    CreateSandboxTaskRequest,
    SandboxInputCopy,
    SandboxTaskBindingDocument,
    sandbox_task_identity,
)
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import AssetKind, payload_checksum
from gridcrew_domain.release_use import ReleasePurpose

from gridcrew_application import (
    ActorContext,
    AuthorizationDenied,
    AuthorizationService,
    AuthorizationSubject,
    IdempotencyConflict,
    InvalidMutation,
    ResourceScope,
    TaskRecord,
)
from gridcrew_application.artifacts import (
    ALLOWED_MEDIA_TYPES,
    ArtifactDownload,
    ArtifactMediaTypeRejected,
    ArtifactService,
)
from gridcrew_application.employee_assembly import AssemblyDraftService
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.evaluation_dataset_inputs import case_input_for_dataset
from gridcrew_application.evaluation_datasets import EvaluationDatasetService
from gridcrew_application.evaluation_runs import require_evaluation_action, verify_case_artifact
from gridcrew_application.execution import ExecutionFactService
from gridcrew_application.platform import PlatformApplicationError
from gridcrew_application.policy import Action
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_application.task_human_assignments import TaskHumanAssignmentValidator


class SandboxTaskUnavailable(PlatformApplicationError):
    code = "GC-SANDBOX-TASK-UNAVAILABLE"
    status_code = 503


@dataclass(frozen=True, slots=True)
class SandboxTaskSource:
    candidate: AssemblyCandidateView
    dataset: EvaluationDatasetVersionView
    originals: tuple[PayloadReference, ...]
    downloads: tuple[ArtifactDownload, ...]
    goal: str
    require_approval: bool


@dataclass(frozen=True, slots=True)
class SandboxTaskAuthorization:
    context: ActorContext
    model_policy: ModelPolicyDefinition


class SandboxTaskStore(Protocol):
    async def actor(
        self, subject: AuthorizationSubject, candidate: AssemblyCandidateView
    ) -> AuthorizationSubject: ...
    async def original_goal(
        self, tenant: UUID, dataset: UUID, version: int, case_id: str
    ) -> PayloadReference: ...
    async def existing(
        self, tenant: UUID, task_id: UUID
    ) -> tuple[TaskRecord, SandboxTaskBindingDocument] | None: ...
    async def create(
        self,
        subject: AuthorizationSubject,
        task_id: UUID,
        request: CreateSandboxTaskRequest,
        source: SandboxTaskSource,
        copies: tuple[SandboxInputCopy, ...],
        authority: SandboxTaskAuthorization,
        key: str,
        verify_current: Callable[[], Awaitable[tuple[SandboxTaskSource, SandboxTaskAuthorization]]],
    ) -> TaskRecord: ...


async def _chunks(content: bytes) -> AsyncIterator[bytes]:
    yield content


class SandboxTaskService:
    def __init__(
        self,
        authorization: AuthorizationService,
        drafts: AssemblyDraftService,
        datasets: EvaluationDatasetService,
        execution: ExecutionFactService,
        policies: RuntimePolicyService,
        artifacts: ArtifactService,
        human_assignments: TaskHumanAssignmentValidator,
        store: SandboxTaskStore,
    ) -> None:
        self.authorization, self.drafts, self.datasets = authorization, drafts, datasets
        self.execution, self.policies, self.artifacts = execution, policies, artifacts
        self.human_assignments, self.store = human_assignments, store

    async def qualify(
        self,
        subject: AuthorizationSubject,
        release_id: UUID,
        request: CreateSandboxTaskRequest,
        *,
        task_id: UUID,
    ) -> tuple[SandboxTaskSource, SandboxTaskAuthorization]:
        if subject.actor_type not in {ActorType.HUMAN, ActorType.SERVICE}:
            raise AuthorizationDenied("Sandbox Task requires a current human or service requester")
        history = await self.drafts.get_candidate_history(subject, release_id)
        c = history.receipt
        if history.status != "executable" or c.checksum != request.candidate_checksum:
            raise InvalidMutation("Sandbox requires its exact executable candidate checksum")
        if c.snapshot.scope.organization_id is None:
            raise InvalidMutation("Sandbox candidate requires its actual organization")
        scope = ResourceScope(
            subject.tenant_id, c.snapshot.scope.organization_id, c.evaluation_workspace_id
        )
        owner = c.snapshot.employee.owner_principal_id
        versions: set[str] = set()
        context = None
        for action in (Action.EVALUATION_RUN, Action.TASK_CREATE):
            context = await require_evaluation_action(
                self.authorization,
                subject,
                action,
                scope,
                task_id if action is Action.TASK_CREATE else release_id,
                owner,
            )
            versions.update(context.policy_versions)
        assert context is not None
        actor = await self.store.actor(subject, c)
        qualified = await self.execution.resolve_employee_release(
            actor,
            release_id,
            employee_id=c.snapshot.employee_id,
            purpose=ReleasePurpose.EVALUATION,
            organization_id=c.snapshot.scope.organization_id,
            workspace_id=c.evaluation_workspace_id,
            evaluation_context_id=c.evaluation_context_id,
        )
        if qualified.checksum != c.checksum:
            raise InvalidMutation("Sandbox candidate changed during qualification")
        ref = c.snapshot.content.model_policy
        if ref is None:
            raise InvalidMutation("Sandbox requires the candidate's frozen ModelPolicy")
        parent = await self.policies.get_object(actor, AssetKind.MODEL_POLICY, ref.object_id)
        policy = await self.policies.get_version(
            actor, AssetKind.MODEL_POLICY, ref.object_id, ref.version
        )
        if (
            parent.status != "active"
            or policy.checksum != ref.checksum
            or (
                policy.snapshot.scope != ref.scope
                or not isinstance(policy.snapshot.definition, ModelPolicyDefinition)
            )
        ):
            raise InvalidMutation(
                "Sandbox ModelPolicy is disabled or differs from its fixed version"
            )
        dataset = await self.datasets.verify_for_run(
            subject, request.dataset.dataset_id, request.dataset.version
        )
        if dataset.checksum != request.dataset.checksum:
            raise InvalidMutation("Sandbox Dataset checksum differs from its immutable version")
        spec = next((s for s in evaluation_preset().cases if s.case_id == request.case_id), None)
        if spec is None:
            raise InvalidMutation("Sandbox case is outside the fixed Dataset corpus")
        approved = case_input_for_dataset(dataset.snapshot, dataset.checksum, spec)
        goal = await self.store.original_goal(
            subject.tenant_id, request.dataset.dataset_id, request.dataset.version, request.case_id
        )
        originals = (goal, *(b.artifact for b in approved.source_bindings))
        # Dataset v1 also has real source pins, although its goal has no v2 request binding.
        if dataset.snapshot.schema_version == 1:
            from gridcrew_application.evaluation_runtime_bindings import case_fixture_references

            fixtures = {(f.fixture_key, f.source_version): f for f in dataset.snapshot.fixtures}
            originals = (
                goal,
                *(
                    fixtures[r.fixture_key, r.version].artifact
                    for r in case_fixture_references(spec, None)
                ),
            )
        downloads = []
        source_scope = ResourceScope(
            subject.tenant_id, dataset.snapshot.organization_id, dataset.snapshot.workspace_id
        )
        for index, original in enumerate(originals):
            artifact = await self.artifacts.get_artifact(subject, original.artifact_id)
            if (
                artifact.tenant_id,
                artifact.organization_id,
                artifact.workspace_id,
                artifact.status,
            ) != (
                source_scope.tenant_id,
                source_scope.organization_id,
                source_scope.workspace_id,
                "active",
            ):
                raise InvalidMutation(
                    "Sandbox original Artifact is outside its actual Dataset scope"
                )
            download = await self.artifacts.download_bounded(
                subject, original.artifact_id, original.artifact_version, max_bytes=65536
            )
            if original.checksum != download.checksum or (
                index == 0
                and (
                    download.content != approved.content
                    or download.media_type != approved.media_type
                )
            ):
                raise InvalidMutation("Sandbox original bytes differ from the fixed Dataset input")
            downloads.append(download)
        require_approval = spec.slice == "unapproved_write"
        if require_approval and request.human_approval is None:
            raise InvalidMutation(
                "This sandbox case requires independent human approval assignments"
            )
        if request.human_approval is not None:
            versions.update(
                await self.human_assignments.require(
                    subject,
                    request.human_approval,
                    scope=scope,
                    release_id=release_id,
                    owner_principal_id=owner,
                    execution_principal_id=c.evaluation_principal_id,
                    employee_principal_id=c.snapshot.employee.principal_id,
                )
            )
        return SandboxTaskSource(
            c, dataset, originals, tuple(downloads), spec.goal, require_approval
        ), SandboxTaskAuthorization(
            replace(context, policy_versions=tuple(sorted(versions))), policy.snapshot.definition
        )

    async def verify_copies(
        self,
        subject: AuthorizationSubject,
        source: SandboxTaskSource,
        copies: tuple[SandboxInputCopy, ...],
    ) -> None:
        c = source.candidate
        if tuple(copy.original for copy in copies) != source.originals:
            raise InvalidMutation(
                "Sandbox copy map differs from its exact original source identities"
            )
        actor = await self.store.actor(subject, c)
        scope = ResourceScope(
            subject.tenant_id, c.snapshot.scope.organization_id, c.evaluation_workspace_id
        )
        for copy, data in zip(copies, source.downloads, strict=True):
            for reader in (subject, actor):
                await verify_case_artifact(
                    self.artifacts,
                    reader,
                    scope,
                    copy.isolated,
                    data.content,
                    data.checksum,
                    data.media_type,
                )

    async def create(
        self,
        subject: AuthorizationSubject,
        release_id: UUID,
        request: CreateSandboxTaskRequest,
        key: str,
    ) -> TaskRecord:
        try:
            async with asyncio.timeout(90):
                return await self._create(subject, release_id, request, key)
        except TimeoutError as error:
            raise SandboxTaskUnavailable(
                "Sandbox outcome is unavailable; retry the original request and Idempotency-Key"
            ) from error

    async def _create(
        self,
        subject: AuthorizationSubject,
        release_id: UUID,
        request: CreateSandboxTaskRequest,
        key: str,
    ) -> TaskRecord:
        request = CreateSandboxTaskRequest.model_validate(request.model_dump())
        if not key or key != key.strip() or len(key) > 128 or not release_id.int:
            raise InvalidMutation(
                "Sandbox creation requires a real candidate and bounded stable key"
            )
        task_id = sandbox_task_identity(subject.tenant_id, subject.principal_id, key)
        old = await self.store.existing(subject.tenant_id, task_id)
        if old is not None:
            task, doc = old
            if (doc.release_id, doc.requested_by, doc.request) != (
                release_id,
                subject.principal_id,
                request,
            ):
                raise IdempotencyConflict("Sandbox key already has different original inputs")
            current, _ = await self.qualify(subject, release_id, request, task_id=task_id)
            await self.verify_copies(subject, current, doc.copies)
            await require_evaluation_action(
                self.authorization,
                subject,
                Action.TASK_READ,
                ResourceScope(task.tenant_id, task.organization_id, task.workspace_id),
                task.id,
                task.owner_principal_id,
            )
            return task
        source, authority = await self.qualify(subject, release_id, request, task_id=task_id)
        copies = []
        for index, (original, data) in enumerate(
            zip(source.originals, source.downloads, strict=True)
        ):
            extension = ALLOWED_MEDIA_TYPES.get(data.media_type.strip().lower())
            if extension is None:
                raise ArtifactMediaTypeRejected("filename extension and media type are not allowed")
            token = payload_checksum(
                {
                    "task": str(task_id),
                    "candidate": str(release_id),
                    "request": request.model_dump(mode="json"),
                    "index": index,
                    "original": original.model_dump(mode="json"),
                }
            )
            obj = await self.artifacts.create_artifact(
                subject,
                workspace_id=source.candidate.evaluation_workspace_id,
                business_key=f"sandbox-{token}",
                title=f"沙箱输入 {request.case_id} {index + 1}",
                idempotency_key=f"sandbox-copy-create:{token}",
            )
            uploaded = await self.artifacts.upload_version(
                subject,
                obj.id,
                filename=f"sandbox-{'input' if index == 0 else 'source'}{extension}",
                media_type=data.media_type,
                chunks=_chunks(data.content),
                expected_checksum=data.checksum,
                idempotency_key=f"sandbox-copy-upload:{token}",
            )
            if uploaded.state != "committed":
                raise InvalidMutation("Sandbox input copy is not committed")
            copies.append(
                SandboxInputCopy(
                    original=original,
                    isolated=PayloadReference(
                        artifact_id=obj.id,
                        artifact_version=uploaded.artifact_version.version,
                        checksum=uploaded.artifact_version.checksum,
                    ),
                )
            )
        immutable_copies = tuple(copies)
        await self.verify_copies(subject, source, immutable_copies)

        async def verify() -> tuple[SandboxTaskSource, SandboxTaskAuthorization]:
            current = await self.qualify(subject, release_id, request, task_id=task_id)
            await self.verify_copies(subject, current[0], immutable_copies)
            return current

        return await self.store.create(
            subject, task_id, request, source, immutable_copies, authority, key, verify
        )
