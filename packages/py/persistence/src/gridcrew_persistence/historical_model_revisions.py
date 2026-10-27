"""Read only the accepted prefix used by an original send, without impersonating its actors."""

from dataclasses import dataclass, field
from datetime import datetime
from uuid import NAMESPACE_URL, uuid5

from gridcrew_application import (
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    InvalidMutation,
    ResourceAttributes,
    ResourceScope,
)
from gridcrew_application.model_call_identity import model_request_hash
from gridcrew_application.policy import Action
from gridcrew_application.task_input_revisions import (
    TaskModelInputRevision,
    TaskModelInputRevisions,
    parse_agent_input_revision,
    task_agent_revision_digest,
)
from gridcrew_application.task_input_values import _reference_key
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources, NativeResumeFact
from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.task_agent_handoff_values import TaskAgentHandoffInputSchema
from gridcrew_contracts.task_agent_input_values import TaskAgentInputValues
from gridcrew_contracts.task_agent_inputs import TaskAgentInputManifest
from gridcrew_contracts.task_agent_review_values import (
    TaskAgentReviewInputSchema,
    TaskAgentReviewInputValues,
)
from gridcrew_contracts.task_commands import InputRevisionOutcome
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.evaluation_model_sources import _value
from gridcrew_persistence.models import (
    CommandReceipt,
    InputRequest,
    InputRevision,
    InputRevisionArtifact,
    Task,
    TaskCommand,
)
from gridcrew_persistence.selected_permissions import require_current_actions
from gridcrew_persistence.task_agent_handoffs import read_handoff_resolution
from gridcrew_persistence.task_agent_review_facts import read_review_document
from gridcrew_persistence.task_agent_review_sources import read_review_command


@dataclass(frozen=True, slots=True)
class HistoricalRevisionFacts:
    revisions: TaskModelInputRevisions | None = field(repr=False)
    checksum: str


def _collect_references(value: object, found: set[PayloadReference]) -> None:
    if isinstance(value, dict):
        if set(value) == {"artifact_id", "artifact_version", "checksum"}:
            found.add(PayloadReference.model_validate(value))
        else:
            for item in value.values():
                _collect_references(item, found)
    elif isinstance(value, list):
        for item in value:
            _collect_references(item, found)


class HistoricalModelRevisions:
    def __init__(self, authorization: AuthorizationService) -> None:
        self._authorization = authorization

    async def _permit(
        self,
        subject: AuthorizationSubject,
        task: Task,
        approval: TaskAgentReviewInputSchema | None = None,
    ) -> None:
        await require_current_actions(
            self._authorization,
            subject,
            (
                (
                    AuthorizationRequest(
                        Action.APPROVAL_READ.value
                        if approval is not None
                        else Action.TASK_READ.value,
                        "approval" if approval is not None else "task",
                        approval.origin.approval_id if approval is not None else task.id,
                        ResourceScope(task.tenant_id, task.organization_id, task.workspace_id),
                    ),
                    ResourceAttributes(task.owner_principal_id, "active"),
                ),
            ),
        )

    async def read(
        self,
        session: AsyncSession,
        subject: AuthorizationSubject,
        request: ModelCallRequest,
        native: EvaluationCaseNativeSources,
        sent_at: datetime,
    ) -> HistoricalRevisionFacts:
        try:
            first = await self._read(session, subject, request, native, sent_at)
            current = await self._read(session, subject, request, native, sent_at)
            if first != current:
                raise InvalidMutation("Historical accepted input prefix changed during reads")
            return first
        except (ValueError, TypeError):
            raise InvalidMutation("Historical accepted input prefix is invalid") from None

    async def _read(
        self,
        session: AsyncSession,
        subject: AuthorizationSubject,
        request: ModelCallRequest,
        native: EvaluationCaseNativeSources,
        sent_at: datetime,
    ) -> HistoricalRevisionFacts:
        c = request.context
        task = await session.scalar(
            select(Task)
            .where(
                Task.tenant_id == subject.tenant_id,
                Task.id == c.owner_id,
            )
            .execution_options(populate_existing=True)
        )
        if task is None or (
            c.owner_type,
            c.scope.tenant_id,
            c.scope.organization_id,
            c.scope.workspace_id,
            c.release.object_id,
            native.task_id,
        ) != (
            "task",
            task.tenant_id,
            task.organization_id,
            task.workspace_id,
            task.employee_release_id,
            task.id,
        ):
            raise InvalidMutation("Historical input prefix belongs to another Task scope")
        await self._permit(subject, task)
        manifest = TaskAgentInputManifest.model_validate(task.input_manifest)
        if (
            payload_checksum(manifest.model_dump(mode="json")) != task.input_digest
            or task.input_digest != native.runs[0].target.input_digest
            or native.runs[0].target.input_revision != 1
            or (manifest.execution_principal_id, manifest.purpose)
            != (c.actor_principal_id, c.purpose)
        ):
            raise InvalidMutation("Historical input prefix differs from the original Task manifest")
        openings = tuple(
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
        )
        revisions = tuple(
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
        )
        if len(openings) != c.input_revision - 1 or len(revisions) != len(openings):
            raise InvalidMutation("Historical input prefix is incomplete or oversized")
        links = (
            tuple(
                await session.scalars(
                    select(InputRevisionArtifact)
                    .where(
                        InputRevisionArtifact.tenant_id == task.tenant_id,
                        InputRevisionArtifact.input_revision_id.in_([r.id for r in revisions]),
                    )
                    .limit(193)
                    .execution_options(populate_existing=True)
                )
            )
            if revisions
            else ()
        )
        if len(links) > 192 or any(
            row.tenant_id != task.tenant_id
            or row.input_revision_id not in {r.id for r in revisions}
            for row in links
        ):
            raise InvalidMutation("Historical input Artifact prefix exceeds its bound")
        facts = []
        extra: set[PayloadReference] = set()
        original_refs = (manifest.goal_input, *manifest.sources)
        baseline = task.input_digest
        human_sources: list[object] = []
        for number, (opening, revision) in enumerate(zip(openings, revisions, strict=True), 1):
            schema, values = parse_agent_input_revision(opening.schema, revision.values)
            if (
                (opening.tenant_id, opening.task_id, revision.tenant_id, revision.task_id)
                != (task.tenant_id, task.id, task.tenant_id, task.id)
                or (opening.round, revision.round, revision.revision, revision.request_id)
                != (number, number, 1, opening.id)
                or revision.submitted_by != opening.assignee_principal_id
                or opening.close_reason != "provided"
                or opening.closed_at is None
                or opening.closed_at > opening.deadline_at
                or max(opening.closed_at, revision.created_at) > sent_at
                or opening.baseline_input_digest != baseline
                or schema.baseline_input_digest != baseline
                or schema.input_revision != number
                or (schema.scope, schema.task_id, schema.release) != (c.scope, task.id, c.release)
                or revision.input_digest
                != task_agent_revision_digest(task.id, number, schema, values)
                or revision.values != values.model_dump(mode="json")
            ):
                raise InvalidMutation(
                    "Historical accepted input rows differ from the original send"
                )
            outcome = InputRevisionOutcome(
                request_id=opening.id,
                revision_id=revision.id,
                round=number,
                revision=1,
                input_digest=revision.input_digest,
                submitted_by=revision.submitted_by,
            )
            resumes = [
                a.fact
                for run in native.runs
                for a in run.activities
                if a.state == "completed"
                and isinstance(a.fact, NativeResumeFact)
                and a.fact.result is not None
                and a.fact.request.revision.round == number
            ]
            if len(resumes) != 1 or (
                resumes[0].request.revision != outcome
                or resumes[0].request.resumed_at > sent_at
                or resumes[0].request.previous.inputs.context.input_digest != baseline
                or resumes[0].request.request.task_id != task.id
                or resumes[0].request.previous.inputs.context.scope != c.scope
                or resumes[0].request.previous.inputs.context.release != c.release
                or resumes[0].request.previous.inputs.context.actor_principal_id
                != c.actor_principal_id
            ):
                raise InvalidMutation("Historical accepted input has no unique native resume")
            resume = resumes[0]
            assert resume.result is not None
            resume.request.validate_bootstrap(resume.result)
            parent = next(
                run.target
                for run in native.runs
                for activity in run.activities
                if activity.fact is resume
            )
            review_text = None
            artifacts: set[PayloadReference] = set()
            if isinstance(schema, TaskAgentReviewInputSchema):
                if not isinstance(values, TaskAgentReviewInputValues):
                    raise InvalidMutation("Historical review values differ")
                await self._permit(subject, task, schema)
                document = await read_review_document(session, task, schema, values)
                review_text, approval = await read_review_command(session, task, schema)
                if document.revision != outcome or approval.decided_by != revision.submitted_by:
                    raise InvalidMutation("Historical review does not match its original human")
                human_sources.append(document.model_dump(mode="json"))
                human_sources.append(approval.model_dump(mode="json"))
                human_sources.append(payload_checksum({"review_text": review_text}))
                await self._permit(subject, task, schema)
            elif isinstance(schema, TaskAgentHandoffInputSchema):
                handoff = await read_handoff_resolution(session, task, opening, revision)
                if handoff.revision != outcome:
                    raise InvalidMutation("Historical handoff differs from its original human")
                human_sources.append(handoff.model_dump(mode="json"))
            else:
                if not isinstance(values, TaskAgentInputValues):
                    raise InvalidMutation("Historical parameter values differ")

                for v in values.fields:
                    _collect_references(decode_json(v.value_json, max_bytes=4096), artifacts)
                commands = tuple(
                    await session.scalars(
                        select(TaskCommand)
                        .where(
                            TaskCommand.tenant_id == task.tenant_id,
                            TaskCommand.task_id == task.id,
                            TaskCommand.command_type == "provide_input",
                            TaskCommand.target_input_round == number,
                            TaskCommand.actor_id == revision.submitted_by,
                        )
                        .limit(65)
                        .execution_options(populate_existing=True)
                    )
                )
                namespace = uuid5(NAMESPACE_URL, "gridcrew/m2/input-revision/v1")
                matching = [
                    v
                    for v in commands
                    if uuid5(namespace, f"{task.tenant_id}:{opening.id}:{v.command_id}")
                    == revision.id
                ]
                if len(commands) > 64 or len(matching) != 1:
                    raise InvalidMutation(
                        "Historical parameter input has no unique original command"
                    )
                command = matching[0]
                receipt = await session.scalar(
                    select(CommandReceipt)
                    .where(
                        CommandReceipt.tenant_id == task.tenant_id,
                        CommandReceipt.command_id == command.command_id,
                        CommandReceipt.phase == "completed",
                    )
                    .order_by(CommandReceipt.receipt_sequence.desc())
                    .limit(1)
                    .execution_options(populate_existing=True)
                )
                if (
                    (
                        command.tenant_id,
                        command.task_id,
                        command.command_type,
                        command.target_input_round,
                        command.actor_id,
                    )
                    != (task.tenant_id, task.id, "provide_input", number, revision.submitted_by)
                    or (command.organization_id, command.workspace_id)
                    != (task.organization_id, task.workspace_id)
                    or command.payload.get("input_request_checksum")
                    != payload_checksum(opening.schema)
                    or TaskAgentInputValues.model_validate(command.payload.get("values")) != values
                    or command.expires_at <= opening.closed_at
                    or receipt is None
                    or receipt.result_code != "input_revision_added"
                    or receipt.completed_at is None
                    or receipt.completed_at > sent_at
                    or (
                        receipt.tenant_id,
                        receipt.command_id,
                        receipt.phase,
                        receipt.run_id,
                        receipt.run_generation,
                    )
                    != (
                        task.tenant_id,
                        command.command_id,
                        "completed",
                        parent.run_id,
                        parent.run_generation,
                    )
                    or receipt.result_summary.get("round") != number
                    or receipt.completed_at > resume.request.resumed_at
                ):
                    raise InvalidMutation("Historical parameter input command or receipt differs")
                human_sources.extend(
                    [
                        {k: _value(getattr(row, k)) for k in row.__mapper__.column_attrs.keys()}
                        for row in (command, receipt)
                    ]
                )
            expected_links = {
                (task.tenant_id, revision.id, r.artifact_id, r.artifact_version) for r in artifacts
            }
            actual_links = [
                (r.tenant_id, r.input_revision_id, r.artifact_id, r.artifact_version)
                for r in links
                if r.input_revision_id == revision.id
            ]
            if len(actual_links) != len(expected_links) or set(actual_links) != expected_links:
                raise InvalidMutation("Historical input Artifact links differ from accepted values")
            extra.update(artifacts)
            facts.append(
                TaskModelInputRevision(
                    revision.id,
                    opening.id,
                    number,
                    revision.input_digest,
                    schema,
                    values,
                    review_text,
                    submitted_by=revision.submitted_by,
                )
            )
            baseline = revision.input_digest
        expected_refs = (*original_refs, *sorted(extra - set(original_refs), key=_reference_key))
        if c.input_digest != baseline or request.input_references != expected_refs:
            raise InvalidMutation("Historical input digest or complete Artifact prefix differs")
        result = (
            TaskModelInputRevisions(
                model_request_hash(request),
                payload_checksum(c.model_dump(mode="json")),
                tuple(facts),
                accepted_artifacts=tuple(sorted(extra, key=_reference_key)),
            )
            if facts
            else None
        )
        if result is not None:
            result.payload(request)
        await self._permit(subject, task)
        stamp = {
            "task": [
                str(task.id),
                str(task.tenant_id),
                str(task.organization_id),
                str(task.workspace_id),
                str(task.employee_release_id),
                task.input_digest,
                task.input_manifest,
            ],
            "rows": [
                [
                    {k: _value(getattr(row, k)) for k in row.__mapper__.column_attrs.keys()}
                    for row in group
                ]
                for group in (openings, revisions, links)
            ],
            "human_sources": human_sources,
        }
        return HistoricalRevisionFacts(result, payload_checksum(stamp))
