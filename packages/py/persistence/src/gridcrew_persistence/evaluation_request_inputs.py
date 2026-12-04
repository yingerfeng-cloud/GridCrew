"""Read the exact Task/Run/Dataset binding before accepting a v2 synthetic request."""

from dataclasses import replace
from uuid import UUID, uuid5

from gridcrew_application import InvalidMutation
from gridcrew_application.artifacts import ArtifactDownload
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.evaluation_dataset_inputs import case_input_for_dataset
from gridcrew_application.evaluation_runtime_bindings import resolve_runtime_case_sources
from gridcrew_application.model_call_identity import model_request_hash
from gridcrew_application.model_input_exports import (
    ApprovedModelPayload,
    AuthorizedEvaluationRevisionSources,
    approved_model_payloads,
    classify_model_input,
)
from gridcrew_application.source_observations import (
    empty_source_observations,
    observation_release,
    required_source_observations,
)
from gridcrew_application.task_input_revisions import (
    TaskModelInputRevisions,
    parse_agent_input_revision,
    task_agent_revision_digest,
)
from gridcrew_application.task_input_values import _reference_key
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.evaluation_datasets import EvaluationDatasetSnapshot
from gridcrew_contracts.evaluation_requests import (
    CASE_INPUT_PROFILE_V2,
    EvaluationRequestSourceBinding,
)
from gridcrew_contracts.evaluation_runs import (
    EVALUATION_RUN_NAMESPACE,
    EvaluationRunSnapshot,
    evaluation_case_task_manifest,
)
from gridcrew_contracts.evaluation_suites import EvaluationSuiteSnapshot
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.json_values import JsonShapeError, decode_json
from gridcrew_contracts.source_observations import SourceObservationRequirements
from gridcrew_contracts.task_agent_input_values import TaskAgentInputValues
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
from gridcrew_persistence.evaluation_prior_fault_inputs import bound_prior_fault_metadata
from gridcrew_persistence.evaluation_run_models import (
    EvaluationCaseInput,
    EvaluationCaseTask,
    EvaluationRun,
)
from gridcrew_persistence.evaluation_suite_models import EvaluationSuite, SuiteVersion
from gridcrew_persistence.models import (
    Artifact,
    ArtifactVersion,
    DigitalEmployee,
    EmployeeRelease,
    InputRequest,
    InputRevision,
    InputRevisionArtifact,
    Position,
    Task,
    TaskInputArtifact,
    Workspace,
)
from gridcrew_persistence.source_read_models import ConnectorSourceRead, ConnectorSourceRegistration
from gridcrew_persistence.source_reads import _view as source_read_view
from gridcrew_persistence.source_registrations import _view as source_registration_view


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
        if not isinstance(value, dict) or value.get("profile") not in {
            CASE_INPUT_PROFILE_V2,
            "gridcrew.m3.synthetic.case-input.v3",
        }:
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


async def required_evaluation_observations(
    session: AsyncSession,
    request: ModelCallRequest,
    release: AssembledReleaseSnapshot,
    *,
    historical: bool = False,
) -> SourceObservationRequirements | None:
    """Only a new pinned request profile adds an independently verified SQL binding read."""
    if not observation_release(release):
        return None
    if not request.input_references:
        raise InvalidMutation("Observation request has no original primary Artifact")
    approved = await approved_evaluation_request(
        session,
        request.context.scope.tenant_id,
        request.context.owner_id,
        request.input_references[0],
        historical=historical,
    )
    if approved is None:
        if request.context.purpose == "evaluation":
            raise InvalidMutation("Evaluation observations require their actual Dataset request")
        return await _ordinary_observations(session, request, release, historical=historical)
    if request.context.purpose not in {"evaluation", "sandbox"}:
        raise InvalidMutation("Evaluation observations require the actual evaluation purpose")
    if request.context.purpose == "sandbox":
        actual_task = await session.get(Task, request.context.owner_id, populate_existing=True)
        if (
            actual_task is None
            or TaskAgentInputManifest.model_validate(actual_task.input_manifest).purpose
            != request.context.purpose
        ):
            raise InvalidMutation("Source observations differ from the actual bound Task purpose")
    return required_source_observations(approved, request)


async def _ordinary_observations(
    session: AsyncSession,
    request: ModelCallRequest,
    release: AssembledReleaseSnapshot,
    *,
    historical: bool,
) -> SourceObservationRequirements:
    """Ordinary authorized legacy input has no inferred requirements.

    The caller has already verified the original input/IAM and accepted revision prefix.
    These extra reads independently bind the absence of a Dataset request to real Task
    facts; a caller's descriptive purpose never selects a weaker evaluation path.
    """
    c = request.context
    task = await session.get(Task, c.owner_id, populate_existing=True)
    if task is None:
        raise InvalidMutation("Ordinary observations have no actual scoped Task")
    manifest = TaskAgentInputManifest.model_validate(task.input_manifest)
    originals = (manifest.goal_input, *manifest.sources)
    if (
        manifest.purpose not in {"formal", "sandbox"}
        or manifest.purpose != c.purpose
        or c.owner_type != "task"
        or (task.id, task.tenant_id, task.organization_id, task.workspace_id)
        != (c.owner_id, c.scope.tenant_id, c.scope.organization_id, c.scope.workspace_id)
        or (task.employee_release_id, manifest.employee_id, manifest.execution_principal_id)
        != (c.release.object_id, release.employee_id, c.actor_principal_id)
        or payload_checksum(release.model_dump(mode="json")) != c.release.checksum
        or (release.scope, release.release_version) != (c.release.scope, c.release.version)
        or release.scope.tenant_id != task.tenant_id
        or release.scope.organization_id not in {None, task.organization_id}
        or release.scope.workspace_id not in {None, task.workspace_id}
        or task.input_digest != payload_checksum(task.input_manifest)
        or request.input_references[: len(originals)] != originals
        or (
            c.input_revision == 1
            and (request.input_references != originals or c.input_digest != task.input_digest)
        )
    ):
        raise InvalidMutation("Ordinary request differs from the actual Task purpose/scope/input")
    primary = await session.scalar(
        select(TaskInputArtifact)
        .where(
            TaskInputArtifact.tenant_id == task.tenant_id,
            TaskInputArtifact.task_id == task.id,
            TaskInputArtifact.input_role == "primary",
        )
        .execution_options(populate_existing=True)
    )
    goal = await session.get(Artifact, manifest.goal_input.artifact_id, populate_existing=True)
    workspace = await session.get(Workspace, task.workspace_id, populate_existing=True)
    version = await session.get(
        ArtifactVersion,
        (
            task.tenant_id,
            manifest.goal_input.artifact_id,
            manifest.goal_input.artifact_version,
        ),
        populate_existing=True,
    )
    allowed_states = {"active", "disabled"} if historical else {"active"}
    employee = await session.get(DigitalEmployee, manifest.employee_id, populate_existing=True)
    position = (
        await session.get(Position, employee.position_id, populate_existing=True)
        if employee is not None
        else None
    )
    known = [
        p
        for p in approved_model_payloads()
        if p.kind == "case_input" and p.checksum == manifest.goal_input.checksum
    ]
    if (
        primary is None
        or goal is None
        or version is None
        or workspace is None
        or employee is None
        or position is None
        or (employee.tenant_id, employee.id, employee.owner_principal_id)
        != (task.tenant_id, manifest.employee_id, task.owner_principal_id)
        or (position.tenant_id, position.id, position.organization_id)
        != (task.tenant_id, employee.position_id, task.organization_id)
        or employee.status not in allowed_states
        or (
            manifest.purpose == "formal"
            and employee.principal_id != manifest.execution_principal_id
        )
        or (workspace.tenant_id, workspace.id, workspace.organization_id)
        != (task.tenant_id, task.workspace_id, task.organization_id)
        or workspace.status not in allowed_states
        or (primary.tenant_id, primary.task_id) != (task.tenant_id, task.id)
        or (primary.artifact_id, primary.artifact_version)
        != (manifest.goal_input.artifact_id, manifest.goal_input.artifact_version)
        or (goal.tenant_id, goal.workspace_id) != (task.tenant_id, task.workspace_id)
        or goal.id != manifest.goal_input.artifact_id
        or goal.status not in allowed_states
        or (version.tenant_id, version.artifact_id, version.version, version.checksum)
        != (
            task.tenant_id,
            manifest.goal_input.artifact_id,
            manifest.goal_input.artifact_version,
            manifest.goal_input.checksum,
        )
        or version.storage_status != "available"
        or version.scan_status not in {"not_scanned", "clean"}
        or not any(
            (p.media_type, len(p.content)) == (version.media_type, version.size_bytes)
            for p in known
        )
    ):
        raise InvalidMutation("Ordinary goal is not its actual authorized legacy Artifact version")
    if manifest.purpose == "sandbox":
        isolated = await session.get(
            EmployeeEvaluationContext, manifest.evaluation_context_id, populate_existing=True
        )
        binding = await session.get(
            EmployeeReleaseEvaluationBinding,
            (task.tenant_id, task.employee_release_id),
            populate_existing=True,
        )
        if (
            isolated is None
            or binding is None
            or (
                isolated.tenant_id,
                isolated.employee_id,
                isolated.organization_id,
                isolated.workspace_id,
                isolated.principal_id,
            )
            != (
                task.tenant_id,
                manifest.employee_id,
                task.organization_id,
                task.workspace_id,
                manifest.execution_principal_id,
            )
            or (binding.tenant_id, binding.release_id, binding.employee_id, binding.context_id)
            != (task.tenant_id, task.employee_release_id, manifest.employee_id, isolated.id)
        ):
            raise InvalidMutation("Sandbox observations differ from the actual isolated context")
    return empty_source_observations(request)


def _additional_references(
    request: ModelCallInputs | ModelCallRequest, approved: ApprovedModelPayload
) -> tuple[PayloadReference, ...]:
    original = {binding.artifact for binding in approved.source_bindings}
    # The goal is independently anchored by approved_evaluation_request below.
    if not request.input_references:
        raise InvalidMutation("Revised evaluation input has no original goal")
    return tuple(ref for ref in request.input_references[1:] if ref not in original)


def _value_references(value: object) -> set[PayloadReference]:
    """Read actual accepted JSON; no new Artifact identity is inferred from its checksum."""
    if isinstance(value, dict):
        if set(value) == {"artifact_id", "artifact_version", "checksum"}:
            return {PayloadReference.model_validate(value)}
        return set().union(*(_value_references(item) for item in value.values()))
    if isinstance(value, list):
        return set().union(*(_value_references(item) for item in value))
    return set()


async def evaluation_revision_source_bindings(
    session: AsyncSession,
    request: ModelCallInputs | ModelCallRequest,
    approved: ApprovedModelPayload,
    *,
    historical: bool = False,
    verified_revisions: TaskModelInputRevisions | None = None,
) -> tuple[EvaluationRequestSourceBinding, ...]:
    """Resolve stored accepted additions, without granting revision/export/send permission.

    The caller still needs the live or historical revision reader. In particular this
    lookup may run before Artifact exports, while revision-export capture stays after
    them. It never calls that reader or recursively invokes the exporter.
    """
    additions = _additional_references(request, approved)
    if not additions:
        return ()
    c = request.context
    if approved.request_binding is None or c.owner_type != "task" or not 2 <= c.input_revision <= 7:
        raise InvalidMutation("Additional evaluation sources need an accepted revision prefix")
    task = await session.get(Task, c.owner_id, populate_existing=True)
    if task is None or (task.tenant_id, task.organization_id, task.workspace_id) != (
        c.scope.tenant_id,
        c.scope.organization_id,
        c.scope.workspace_id,
    ):
        raise InvalidMutation("Revised evaluation sources differ from the actual Task scope")
    manifest = TaskAgentInputManifest.model_validate(task.input_manifest)
    release = await session.get(EmployeeRelease, task.employee_release_id, populate_existing=True)
    bound = await approved_evaluation_request(
        session, task.tenant_id, task.id, manifest.goal_input, historical=historical
    )
    if (
        bound is None
        or release is None
        or (release.tenant_id, release.id, release.release_version, release.checksum)
        != (task.tenant_id, c.release.object_id, c.release.version, c.release.checksum)
        or replace(approved, revision_sources=None) != bound
        or (manifest.execution_principal_id, manifest.purpose) != (c.actor_principal_id, c.purpose)
        or manifest.sources != tuple(binding.artifact for binding in bound.source_bindings)
        or task.employee_release_id != c.release.object_id
        or payload_checksum(manifest.model_dump(mode="json")) != task.input_digest
        or request.input_references[: 1 + len(manifest.sources)]
        != (manifest.goal_input, *manifest.sources)
    ):
        raise InvalidMutation("Revised evaluation sources changed the immutable initial inputs")
    openings = list(
        (
            await session.scalars(
                select(InputRequest)
                .where(
                    InputRequest.tenant_id == task.tenant_id,
                    InputRequest.task_id == task.id,
                    InputRequest.round < c.input_revision,
                )
                .order_by(InputRequest.round)
                .limit(7)
                .execution_options(populate_existing=True)
            )
        ).all()
    )
    revisions = list(
        (
            await session.scalars(
                select(InputRevision)
                .where(
                    InputRevision.tenant_id == task.tenant_id,
                    InputRevision.task_id == task.id,
                    InputRevision.round < c.input_revision,
                )
                .order_by(InputRevision.round)
                .limit(7)
                .execution_options(populate_existing=True)
            )
        ).all()
    )
    if len(openings) != c.input_revision - 1 or len(revisions) != len(openings):
        raise InvalidMutation("Additional sources have no complete accepted revision prefix")
    added: set[PayloadReference] = set()
    baseline = task.input_digest
    for number, (opening, revision) in enumerate(zip(openings, revisions, strict=True), 1):
        schema, values = parse_agent_input_revision(opening.schema, revision.values)
        if (
            (opening.tenant_id, opening.task_id, revision.tenant_id, revision.task_id)
            != (task.tenant_id, task.id, task.tenant_id, task.id)
            or (opening.round, revision.round, revision.revision) != (number, number, 1)
            or revision.request_id != opening.id
            or revision.submitted_by != opening.assignee_principal_id
            or opening.close_reason != "provided"
            or opening.closed_at is None
            or opening.closed_at > opening.deadline_at
            or opening.baseline_input_digest != baseline
            or schema.baseline_input_digest != baseline
            or schema.scope != c.scope
            or schema.task_id != task.id
            or schema.release != c.release
            or schema.input_revision != number
            or revision.input_digest != task_agent_revision_digest(task.id, number, schema, values)
            or revision.values != values.model_dump(mode="json")
        ):
            raise InvalidMutation("Additional sources differ from their stored accepted revision")
        if verified_revisions is not None:
            if len(verified_revisions.revisions) != len(revisions):
                raise InvalidMutation("Verified revision prefix differs from stored accepted facts")
            fact = verified_revisions.revisions[number - 1]
            if (
                fact.revision_id,
                fact.request_id,
                fact.input_round,
                fact.input_digest,
                fact.schema,
                fact.values,
                fact.submitted_by,
            ) != (
                revision.id,
                opening.id,
                number,
                revision.input_digest,
                schema,
                values,
                revision.submitted_by,
            ):
                raise InvalidMutation("Verified revision prefix differs from stored accepted facts")
        refs: set[PayloadReference] = set()
        if isinstance(values, TaskAgentInputValues):
            for field in values.fields:
                refs.update(
                    _value_references(
                        decode_json(field.value_json, max_bytes=4096, max_depth=8, max_nodes=256)
                    )
                )
        links = list(
            (
                await session.scalars(
                    select(InputRevisionArtifact)
                    .where(
                        InputRevisionArtifact.tenant_id == task.tenant_id,
                        InputRevisionArtifact.input_revision_id == revision.id,
                    )
                    .limit(33)
                    .execution_options(populate_existing=True)
                )
            ).all()
        )
        if len(links) != len(refs) or {
            (row.tenant_id, row.input_revision_id, row.artifact_id, row.artifact_version)
            for row in links
        } != {(task.tenant_id, revision.id, ref.artifact_id, ref.artifact_version) for ref in refs}:
            raise InvalidMutation("Additional source links differ from accepted Artifact values")
        added.update(refs)
        baseline = revision.input_digest
    original = (manifest.goal_input, *manifest.sources)
    expected = tuple(sorted(added - set(original), key=_reference_key))
    if (
        request.input_references != (*original, *expected)
        or c.input_digest != baseline
        or (
            verified_revisions is not None
            and verified_revisions.accepted_artifacts != tuple(sorted(added, key=_reference_key))
        )
    ):
        raise InvalidMutation("Revised evaluation input is not the exact accepted source union")
    return tuple(
        [
            await _revision_source_binding(session, task, ref, historical=historical)
            for ref in expected
        ]
    )


async def _revision_source_binding(
    session: AsyncSession, task: Task, reference: PayloadReference, *, historical: bool
) -> EvaluationRequestSourceBinding:
    artifact = await session.get(Artifact, reference.artifact_id, populate_existing=True)
    version = await session.get(
        ArtifactVersion,
        (task.tenant_id, reference.artifact_id, reference.artifact_version),
        populate_existing=True,
    )
    workspace = await session.get(Workspace, task.workspace_id, populate_existing=True)
    scope = (task.tenant_id, task.organization_id, task.workspace_id)
    if (
        artifact is None
        or version is None
        or workspace is None
        or (artifact.tenant_id, artifact.workspace_id) != (task.tenant_id, task.workspace_id)
        or (workspace.tenant_id, workspace.organization_id, workspace.id) != scope
        or workspace.status not in ({"active", "disabled"} if historical else {"active"})
        or artifact.status not in ({"active", "disabled"} if historical else {"active"})
        or (version.tenant_id, version.artifact_id, version.version, version.checksum)
        != (task.tenant_id, reference.artifact_id, reference.artifact_version, reference.checksum)
        or version.storage_status != "available"
        or version.scan_status not in {"clean", "not_scanned"}
    ):
        raise InvalidMutation("Accepted additional Artifact version is unavailable or out of scope")
    registrations = list(
        (
            await session.scalars(
                select(ConnectorSourceRegistration)
                .where(
                    ConnectorSourceRegistration.tenant_id == task.tenant_id,
                    ConnectorSourceRegistration.artifact_id == reference.artifact_id,
                    ConnectorSourceRegistration.artifact_version == reference.artifact_version,
                    ConnectorSourceRegistration.checksum == reference.checksum,
                )
                .order_by(ConnectorSourceRegistration.created_at, ConnectorSourceRegistration.id)
                .limit(81)
                .execution_options(populate_existing=True)
            )
        ).all()
    )
    if not registrations or len(registrations) > 80:
        raise InvalidMutation("Accepted additional Artifact has no bounded stored source lineage")
    identities = set()
    for row in registrations:
        registration = await source_registration_view(session, row)
        stored = await session.get(ConnectorSourceRead, row.source_read_id, populate_existing=True)
        if stored is None:
            raise InvalidMutation("Accepted additional source read is missing")
        source = source_read_view(stored)
        fixtures = [
            payload.fixture
            for payload in approved_model_payloads()
            if payload.fixture is not None
            and (
                payload.fixture.fixture_key,
                payload.fixture.version,
                payload.fixture.checksum,
                payload.fixture.byte_length,
                payload.fixture.media_type,
            )
            == (
                source.input.document_key,
                source.input.document_version,
                source.input.expected_checksum,
                source.size_bytes,
                source.media_type,
            )
        ]
        if (
            (registration.tenant_id, registration.organization_id, registration.workspace_id)
            != scope
            or registration.artifact != reference
            or registration.source_read_id != source.id
            or registration.link_status != "active"
            or registration.evidence_verification_status != "verified"
            or source.tenant_id != task.tenant_id
            or len(fixtures) != 1
            or (version.checksum, version.size_bytes, version.media_type)
            != (source.input.expected_checksum, source.size_bytes, source.media_type)
        ):
            raise InvalidMutation(
                "Accepted additional source differs from real fixed-fixture lineage"
            )
        identities.add(fixtures[0].reference())
    if len(identities) != 1:
        raise InvalidMutation("Accepted additional Artifact has ambiguous source identities")
    return EvaluationRequestSourceBinding(source=identities.pop(), artifact=reference)


async def attach_evaluation_revision_sources(
    session: AsyncSession,
    request: ModelCallInputs | ModelCallRequest,
    approved: ApprovedModelPayload,
    revisions: TaskModelInputRevisions | None,
    *,
    historical: bool = False,
) -> ApprovedModelPayload:
    """Attach only after a live/historical reader verified the actual accepted prefix."""
    if not _additional_references(request, approved):
        return approved
    if revisions is None:
        raise InvalidMutation(
            "Additional evaluation sources require independently verified revisions"
        )
    payload = revisions.payload(request)
    bindings = await evaluation_revision_source_bindings(
        session, request, approved, historical=historical, verified_revisions=revisions
    )
    original = {
        request.input_references[0],
        *(binding.artifact for binding in approved.source_bindings),
    }
    if tuple(sorted(set(revisions.accepted_artifacts) - original, key=_reference_key)) != tuple(
        binding.artifact for binding in bindings
    ) or revisions.accepted_artifacts != tuple(
        sorted(set(revisions.accepted_artifacts), key=_reference_key)
    ):
        raise InvalidMutation(
            "Accepted revision source proof differs from actual reader Artifact facts"
        )
    return replace(
        approved,
        revision_sources=AuthorizedEvaluationRevisionSources(
            model_request_hash(request),
            payload_checksum(request.context.model_dump(mode="json")),
            payload_checksum(payload),
            bindings,
        ),
    )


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
    if isinstance(task.input_manifest, dict) and task.input_manifest.get("purpose") == "sandbox":
        from gridcrew_persistence.sandbox_task_sources import approved_sandbox_request

        manifest = TaskAgentInputManifest.model_validate(task.input_manifest)
        if reference != manifest.goal_input:
            return None
        approved = await approved_sandbox_request(session, task, historical=historical)
        # As with an evaluation Dataset v1 below, canonical legacy bytes keep their
        # established classifier/observation path. The sandbox copy graph was still
        # independently verified above; a v2 request can never enter this branch.
        return approved if approved.request_binding is not None else None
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
    parents = (
        await session.execute(
            select(SuiteVersion, EvaluationSuite, EvaluationDataset)
            .join_from(SuiteVersion, EvaluationSuite, EvaluationSuite.id == SuiteVersion.suite_id)
            .join_from(
                SuiteVersion, EvaluationDataset, EvaluationDataset.id == SuiteVersion.dataset_id
            )
            .where(
                SuiteVersion.tenant_id == tenant,
                SuiteVersion.suite_id == run.suite_id,
                SuiteVersion.version == run.suite_version,
                EvaluationSuite.tenant_id == tenant,
                EvaluationDataset.tenant_id == tenant,
                EvaluationDataset.id == dataset.dataset_id,
            )
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if parents is None:
        raise InvalidMutation("Evaluation request has no original scoped Suite/Dataset parents")
    suite, parent, data_parent = parents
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
    approved = case_input_for_dataset(
        data,
        dataset.checksum,
        canonical,
        runtime_bindings=snapshot.runtime_bindings,
        prior_fault_metadata=await bound_prior_fault_metadata(
            session, data, dataset.checksum, canonical.case_id, reference
        ),
    )
    if tuple(binding.artifact for binding in approved.source_bindings) != case.sources:
        raise InvalidMutation("Evaluation request source identities differ from its actual Run")
    await _verify_registered_input(
        session, data, canonical.case_id, reference, approved, historical=historical
    )
    return approved


async def _verify_registered_input(
    session: AsyncSession,
    data: EvaluationDatasetSnapshot,
    case_id: str,
    reference: PayloadReference,
    approved: ApprovedModelPayload,
    *,
    historical: bool,
) -> None:
    registered_input = (
        await session.execute(
            select(EvaluationCaseInput, Artifact, ArtifactVersion)
            .join_from(EvaluationCaseInput, ArtifactVersion)
            .join_from(
                ArtifactVersion,
                Artifact,
                (Artifact.id == ArtifactVersion.artifact_id)
                & (Artifact.tenant_id == ArtifactVersion.tenant_id),
            )
            .where(
                EvaluationCaseInput.tenant_id == data.tenant_id,
                EvaluationCaseInput.dataset_id == data.dataset_id,
                EvaluationCaseInput.dataset_version == data.version,
                EvaluationCaseInput.case_id == case_id,
            )
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if registered_input is None:
        raise InvalidMutation("Evaluation request does not match its registered immutable Artifact")
    registered, artifact, version = registered_input
    if (
        (
            registered.tenant_id,
            registered.dataset_id,
            registered.dataset_version,
            registered.case_id,
        )
        != (data.tenant_id, data.dataset_id, data.version, case_id)
        or registered.preset_checksum != data.preset_checksum
        or (registered.artifact_id, registered.artifact_version, registered.checksum)
        != (reference.artifact_id, reference.artifact_version, reference.checksum)
        or (artifact.tenant_id, artifact.workspace_id, artifact.id)
        != (data.tenant_id, data.workspace_id, reference.artifact_id)
        or artifact.status not in ({"active", "disabled"} if historical else {"active"})
        or (version.tenant_id, version.artifact_id, version.version, version.checksum)
        != (data.tenant_id, reference.artifact_id, reference.artifact_version, reference.checksum)
        or version.storage_status != "available"
        or version.scan_status not in {"clean", "not_scanned"}
        or version.checksum != approved.checksum
        or version.size_bytes != len(approved.content)
        or version.media_type != approved.media_type
    ):
        raise InvalidMutation("Evaluation request does not match its registered immutable Artifact")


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
    execution = (
        await session.execute(
            select(EmployeeRelease, EmployeeEvaluationContext, EmployeeReleaseEvaluationBinding)
            .join_from(EmployeeReleaseEvaluationBinding, EmployeeRelease)
            .join_from(EmployeeReleaseEvaluationBinding, EmployeeEvaluationContext)
            .where(
                EmployeeReleaseEvaluationBinding.tenant_id == tenant,
                EmployeeReleaseEvaluationBinding.release_id == run.release_id,
                EmployeeRelease.id == task.employee_release_id,
                EmployeeEvaluationContext.id == run.evaluation_context_id,
            )
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if execution is None:
        raise InvalidMutation("Evaluation request has no original release/execution binding")
    release, context, binding = execution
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
