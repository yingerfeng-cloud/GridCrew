"""Independently reconstruct one sandbox input from its immutable Dataset and copy map."""

from dataclasses import replace
from decimal import Decimal

from gridcrew_application import InvalidMutation, TaskCreationSource
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.evaluation_dataset_inputs import case_input_for_dataset
from gridcrew_application.evaluation_runtime_bindings import case_fixture_references
from gridcrew_application.model_input_exports import ApprovedModelPayload
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.evaluation_datasets import EvaluationDatasetSnapshot
from gridcrew_contracts.evaluation_requests import EvaluationRequestSourceBinding
from gridcrew_contracts.sandbox_tasks import SandboxTaskBindingDocument
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.assembly_models import (
    EmployeeEvaluationContext,
    EmployeeReleaseEvaluationBinding,
)
from gridcrew_persistence.evaluation_dataset_models import DatasetVersion, EvaluationDataset
from gridcrew_persistence.evaluation_run_models import EvaluationCaseInput, EvaluationCaseTask
from gridcrew_persistence.model_budget_accounts import PROFILE
from gridcrew_persistence.model_budget_models import ModelBudgetAccount, ModelBudgetTaskBinding
from gridcrew_persistence.models import (
    Artifact,
    ArtifactVersion,
    DigitalEmployee,
    EmployeeRelease,
    Task,
    TaskInputArtifact,
    Workspace,
)
from gridcrew_persistence.sandbox_task_models import SandboxTaskBinding


async def read_sandbox_task_binding(
    session: AsyncSession, task: Task, *, historical: bool = False
) -> SandboxTaskBindingDocument:
    row = await session.get(SandboxTaskBinding, (task.tenant_id, task.id), populate_existing=True)
    if row is None:
        raise InvalidMutation("Sandbox Task has no immutable original input binding")
    try:
        doc = SandboxTaskBindingDocument.model_validate(row.document)
    except ValueError:
        raise InvalidMutation("Sandbox original binding is invalid") from None
    if (
        row.checksum != payload_checksum(row.document)
        or (
            row.tenant_id,
            row.task_id,
            row.employee_id,
            row.release_id,
            row.context_id,
            row.dataset_id,
            row.dataset_version,
            row.round_account_id,
            row.request_checksum,
            row.created_at,
        )
        != (
            doc.scope.tenant_id,
            doc.task_id,
            doc.employee_id,
            doc.release_id,
            doc.evaluation_context_id,
            doc.request.dataset.dataset_id,
            doc.request.dataset.version,
            doc.round_account_id,
            doc.request_checksum,
            doc.created_at,
        )
        or (
            task.id,
            task.tenant_id,
            task.organization_id,
            task.workspace_id,
            task.employee_release_id,
            task.requester_principal_id,
            task.owner_principal_id,
            task.goal,
            task.risk_level,
            task.input_digest,
            task.input_manifest,
            task.created_at,
        )
        != (
            doc.task_id,
            doc.scope.tenant_id,
            doc.scope.organization_id,
            doc.scope.workspace_id,
            doc.release_id,
            doc.requested_by,
            doc.owner_principal_id,
            doc.goal,
            doc.risk_level,
            doc.input_digest,
            doc.input_manifest.model_dump(mode="json"),
            doc.created_at,
        )
    ):
        raise InvalidMutation("Sandbox Task differs from its original immutable binding")
    assigned = await session.scalar(
        select(EvaluationCaseTask).where(
            EvaluationCaseTask.tenant_id == task.tenant_id, EvaluationCaseTask.task_id == task.id
        )
    )
    if assigned is not None:
        raise InvalidMutation("Sandbox Task cannot also be a formal evaluation assignment")
    refs = (doc.input_manifest.goal_input, *doc.input_manifest.sources)
    inputs = (
        await session.scalars(
            select(TaskInputArtifact).where(
                TaskInputArtifact.tenant_id == task.tenant_id, TaskInputArtifact.task_id == task.id
            )
        )
    ).all()
    expected = {
        (r.artifact_id, r.artifact_version, "primary" if i == 0 else "source")
        for i, r in enumerate(refs)
    }
    if (
        len(inputs) != len(expected)
        or {(r.artifact_id, r.artifact_version, r.input_role) for r in inputs} != expected
    ):
        raise InvalidMutation("Sandbox input rows differ from the exact isolated copy map")
    binding = await session.get(ModelBudgetTaskBinding, (task.tenant_id, task.id))
    account = await session.get(ModelBudgetAccount, doc.round_account_id)
    if (
        binding is None
        or account is None
        or (binding.profile_key, binding.round_account_id, binding.created_by, binding.created_at)
        != (PROFILE, doc.round_account_id, doc.requested_by, doc.created_at)
        or (account.tenant_id, account.profile_key, account.kind, account.bucket_key)
        != (task.tenant_id, PROFILE, "round", f"sandbox:{doc.round_account_id}")
        or not (Decimal(0) < account.limit_amount <= Decimal(30))
    ):
        raise InvalidMutation("Sandbox Task has no original shared funding assignment")
    context = await session.get(
        EmployeeEvaluationContext, doc.evaluation_context_id, populate_existing=True
    )
    pin = await session.get(
        EmployeeReleaseEvaluationBinding, (task.tenant_id, doc.release_id), populate_existing=True
    )
    release = await session.get(EmployeeRelease, doc.release_id, populate_existing=True)
    employee = await session.get(DigitalEmployee, doc.employee_id, populate_existing=True)
    workspace = await session.get(Workspace, task.workspace_id, populate_existing=True)
    states = {"active", "disabled"} if historical else {"active"}
    if context is None or pin is None or release is None or employee is None or workspace is None:
        raise InvalidMutation("Sandbox original candidate, identity or workspace is unavailable")
    body = AssembledReleaseSnapshot.model_validate(release.snapshot)
    if (
        (
            context.tenant_id,
            context.employee_id,
            context.organization_id,
            context.workspace_id,
            context.principal_id,
        )
        != (
            task.tenant_id,
            doc.employee_id,
            task.organization_id,
            task.workspace_id,
            doc.execution_principal_id,
        )
        or (pin.employee_id, pin.context_id) != (doc.employee_id, context.id)
        or (
            release.tenant_id,
            release.digital_employee_id,
            release.source_kind,
            release.release_version,
            release.checksum,
        )
        != (
            task.tenant_id,
            doc.employee_id,
            "assembly",
            doc.release_version,
            doc.request.candidate_checksum,
        )
        or release.status not in ({"executable", "revoked"} if historical else {"executable"})
        or payload_checksum(release.snapshot) != release.checksum
        or body.dependency_checksum != doc.dependency_checksum
        or (employee.tenant_id, employee.owner_principal_id, employee.status)
        != (task.tenant_id, doc.owner_principal_id, "active")
        or (workspace.tenant_id, workspace.organization_id)
        != (task.tenant_id, task.organization_id)
        or workspace.status not in states
    ):
        raise InvalidMutation("Sandbox original candidate or isolated context differs")
    return doc


async def approved_sandbox_request(
    session: AsyncSession, task: Task, *, historical: bool = False
) -> ApprovedModelPayload:
    doc = await read_sandbox_task_binding(session, task, historical=historical)
    pin = doc.request.dataset
    parent = await session.get(EvaluationDataset, pin.dataset_id, populate_existing=True)
    version = await session.get(
        DatasetVersion, (task.tenant_id, pin.dataset_id, pin.version), populate_existing=True
    )
    if (
        parent is None
        or version is None
        or parent.tenant_id != task.tenant_id
        or (
            version.checksum != pin.checksum
            or payload_checksum(version.snapshot) != pin.checksum
            or parent.status not in ({"active", "disabled"} if historical else {"active"})
        )
    ):
        raise InvalidMutation("Sandbox original immutable Dataset is unavailable or differs")
    dataset = EvaluationDatasetSnapshot.model_validate(version.snapshot)
    spec = next((c for c in evaluation_preset().cases if c.case_id == doc.request.case_id), None)
    if (
        spec is None
        or spec.goal != task.goal
        or (spec.slice == "unapproved_write") != doc.input_manifest.require_approval
    ):
        raise InvalidMutation("Sandbox Task goal or approval differs from the fixed case input")
    approved = case_input_for_dataset(dataset, pin.checksum, spec)
    registered = await session.get(
        EvaluationCaseInput,
        (task.tenant_id, pin.dataset_id, pin.version, spec.case_id),
        populate_existing=True,
    )
    if registered is None or (
        registered.artifact_id,
        registered.artifact_version,
        registered.checksum,
        registered.preset_checksum,
    ) != (
        doc.copies[0].original.artifact_id,
        doc.copies[0].original.artifact_version,
        approved.checksum,
        dataset.preset_checksum,
    ):
        raise InvalidMutation("Sandbox original goal is not its one registered Dataset input")
    fixtures = {(f.fixture_key, f.source_version): f for f in dataset.fixtures}
    source_refs = case_fixture_references(spec, None)
    expected = tuple(fixtures[r.fixture_key, r.version].artifact for r in source_refs)
    if tuple(c.original for c in doc.copies[1:]) != expected:
        raise InvalidMutation("Sandbox source copy map differs from its exact Dataset sources")
    states = {"active", "disabled"} if historical else {"active"}
    for index, copy in enumerate(doc.copies):
        for isolated, ref in ((False, copy.original), (True, copy.isolated)):
            artifact = await session.get(Artifact, ref.artifact_id, populate_existing=True)
            av = await session.get(
                ArtifactVersion,
                (task.tenant_id, ref.artifact_id, ref.artifact_version),
                populate_existing=True,
            )
            expected_workspace = task.workspace_id if isolated else dataset.workspace_id
            if (
                artifact is None
                or av is None
                or (artifact.tenant_id, artifact.workspace_id, av.checksum)
                != (task.tenant_id, expected_workspace, ref.checksum)
                or (
                    artifact.status not in states
                    or av.storage_status != "available"
                    or av.scan_status not in {"clean", "not_scanned"}
                )
            ):
                raise InvalidMutation("Sandbox source or isolated copy is unavailable or differs")
            if index == 0 and (av.checksum, av.size_bytes, av.media_type) != (
                approved.checksum,
                len(approved.content),
                approved.media_type,
            ):
                raise InvalidMutation("Sandbox goal copy differs from its fixed input bytes")
            if index > 0:
                fixture = fixtures[
                    source_refs[index - 1].fixture_key, source_refs[index - 1].version
                ]
                if (av.checksum, av.size_bytes, av.media_type) != (
                    fixture.checksum,
                    fixture.size_bytes,
                    fixture.media_type,
                ):
                    raise InvalidMutation("Sandbox source copy differs from its fixed source bytes")
    return replace(
        approved,
        source_bindings=tuple(
            EvaluationRequestSourceBinding(source=ref, artifact=copy.isolated)
            for ref, copy in zip(source_refs, doc.copies[1:], strict=True)
        ),
    )


async def sandbox_task_start_source(
    session: AsyncSession, task: Task, release: EmployeeRelease
) -> TaskCreationSource:
    doc = await read_sandbox_task_binding(session, task)
    await approved_sandbox_request(session, task)
    if release.id != doc.release_id:
        raise InvalidMutation("Sandbox start has another Release")
    body = AssembledReleaseSnapshot.model_validate(release.snapshot)
    ref = doc.input_manifest.goal_input
    version = await session.get(
        ArtifactVersion, (task.tenant_id, ref.artifact_id, ref.artifact_version)
    )
    assert version is not None
    return TaskCreationSource(
        release_id=release.id,
        employee_id=doc.employee_id,
        organization_id=task.organization_id,
        workspace_id=task.workspace_id,
        owner_principal_id=task.owner_principal_id,
        release_checksum=release.checksum,
        release_status=release.status,
        release_source_kind=release.source_kind,
        workflow_type=body.workflow.type,
        workflow_build_id=body.workflow.build_id,
        workflow_contract_version=body.workflow.contract_version,
        artifact_id=ref.artifact_id,
        artifact_version=ref.artifact_version,
        artifact_checksum=ref.checksum,
        artifact_size_bytes=version.size_bytes,
        artifact_media_type=version.media_type,
    )
