"""Read the exact Task/Run/Dataset binding before accepting a v2 synthetic request."""

from uuid import UUID, uuid5

from gridcrew_application import InvalidMutation
from gridcrew_application.artifacts import ArtifactDownload
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.evaluation_dataset_inputs import case_input_for_dataset
from gridcrew_application.evaluation_runtime_bindings import resolve_runtime_case_sources
from gridcrew_application.model_input_exports import ApprovedModelPayload, classify_model_input
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.evaluation_datasets import EvaluationDatasetSnapshot
from gridcrew_contracts.evaluation_requests import CASE_INPUT_PROFILE_V2
from gridcrew_contracts.evaluation_runs import (
    EVALUATION_RUN_NAMESPACE,
    EvaluationRunSnapshot,
    evaluation_case_task_manifest,
)
from gridcrew_contracts.evaluation_suites import EvaluationSuiteSnapshot
from gridcrew_contracts.json_values import JsonShapeError, decode_json
from gridcrew_contracts.task_agent_inputs import TaskAgentInputManifest
from gridcrew_domain.assembly import payload_checksum
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.assembly_models import (
    EmployeeEvaluationContext,
    EmployeeReleaseEvaluationBinding,
)
from gridcrew_persistence.evaluation_dataset_models import DatasetVersion, EvaluationDataset
from gridcrew_persistence.evaluation_run_models import (
    EvaluationCaseInput,
    EvaluationCaseTask,
    EvaluationRun,
)
from gridcrew_persistence.evaluation_suite_models import EvaluationSuite, SuiteVersion
from gridcrew_persistence.models import Artifact, ArtifactVersion, EmployeeRelease, Task


async def classify_task_model_input(
    session: AsyncSession,
    tenant: UUID,
    task_id: UUID,
    reference: PayloadReference,
    source: ArtifactDownload,
    *,
    historical: bool = False,
) -> ApprovedModelPayload:
    """Keep legacy classification DB-free; a v2 profile alone never grants approval."""
    try:
        return classify_model_input(source)
    except InvalidMutation as original:
        try:
            value = decode_json(source.content, max_bytes=65536, max_depth=32, max_nodes=8192)
        except JsonShapeError:
            raise original from None
        if not isinstance(value, dict) or value.get("profile") != CASE_INPUT_PROFILE_V2:
            raise original from None
    approved = await approved_evaluation_request(
        session, tenant, task_id, reference, historical=historical
    )
    if approved is None:
        raise InvalidMutation("Synthetic v2 case input has no exact evaluation request binding")
    return classify_model_input(source, approved_case_input=approved)


async def approved_evaluation_request(
    session: AsyncSession,
    tenant: UUID,
    task_id: UUID,
    reference: PayloadReference,
    *,
    historical: bool = False,
) -> ApprovedModelPayload | None:
    """Only immutable v2 goal input registered for this exact evaluation Task qualifies."""
    if type(historical) is not bool or not tenant.int or not task_id.int:
        raise InvalidMutation("Evaluation request binding requires exact typed identities")
    try:
        return await _approved(session, tenant, task_id, reference, historical=historical)
    except (ValidationError, ValueError):
        raise InvalidMutation(
            "Evaluation request binding has invalid immutable source data"
        ) from None


async def _approved(
    session: AsyncSession,
    tenant: UUID,
    task_id: UUID,
    reference: PayloadReference,
    *,
    historical: bool,
) -> ApprovedModelPayload | None:
    task = await session.get(Task, task_id, populate_existing=True)
    if task is None:
        return None
    if (task.tenant_id, task.id) != (tenant, task_id):
        raise InvalidMutation("Evaluation request Task belongs to another tenant")
    assignments = list(
        (
            await session.scalars(
                select(EvaluationCaseTask)
                .where(
                    EvaluationCaseTask.tenant_id == tenant, EvaluationCaseTask.task_id == task_id
                )
                .limit(2)
                .execution_options(populate_existing=True)
            )
        ).all()
    )
    if not assignments:
        return None
    if len(assignments) != 1:
        raise InvalidMutation("Evaluation request requires one unique actual Task assignment")
    assignment = assignments[0]
    if (
        (assignment.tenant_id, assignment.task_id) != (tenant, task_id)
        or type(assignment.round_number) is not int
        or assignment.round_number not in (1, 2, 3)
    ):
        raise InvalidMutation("Evaluation request assignment identity differs")
    run = await session.get(EvaluationRun, assignment.run_id, populate_existing=True)
    if run is None or (run.tenant_id, run.id) != (tenant, assignment.run_id):
        raise InvalidMutation("Evaluation request has no exact original Run")
    dataset = await session.get(
        DatasetVersion, (tenant, run.dataset_id, run.dataset_version), populate_existing=True
    )
    if dataset is None or dataset.tenant_id != tenant:
        raise InvalidMutation("Evaluation request has no original Dataset version")
    if not isinstance(dataset.snapshot, dict):
        raise InvalidMutation("Evaluation request Dataset snapshot is not an object")
    # Legacy exact-byte allowlists keep their established path and need no v2 approval.
    if dataset.snapshot.get("schema_version", 1) == 1:
        return None
    data = EvaluationDatasetSnapshot.model_validate(dataset.snapshot)
    snapshot = EvaluationRunSnapshot.model_validate(run.snapshot)
    if (
        data.schema_version != 2
        or (dataset.dataset_id, dataset.version) != (run.dataset_id, run.dataset_version)
        or (data.tenant_id, data.dataset_id, data.version)
        != (tenant, dataset.dataset_id, dataset.version)
        or payload_checksum(dataset.snapshot) != dataset.checksum
        or payload_checksum(data.model_dump(mode="json")) != dataset.checksum
        or snapshot.dataset.dataset_id != dataset.dataset_id
        or snapshot.dataset.version != dataset.version
        or snapshot.dataset.checksum != dataset.checksum
        or payload_checksum(run.snapshot) != run.checksum
        or payload_checksum(snapshot.model_dump(mode="json")) != run.checksum
        or (snapshot.run_id, snapshot.scope.tenant_id) != (run.id, tenant)
        or (run.organization_id, run.workspace_id) != (task.organization_id, task.workspace_id)
        or (snapshot.scope.organization_id, snapshot.scope.workspace_id)
        != (task.organization_id, task.workspace_id)
        or (data.organization_id, data.workspace_id) != (task.organization_id, task.workspace_id)
        or (run.employee_id, run.release_id, run.evaluation_context_id)
        != (snapshot.employee_id, snapshot.candidate.object_id, snapshot.evaluation_context_id)
        or run.release_id != task.employee_release_id
        or run.requested_by != task.requester_principal_id
        or task.id
        != uuid5(
            EVALUATION_RUN_NAMESPACE,
            f"{run.id}:{assignment.round_number}:{assignment.case_id}",
        )
    ):
        raise InvalidMutation("Evaluation request Run, Task or Dataset scope/pins differ")
    suite = await session.get(
        SuiteVersion, (tenant, run.suite_id, run.suite_version), populate_existing=True
    )
    parent = await session.get(EvaluationSuite, run.suite_id, populate_existing=True)
    data_parent = await session.get(EvaluationDataset, dataset.dataset_id, populate_existing=True)
    if suite is None or parent is None or data_parent is None:
        raise InvalidMutation("Evaluation request has no original scoped Suite/Dataset parents")
    suite_snapshot = EvaluationSuiteSnapshot.model_validate(suite.snapshot)
    expected_scope = (tenant, task.organization_id, task.workspace_id)
    if (
        (suite.tenant_id, suite.suite_id, suite.version)
        != (tenant, run.suite_id, run.suite_version)
        or (snapshot.suite_id, snapshot.suite_version, snapshot.suite_checksum)
        != (suite.suite_id, suite.version, suite.checksum)
        or payload_checksum(suite.snapshot) != suite.checksum
        or payload_checksum(suite_snapshot.model_dump(mode="json")) != suite.checksum
        or (suite_snapshot.suite_id, suite_snapshot.version) != (suite.suite_id, suite.version)
        or (suite_snapshot.tenant_id, suite_snapshot.organization_id, suite_snapshot.workspace_id)
        != expected_scope
        or (parent.tenant_id, parent.organization_id, parent.workspace_id) != expected_scope
        or (data_parent.tenant_id, data_parent.organization_id, data_parent.workspace_id)
        != expected_scope
        or parent.id != suite.suite_id
        or data_parent.id != dataset.dataset_id
        or type(parent.current_version) is not int
        or type(data_parent.current_version) is not int
        or parent.current_version < suite.version
        or data_parent.current_version < dataset.version
        or parent.status not in ({"active", "disabled"} if historical else {"active"})
        or data_parent.status not in ({"active", "disabled"} if historical else {"active"})
        or (suite.dataset_id, suite.dataset_version) != (dataset.dataset_id, dataset.version)
        or suite_snapshot.definition.dataset != snapshot.dataset
        or (suite.model_policy_id, suite.model_policy_version)
        != (
            suite_snapshot.definition.model_policy.object_id,
            suite_snapshot.definition.model_policy.version,
        )
        or (suite.autonomy_policy_id, suite.autonomy_policy_version)
        != (
            suite_snapshot.definition.autonomy_policy.object_id,
            suite_snapshot.definition.autonomy_policy.version,
        )
        or suite_snapshot.rules != snapshot.rules
        or suite_snapshot.definition.candidate_position_key != snapshot.position_key
    ):
        raise InvalidMutation("Evaluation request Suite/Dataset version or current scope differs")
    cases = [case for case in snapshot.cases if case.case_id == assignment.case_id]
    canonical_cases = [
        case for case in evaluation_preset().cases if case.case_id == assignment.case_id
    ]
    if len(cases) != 1 or len(canonical_cases) != 1:
        raise InvalidMutation("Evaluation request has no exact canonical assigned case")
    fixture_keys = {(f.fixture_key, f.source_version) for f in data.fixtures}
    if len(fixture_keys) != len(data.fixtures):
        raise InvalidMutation("Evaluation request Dataset repeats a source identity")
    try:
        resolved_sources = resolve_runtime_case_sources(snapshot.runtime_bindings, data)
    except KeyError:
        raise InvalidMutation("Evaluation request Dataset lacks its fixed case sources") from None
    if {case.case_id for case in snapshot.cases} != resolved_sources.keys() or any(
        case.sources != resolved_sources[case.case_id] for case in snapshot.cases
    ):
        raise InvalidMutation("Evaluation request Run sources differ from its exact Dataset")
    case, canonical = cases[0], canonical_cases[0]
    manifest = TaskAgentInputManifest.model_validate(task.input_manifest)
    if (
        task.goal != canonical.goal
        or task.input_digest != payload_checksum(task.input_manifest)
        or task.input_digest != assignment.input_digest
        or manifest
        != evaluation_case_task_manifest(
            snapshot, case, require_approval=canonical.slice == "unapproved_write"
        )
        or case.goal_input != reference
    ):
        raise InvalidMutation("Evaluation request differs from the exact Task/case goal input")
    await _execution(session, tenant, task, run, snapshot, suite_snapshot, historical=historical)
    registered = await session.get(
        EvaluationCaseInput,
        (tenant, dataset.dataset_id, dataset.version, assignment.case_id),
        populate_existing=True,
    )
    artifact = await session.get(Artifact, reference.artifact_id, populate_existing=True)
    version = await session.get(
        ArtifactVersion,
        (tenant, reference.artifact_id, reference.artifact_version),
        populate_existing=True,
    )
    approved = case_input_for_dataset(
        data, dataset.checksum, canonical, runtime_bindings=snapshot.runtime_bindings
    )
    if tuple(binding.artifact for binding in approved.source_bindings) != case.sources:
        raise InvalidMutation("Evaluation request source identities differ from its actual Run")
    if (
        registered is None
        or artifact is None
        or version is None
        or (
            registered.tenant_id,
            registered.dataset_id,
            registered.dataset_version,
            registered.case_id,
        )
        != (tenant, dataset.dataset_id, dataset.version, assignment.case_id)
        or registered.preset_checksum != data.preset_checksum
        or (registered.artifact_id, registered.artifact_version, registered.checksum)
        != (reference.artifact_id, reference.artifact_version, reference.checksum)
        or (artifact.tenant_id, artifact.workspace_id, artifact.id)
        != (tenant, task.workspace_id, reference.artifact_id)
        or artifact.status not in ({"active", "disabled"} if historical else {"active"})
        or (version.tenant_id, version.artifact_id, version.version, version.checksum)
        != (tenant, reference.artifact_id, reference.artifact_version, reference.checksum)
        or version.storage_status != "available"
        or version.scan_status not in {"clean", "not_scanned"}
        or version.checksum != approved.checksum
        or version.size_bytes != len(approved.content)
        or version.media_type != approved.media_type
    ):
        raise InvalidMutation("Evaluation request does not match its registered immutable Artifact")
    return approved


async def _execution(
    session: AsyncSession,
    tenant: UUID,
    task: Task,
    run: EvaluationRun,
    snapshot: EvaluationRunSnapshot,
    suite: EvaluationSuiteSnapshot,
    *,
    historical: bool,
) -> None:
    release = await session.get(EmployeeRelease, task.employee_release_id, populate_existing=True)
    context = await session.get(
        EmployeeEvaluationContext, run.evaluation_context_id, populate_existing=True
    )
    binding = await session.get(
        EmployeeReleaseEvaluationBinding, (tenant, run.release_id), populate_existing=True
    )
    if release is None or context is None or binding is None:
        raise InvalidMutation("Evaluation request has no original release/execution binding")
    body = AssembledReleaseSnapshot.model_validate(release.snapshot)
    if (
        (release.tenant_id, release.id, release.digital_employee_id)
        != (tenant, snapshot.candidate.object_id, snapshot.employee_id)
        or release.source_kind != "assembly"
        or release.status not in ({"executable", "revoked"} if historical else {"executable"})
        or (release.release_version, release.checksum)
        != (snapshot.candidate.version, snapshot.candidate.checksum)
        or release.checksum != payload_checksum(release.snapshot)
        or release.checksum != payload_checksum(body.model_dump(mode="json"))
        or body.scope != snapshot.candidate.scope
        or (body.scope.tenant_id, body.scope.organization_id) != (tenant, task.organization_id)
        or body.employee_id != snapshot.employee_id
        or body.release_version != release.release_version
        or body.dependency_checksum != snapshot.dependency_checksum
        or body.dependency_checksum
        != payload_checksum(body.dependency_manifest.model_dump(mode="json"))
        or body.content.model_policy != suite.definition.model_policy
        or body.content.autonomy_policy != suite.definition.autonomy_policy
        or (
            context.tenant_id,
            context.id,
            context.employee_id,
            context.organization_id,
            context.workspace_id,
            context.principal_id,
        )
        != (
            tenant,
            snapshot.evaluation_context_id,
            snapshot.employee_id,
            task.organization_id,
            task.workspace_id,
            snapshot.execution_principal_id,
        )
        or (binding.tenant_id, binding.release_id, binding.employee_id, binding.context_id)
        != (tenant, release.id, snapshot.employee_id, context.id)
    ):
        raise InvalidMutation("Evaluation request release/execution scope or immutable pins differ")
