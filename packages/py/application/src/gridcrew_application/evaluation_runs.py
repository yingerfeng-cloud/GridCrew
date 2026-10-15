"""Authorize source-backed evaluation assignments, without scheduling from database state."""

from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from typing import Protocol
from uuid import UUID

from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.employee_assembly import AssemblyCandidateView
from gridcrew_contracts.evaluation_candidate_plans import PreviewCandidateEvaluation
from gridcrew_contracts.evaluation_datasets import EvaluationDatasetVersionView
from gridcrew_contracts.evaluation_runs import EvaluationCaseInputs, StartEvaluationRun
from gridcrew_contracts.evaluation_suites import EvaluationSuiteVersionView
from gridcrew_domain.assembly import payload_checksum
from gridcrew_domain.release_use import ReleasePurpose

from gridcrew_application import (
    ActorContext,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    InvalidMutation,
    PlatformService,
    ResourceAttributes,
    ResourceScope,
)
from gridcrew_application.artifacts import ArtifactService
from gridcrew_application.employee_assembly import AssemblyDraftService
from gridcrew_application.evaluation_candidate_plans import CandidateEvaluationPlanService
from gridcrew_application.evaluation_catalog import PRESET_CHECKSUM, evaluation_preset
from gridcrew_application.evaluation_datasets import EvaluationDatasetService
from gridcrew_application.evaluation_suites import EvaluationSuiteService
from gridcrew_application.execution import ExecutionFactService
from gridcrew_application.model_input_exports import case_input_payload
from gridcrew_application.policy import Action


class EvaluationCaseInputStore(Protocol):
    async def bindings(
        self, tenant: UUID, dataset: UUID, version: int
    ) -> dict[str, PayloadReference]: ...
    async def save(
        self,
        context: ActorContext,
        dataset: EvaluationDatasetVersionView,
        case_id: str,
        artifact: PayloadReference,
    ) -> PayloadReference: ...


class EvaluationActorReader(Protocol):
    async def actor(
        self, subject: AuthorizationSubject, candidate: AssemblyCandidateView
    ) -> AuthorizationSubject: ...


async def _chunks(raw: bytes) -> AsyncIterator[bytes]:
    yield raw


async def require_evaluation_action(
    authorization: AuthorizationService,
    subject: AuthorizationSubject,
    action: Action,
    scope: ResourceScope,
    identity: UUID,
    owner: UUID,
) -> ActorContext:
    context, decision = await authorization.authorize(
        principal_id=subject.principal_id,
        actor_type=subject.actor_type,
        authentication_method=subject.authentication_method,
        tenant_id=subject.tenant_id,
        request=AuthorizationRequest(
            action.value,
            "task"
            if action is Action.TASK_CREATE
            else "evaluation_dataset"
            if action is Action.EVALUATION_MANAGE
            else "evaluation_run",
            identity,
            scope,
        ),
        resource=ResourceAttributes(owner, "active"),
        source_fingerprint=subject.source_fingerprint,
        correlation_id=subject.correlation_id,
        trace_id=subject.trace_id,
    )
    if (
        context is None
        or not decision.allowed
        or (context.tenant_id, context.principal_id, context.actor_type)
        != (subject.tenant_id, subject.principal_id, subject.actor_type)
    ):
        raise AuthorizationDenied("Evaluation action is not currently authorized in this scope")
    return replace(
        context,
        policy_versions=tuple(sorted(set((*context.policy_versions, *decision.policy_versions)))),
        trace_parent=subject.trace_parent,
    )


class EvaluationCaseInputRegistrar:
    """Materialize only frozen goal/parameter bytes through the ordinary Artifact service.

    This is explicit dataset preparation, independent of starting/charging an evaluation.
    Partial Artifact uploads are idempotent and do not create Tasks or funding accounts.
    """

    def __init__(
        self,
        authorization: AuthorizationService,
        datasets: EvaluationDatasetService,
        artifacts: ArtifactService,
        store: EvaluationCaseInputStore,
    ) -> None:
        self._authorization, self._datasets, self._artifacts, self._store = (
            authorization,
            datasets,
            artifacts,
            store,
        )

    async def register(
        self, subject: AuthorizationSubject, identity: UUID, version: int
    ) -> dict[str, PayloadReference]:
        dataset = await self._datasets.verify_for_run(subject, identity, version)
        s = dataset.snapshot
        scope = ResourceScope(s.tenant_id, s.organization_id, s.workspace_id)
        await require_evaluation_action(
            self._authorization,
            subject,
            Action.EVALUATION_MANAGE,
            scope,
            identity,
            dataset.dataset.owner_principal_id,
        )
        existing = await self._store.bindings(subject.tenant_id, identity, version)
        for case in evaluation_preset().cases:
            approved = case_input_payload(case)
            reference = existing.get(case.case_id)
            if reference is None:
                token = payload_checksum(
                    {
                        "tenant": str(s.tenant_id),
                        "workspace": str(s.workspace_id),
                        "creator": str(subject.principal_id),
                        "case": case.case_id,
                        "checksum": approved.checksum,
                    }
                )
                obj = await self._artifacts.create_artifact(
                    subject,
                    workspace_id=s.workspace_id,
                    business_key=f"m3-eval-input-{token}",
                    title=f"合成评测输入 {case.case_id}",
                    idempotency_key=f"m3-eval-input-create:{token}",
                )
                uploaded = await self._artifacts.upload_version(
                    subject,
                    obj.id,
                    filename="evaluation-input.json",
                    media_type=approved.media_type,
                    chunks=_chunks(approved.content),
                    expected_checksum=approved.checksum,
                    idempotency_key=f"m3-eval-input-upload:{token}",
                )
                if uploaded.state != "committed":
                    raise InvalidMutation("Evaluation goal input upload is not committed")
                reference = PayloadReference(
                    artifact_id=obj.id,
                    artifact_version=uploaded.artifact_version.version,
                    checksum=uploaded.artifact_version.checksum,
                )
            await verify_case_artifact(
                self._artifacts,
                subject,
                scope,
                reference,
                approved.content,
                approved.checksum,
                approved.media_type,
            )
            context = await require_evaluation_action(
                self._authorization,
                subject,
                Action.EVALUATION_MANAGE,
                scope,
                identity,
                dataset.dataset.owner_principal_id,
            )
            existing[case.case_id] = await self._store.save(
                context, dataset, case.case_id, reference
            )
        if set(existing) != {c.case_id for c in evaluation_preset().cases}:
            raise InvalidMutation(
                "Registered evaluation input set differs from the frozen 60 cases"
            )
        return existing


async def verify_case_artifact(
    artifacts: ArtifactService,
    subject: AuthorizationSubject,
    scope: ResourceScope,
    reference: PayloadReference,
    expected: bytes,
    checksum: str,
    media_type: str,
) -> None:
    artifact = await artifacts.get_artifact(subject, reference.artifact_id)
    if (artifact.tenant_id, artifact.organization_id, artifact.workspace_id, artifact.status) != (
        scope.tenant_id,
        scope.organization_id,
        scope.workspace_id,
        "active",
    ):
        raise InvalidMutation("Evaluation Artifact is outside its exact active scope")
    source = await artifacts.download(subject, reference.artifact_id, reference.artifact_version)
    if (
        source.content,
        source.checksum,
        source.size_bytes,
        reference.checksum,
        source.media_type,
    ) != (expected, checksum, len(expected), checksum, media_type):
        raise InvalidMutation("Evaluation Artifact bytes differ from the frozen input corpus")


@dataclass(frozen=True, slots=True)
class EvaluationRunSource:
    context: ActorContext
    candidate: AssemblyCandidateView
    suite: EvaluationSuiteVersionView
    dataset: EvaluationDatasetVersionView
    cases: tuple[EvaluationCaseInputs, ...]
    configuration_checksum: str
    owner_principal_id: UUID


class EvaluationRunAuthorizer:
    def __init__(
        self,
        authorization: AuthorizationService,
        assembly: AssemblyDraftService,
        plans: CandidateEvaluationPlanService,
        suites: EvaluationSuiteService,
        datasets: EvaluationDatasetService,
        platform: PlatformService,
        execution: ExecutionFactService,
        actors: EvaluationActorReader,
        inputs: EvaluationCaseInputStore,
        artifacts: ArtifactService,
    ) -> None:
        self._authorization, self._assembly, self._plans = authorization, assembly, plans
        self._suites, self._datasets, self._platform = suites, datasets, platform
        self._execution, self._actors, self._inputs, self._artifacts = (
            execution,
            actors,
            inputs,
            artifacts,
        )

    async def prepare(
        self, subject: AuthorizationSubject, request: StartEvaluationRun
    ) -> EvaluationRunSource:
        request = StartEvaluationRun.model_validate(request.model_dump())
        history = await self._assembly.get_candidate_history(subject, request.release_id)
        candidate = history.receipt
        workspace = await self._platform.get_workspace(subject, candidate.evaluation_workspace_id)
        scope = ResourceScope(workspace.tenant_id, workspace.organization_id, workspace.id)
        actor = await self._actors.actor(subject, candidate)
        qualified = await self._execution.resolve_employee_release(
            actor,
            candidate.release_id,
            employee_id=candidate.snapshot.employee_id,
            purpose=ReleasePurpose.EVALUATION,
            organization_id=workspace.organization_id,
            workspace_id=workspace.id,
            evaluation_context_id=candidate.evaluation_context_id,
        )
        if qualified.checksum != candidate.checksum:
            raise InvalidMutation("Evaluation candidate changed during execution qualification")
        owner = qualified.owner_principal_id
        context = await require_evaluation_action(
            self._authorization, subject, Action.EVALUATION_RUN, scope, candidate.release_id, owner
        )
        await require_evaluation_action(
            self._authorization, subject, Action.TASK_CREATE, scope, candidate.release_id, owner
        )
        plan = await self._plans.preview(
            subject,
            candidate.release_id,
            PreviewCandidateEvaluation(
                candidate_checksum=request.candidate_checksum,
                suite_id=request.suite_id,
                suite_version=request.suite_version,
                suite_checksum=request.suite_checksum,
            ),
        )
        suite = await self._suites.verify_for_run(subject, request.suite_id, request.suite_version)
        definition = suite.snapshot.definition
        dataset = await self._datasets.verify_for_run(
            subject, definition.dataset.dataset_id, definition.dataset.version
        )
        if (
            history.status != "executable"
            or candidate.checksum != request.candidate_checksum
            or suite.checksum != request.suite_checksum
            or plan.configuration_status != "matches"
            or plan.release_id != candidate.release_id
            or plan.candidate_checksum != candidate.checksum
            or plan.suite_id != suite.suite.id
            or plan.suite_version != suite.snapshot.version
            or plan.suite_checksum != suite.checksum
            or plan.dataset != definition.dataset
            or dataset.checksum != definition.dataset.checksum
            or dataset.snapshot.preset_checksum != PRESET_CHECKSUM
            or (workspace.tenant_id, workspace.organization_id, workspace.id, workspace.status)
            != (
                subject.tenant_id,
                candidate.snapshot.scope.organization_id,
                candidate.evaluation_workspace_id,
                "active",
            )
            or (
                dataset.snapshot.tenant_id,
                dataset.snapshot.organization_id,
                dataset.snapshot.workspace_id,
            )
            != (workspace.tenant_id, workspace.organization_id, workspace.id)
        ):
            raise InvalidMutation(
                "Evaluation run candidate/suite/dataset configuration is unavailable or differs"
            )
        registered = await self._inputs.bindings(
            subject.tenant_id, dataset.dataset.id, dataset.snapshot.version
        )
        preset = evaluation_preset()
        if set(registered) != {c.case_id for c in preset.cases}:
            raise InvalidMutation("Evaluation run requires all 60 registered goal input Artifacts")
        fixtures = {(f.fixture_key, f.source_version): f for f in dataset.snapshot.fixtures}
        for source in preset.fixtures:
            fixed = fixtures[(source.fixture_key, source.version)]
            await verify_case_artifact(
                self._artifacts,
                actor,
                scope,
                fixed.artifact,
                source.content_utf8.encode("utf-8"),
                source.checksum,
                source.media_type,
            )
        cases = []
        for case in preset.cases:
            payload = case_input_payload(case)
            goal = registered[case.case_id]
            await verify_case_artifact(
                self._artifacts,
                actor,
                scope,
                goal,
                payload.content,
                payload.checksum,
                payload.media_type,
            )
            cases.append(
                EvaluationCaseInputs(
                    case_id=case.case_id,
                    goal_input=goal,
                    sources=tuple(
                        fixtures[(r.fixture_key, r.version)].artifact
                        for r in case.input_fixture_references
                    ),
                )
            )
        # Current caller authorization is repeated after all object reads, before any
        # execution/funding facts are written. Gateways still recheck on actual calls.
        context = await require_evaluation_action(
            self._authorization, subject, Action.EVALUATION_RUN, scope, candidate.release_id, owner
        )
        task_context = await require_evaluation_action(
            self._authorization, subject, Action.TASK_CREATE, scope, candidate.release_id, owner
        )
        context = replace(
            context,
            policy_versions=tuple(
                sorted(set((*context.policy_versions, *task_context.policy_versions)))
            ),
        )
        return EvaluationRunSource(
            context, candidate, suite, dataset, tuple(cases), plan.configuration_checksum, owner
        )
