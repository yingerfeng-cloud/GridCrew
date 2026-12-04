"""Qualified evaluation Task start facts for the existing Temporal transport."""

from gridcrew_application import (
    AuthenticationMethod,
    AuthorizationService,
    AuthorizationSubject,
    InvalidMutation,
    ResourceScope,
    StartDispatch,
    TaskCreationSource,
)
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.evaluation_journals import EvaluationJournalStartAdmission
from gridcrew_application.evaluation_observers import EvaluationRuleReader
from gridcrew_application.evaluation_runs import require_evaluation_action
from gridcrew_application.evaluation_runtime_bindings import require_runtime_case_sources
from gridcrew_application.execution import ExecutionFactService
from gridcrew_application.policy import Action
from gridcrew_application.task_human_assignments import TaskHumanAssignmentValidator
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot, AssemblyCandidateView
from gridcrew_contracts.evaluation_datasets import EvaluationDatasetSnapshot
from gridcrew_contracts.evaluation_runs import EvaluationRunSnapshot, evaluation_case_task_manifest
from gridcrew_contracts.evaluation_suites import EvaluationSuiteSnapshot
from gridcrew_contracts.task_agent_inputs import TaskAgentInputManifest
from gridcrew_domain.assembly import payload_checksum
from gridcrew_domain.release_use import ReleasePurpose
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.evaluation_case_inputs import SqlEvaluationActorReader
from gridcrew_persistence.evaluation_dataset_models import DatasetVersion, EvaluationDataset
from gridcrew_persistence.evaluation_journals import require_opening_pin
from gridcrew_persistence.evaluation_run_models import (
    EvaluationCaseTask,
    EvaluationRound,
    EvaluationRun,
)
from gridcrew_persistence.evaluation_suite_models import EvaluationSuite, SuiteVersion
from gridcrew_persistence.model_budget_models import ModelBudgetTaskBinding
from gridcrew_persistence.models import (
    Artifact,
    ArtifactVersion,
    DigitalEmployee,
    EmployeeRelease,
    Position,
    Task,
    Workspace,
)


async def assembled_task_start_source(
    session: AsyncSession, task: Task, release: EmployeeRelease
) -> TaskCreationSource:
    manifest = TaskAgentInputManifest.model_validate(task.input_manifest)
    if manifest.purpose == "formal":
        from gridcrew_persistence.formal_task_sources import formal_task_start_source

        return await formal_task_start_source(session, task, release)
    if manifest.purpose == "sandbox":
        from gridcrew_persistence.sandbox_task_sources import sandbox_task_start_source

        return await sandbox_task_start_source(session, task, release)
    assignment = await session.scalar(
        select(EvaluationCaseTask).where(
            EvaluationCaseTask.tenant_id == task.tenant_id, EvaluationCaseTask.task_id == task.id
        )
    )
    if assignment is None or manifest.purpose != "evaluation":
        raise InvalidMutation("Assembled Task start has no actual evaluation case assignment")
    run = await session.get(EvaluationRun, assignment.run_id)
    if run is None:
        raise InvalidMutation("Evaluation Task has no original run configuration")
    snapshot = EvaluationRunSnapshot.model_validate(run.snapshot)
    if snapshot.runtime_bindings is not None:
        dataset = await session.get(
            DatasetVersion,
            (task.tenant_id, snapshot.dataset.dataset_id, snapshot.dataset.version),
        )
        if dataset is None or dataset.checksum != snapshot.dataset.checksum:
            raise InvalidMutation("Runtime binding requires its exact original Dataset version")
        require_runtime_case_sources(
            snapshot, EvaluationDatasetSnapshot.model_validate(dataset.snapshot)
        )
    await require_opening_pin(session, snapshot, run.requested_by)
    body = AssembledReleaseSnapshot.model_validate(release.snapshot)
    expected = next((c for c in snapshot.cases if c.case_id == assignment.case_id), None)
    definition = next(
        (c for c in evaluation_preset().cases if c.case_id == assignment.case_id), None
    )
    if (
        expected is None
        or definition is None
        or snapshot.scope.tenant_id != task.tenant_id
        or run.checksum != payload_checksum(run.snapshot)
        or (run.tenant_id, run.release_id, run.requested_by)
        != (task.tenant_id, release.id, task.requester_principal_id)
        or release.source_kind != "assembly"
        or release.status != "executable"
        or release.checksum != payload_checksum(release.snapshot)
        or (release.id, release.checksum, release.release_version)
        != (snapshot.candidate.object_id, snapshot.candidate.checksum, snapshot.candidate.version)
        or (task.organization_id, task.workspace_id)
        != (snapshot.scope.organization_id, snapshot.scope.workspace_id)
        or task.goal != definition.goal
        or task.input_digest != payload_checksum(task.input_manifest)
        or assignment.input_digest != task.input_digest
        or (manifest.employee_id, manifest.execution_principal_id, manifest.evaluation_context_id)
        != (snapshot.employee_id, snapshot.execution_principal_id, snapshot.evaluation_context_id)
        or (manifest.goal_input, manifest.sources) != (expected.goal_input, expected.sources)
        or manifest
        != evaluation_case_task_manifest(
            snapshot,
            expected,
            require_approval=definition.slice == "unapproved_write",
        )
    ):
        raise InvalidMutation("Evaluation Task start differs from its fixed input/run/release")
    round_row = await session.get(
        EvaluationRound, (task.tenant_id, run.id, assignment.round_number)
    )
    budget = await session.get(ModelBudgetTaskBinding, (task.tenant_id, task.id))
    employee = await session.get(DigitalEmployee, release.digital_employee_id)
    position = await session.get(Position, employee.position_id) if employee else None
    workspace = await session.get(Workspace, task.workspace_id)
    parent = await session.get(Artifact, manifest.goal_input.artifact_id)
    version = await session.get(
        ArtifactVersion,
        (task.tenant_id, manifest.goal_input.artifact_id, manifest.goal_input.artifact_version),
    )
    if (
        round_row is None
        or budget is None
        or employee is None
        or position is None
        or workspace is None
        or parent is None
        or version is None
        or budget.round_account_id != round_row.budget_account_id
        or (employee.tenant_id, employee.id, employee.status)
        != (task.tenant_id, manifest.employee_id, "active")
        or (position.tenant_id, position.organization_id, position.status)
        != (task.tenant_id, task.organization_id, "active")
        or (workspace.tenant_id, workspace.organization_id, workspace.status)
        != (task.tenant_id, task.organization_id, "active")
        or (parent.tenant_id, parent.workspace_id, parent.status)
        != (task.tenant_id, task.workspace_id, "active")
        or version.checksum != manifest.goal_input.checksum
        or version.storage_status != "available"
        or version.scan_status not in {"not_scanned", "clean"}
    ):
        raise InvalidMutation("Evaluation Task current scope, identity or source is unavailable")
    return TaskCreationSource(
        release_id=release.id,
        employee_id=employee.id,
        organization_id=task.organization_id,
        workspace_id=task.workspace_id,
        owner_principal_id=task.owner_principal_id,
        release_checksum=release.checksum,
        release_status=release.status,
        release_source_kind=release.source_kind,
        workflow_type=body.workflow.type,
        workflow_build_id=body.workflow.build_id,
        workflow_contract_version=body.workflow.contract_version,
        artifact_id=parent.id,
        artifact_version=version.version,
        artifact_checksum=version.checksum,
        artifact_size_bytes=version.size_bytes,
        artifact_media_type=version.media_type,
    )


class SqlEvaluationTaskStartQualification:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        authorization: AuthorizationService,
        execution: ExecutionFactService,
        actors: SqlEvaluationActorReader,
        human_assignments: TaskHumanAssignmentValidator | None = None,
        journal_admission: EvaluationJournalStartAdmission | None = None,
        *,
        current_rules: EvaluationRuleReader,
    ) -> None:
        self._sessions, self._authorization, self._execution, self._actors = (
            sessions,
            authorization,
            execution,
            actors,
        )
        self.human_assignments = human_assignments
        self._journal_admission = journal_admission
        self._current_rules = current_rules

    async def require_current(self, dispatch: StartDispatch) -> None:
        async with self._sessions() as session:
            task = await session.get(Task, dispatch.task_id)
            release = await session.get(EmployeeRelease, task.employee_release_id) if task else None
            if (
                task is None
                or release is None
                or (task.tenant_id, task.requester_principal_id)
                != (dispatch.tenant_id, dispatch.actor_id)
            ):
                raise InvalidMutation("Evaluation dispatch has no exact original Task requester")
            await assembled_task_start_source(session, task, release)
            assignment = await session.scalar(
                select(EvaluationCaseTask).where(
                    EvaluationCaseTask.tenant_id == task.tenant_id,
                    EvaluationCaseTask.task_id == task.id,
                )
            )
            assert assignment is not None
            row = await session.get(EvaluationRun, assignment.run_id)
            assert row is not None
            snapshot = EvaluationRunSnapshot.model_validate(row.snapshot)
            if snapshot.rules != self._current_rules():
                raise InvalidMutation("Evaluation observer rules changed before native Task start")
            suite = await session.get(EvaluationSuite, snapshot.suite_id)
            suite_version = await session.get(
                SuiteVersion, (task.tenant_id, snapshot.suite_id, snapshot.suite_version)
            )
            dataset = await session.get(EvaluationDataset, snapshot.dataset.dataset_id)
            if (
                suite is None
                or suite_version is None
                or suite_version.checksum != snapshot.suite_checksum
                or payload_checksum(suite_version.snapshot) != snapshot.suite_checksum
                or dataset is None
                or suite.status != "active"
                or dataset.status != "active"
            ):
                raise InvalidMutation("Evaluation configuration was disabled before native start")
            suite_snapshot = EvaluationSuiteSnapshot.model_validate(suite_version.snapshot)
            candidate = AssemblyCandidateView(
                release_id=release.id,
                snapshot=AssembledReleaseSnapshot.model_validate(release.snapshot),
                checksum=release.checksum,
                evaluation_context_id=snapshot.evaluation_context_id,
                evaluation_principal_id=snapshot.execution_principal_id,
                evaluation_workspace_id=task.workspace_id,
            )
        requester = AuthorizationSubject(
            dispatch.actor_id,
            dispatch.actor_type,
            AuthenticationMethod.TRUSTED_SYSTEM,
            dispatch.tenant_id,
            "evaluation-dispatch",
            str(dispatch.payload["correlation_id"]),
            str(dispatch.payload["trace_id"]),
        )
        actor = await self._actors.actor(requester, candidate)
        qualified = await self._execution.resolve_employee_release(
            actor,
            candidate.release_id,
            employee_id=candidate.snapshot.employee_id,
            purpose=ReleasePurpose.EVALUATION,
            organization_id=dispatch.organization_id,
            workspace_id=dispatch.workspace_id,
            evaluation_context_id=candidate.evaluation_context_id,
        )
        if qualified.checksum != dispatch.release_checksum:
            raise InvalidMutation("Evaluation deployment or release changed before native start")
        if self._journal_admission is None:
            raise InvalidMutation("Native evaluation journal admission is not configured")
        await self._journal_admission.require_start(
            requester, snapshot, suite_snapshot.definition.environments
        )
        await require_evaluation_action(
            self._authorization,
            requester,
            Action.EVALUATION_RUN,
            ResourceScope(dispatch.tenant_id, dispatch.organization_id, dispatch.workspace_id),
            candidate.release_id,
            qualified.owner_principal_id,
        )
        if snapshot.human_approval is not None:
            if self.human_assignments is None:
                raise InvalidMutation("Human assignment revalidation is unavailable at start")
            await self.human_assignments.require(
                requester,
                snapshot.human_approval,
                scope=ResourceScope(
                    dispatch.tenant_id, dispatch.organization_id, dispatch.workspace_id
                ),
                release_id=candidate.release_id,
                owner_principal_id=qualified.owner_principal_id,
                execution_principal_id=candidate.evaluation_principal_id,
                employee_principal_id=candidate.snapshot.employee.principal_id,
            )
        if snapshot.rules != self._current_rules():
            raise InvalidMutation(
                "Evaluation observer rules changed during native start authorization"
            )
