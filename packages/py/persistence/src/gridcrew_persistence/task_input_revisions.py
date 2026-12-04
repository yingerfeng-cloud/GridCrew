"""Read accepted input lineage with current human, execution and export permissions."""

import asyncio
from typing import Protocol
from uuid import UUID

from gridcrew_application import (
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    InvalidMutation,
    ResourceAttributes,
    ResourceNotFound,
    ResourceScope,
)
from gridcrew_application.model_call_identity import model_request_hash
from gridcrew_application.model_egress_capture import record_revision_prefix
from gridcrew_application.policy import Action
from gridcrew_application.task_input_revisions import (
    TaskModelInputRevision,
    TaskModelInputRevisions,
    parse_agent_input_revision,
    task_agent_revision_digest,
)
from gridcrew_application.task_input_values import (
    TASK_INPUT_VALIDATION_SECONDS,
    CheckedTaskAgentInputValues,
    TaskInputValidationUnavailable,
    TaskInputValueTarget,
    _reference_key,
)
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.task_agent_handoff_values import (
    TaskAgentHandoffInputSchema,
    TaskAgentHandoffInputValues,
)
from gridcrew_contracts.task_agent_input_values import (
    TaskAgentInputRequestSchema,
    TaskAgentInputValues,
)
from gridcrew_contracts.task_agent_inputs import TaskAgentInputManifest
from gridcrew_contracts.task_agent_review_values import (
    TaskAgentReviewInputSchema,
    TaskAgentReviewInputValues,
)
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.models import (
    InputRequest,
    InputRevision,
    InputRevisionArtifact,
    Principal,
    Task,
)
from gridcrew_persistence.task_agent_handoffs import read_handoff_resolution
from gridcrew_persistence.task_agent_review_facts import read_review_document
from gridcrew_persistence.task_agent_review_sources import read_review_command


class RevisionExportProof(Protocol):
    async def verify_revision_export(
        self,
        session: AsyncSession,
        subject: AuthorizationSubject,
        request: ModelCallInputs | ModelCallRequest,
        revision_id: UUID,
    ) -> None: ...


class ModelInputRevisionReader(Protocol):
    async def read(
        self,
        session: AsyncSession,
        subject: AuthorizationSubject,
        request: ModelCallInputs | ModelCallRequest,
    ) -> TaskModelInputRevisions | None: ...


async def read_input_revisions(
    reader: ModelInputRevisionReader | None,
    session: AsyncSession,
    subject: AuthorizationSubject,
    request: ModelCallInputs | ModelCallRequest,
) -> TaskModelInputRevisions | None:
    if reader is None:
        if request.context.input_revision != 1:
            raise InvalidMutation("Current input revision proof is not configured")
        return None
    return await reader.read(session, subject, request)


class SqlTaskInputRevisionReader:
    def __init__(
        self,
        authorization: AuthorizationService,
        values: CheckedTaskAgentInputValues,
        export: RevisionExportProof | None,
    ) -> None:
        self._authorization, self._values, self._export = authorization, values, export

    async def read(
        self,
        session: AsyncSession,
        subject: AuthorizationSubject,
        request: ModelCallInputs | ModelCallRequest,
    ) -> TaskModelInputRevisions | None:
        try:
            async with asyncio.timeout(TASK_INPUT_VALIDATION_SECONDS):
                return await self._read(session, subject, request)
        except TimeoutError:
            raise TaskInputValidationUnavailable(
                "Current input revision lineage is unavailable"
            ) from None

    async def _read(
        self,
        session: AsyncSession,
        subject: AuthorizationSubject,
        request: ModelCallInputs | ModelCallRequest,
        *,
        egress: bool = True,
    ) -> TaskModelInputRevisions | None:
        c = request.context
        if (
            c.owner_type != "task"
            or not 1 <= c.input_revision <= 7
            or (subject.tenant_id, subject.principal_id)
            != (c.scope.tenant_id, c.actor_principal_id)
            or subject.actor_type not in {ActorType.SERVICE, ActorType.DIGITAL_EMPLOYEE}
        ):
            raise AuthorizationDenied("Input revision reads require the concrete execution actor")
        task, requests, revisions, fingerprint = await self._snapshot(session, request)
        manifest = TaskAgentInputManifest.model_validate(task.input_manifest)
        if (
            payload_checksum(manifest.model_dump(mode="json")) != task.input_digest
            or manifest.execution_principal_id != subject.principal_id
            or manifest.purpose != c.purpose
        ):
            raise InvalidMutation("Revised input differs from the original Task manifest")
        original_refs = (manifest.goal_input, *manifest.sources)
        if len(revisions) != c.input_revision - 1 or len(requests) != len(revisions):
            raise InvalidMutation("Cognition must bind the complete current accepted input chain")
        await self._authorize(subject, task, Action.TASK_READ)
        actor = await session.scalar(
            select(Principal)
            .where(Principal.id == subject.principal_id)
            .execution_options(populate_existing=True)
        )
        if actor is None or (actor.status, actor.actor_type) != (
            "active",
            subject.actor_type.value,
        ):
            raise AuthorizationDenied("Input cognition execution identity is unavailable")
        facts = []
        added: set[PayloadReference] = set()
        baseline = task.input_digest
        for number, (opening, revision) in enumerate(zip(requests, revisions, strict=True), 1):
            schema, values = parse_agent_input_revision(opening.schema, revision.values)
            if (
                (opening.tenant_id, opening.task_id, revision.tenant_id, revision.task_id)
                != (task.tenant_id, task.id, task.tenant_id, task.id)
                or opening.round != number
                or revision.round != number
                or revision.revision != 1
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
                or revision.input_digest
                != task_agent_revision_digest(task.id, number, schema, values)
                or revision.values != values.model_dump(mode="json")
            ):
                raise InvalidMutation("Accepted input revision chain is invalid or changed")
            human = await session.scalar(
                select(Principal)
                .where(Principal.id == revision.submitted_by)
                .execution_options(populate_existing=True)
            )
            if human is None or (human.status, human.actor_type) != ("active", "human"):
                raise AuthorizationDenied("Input revision submitter is no longer an active human")
            human_subject = AuthorizationSubject(
                human.id,
                ActorType.HUMAN,
                AuthenticationMethod.TRUSTED_SYSTEM,
                task.tenant_id,
                "internal:input-revision-recheck",
                subject.correlation_id,
                subject.trace_id,
            )
            review_text = None
            if isinstance(schema, TaskAgentHandoffInputSchema):
                if not isinstance(values, TaskAgentHandoffInputValues):
                    raise InvalidMutation("Handoff value profile differs")
                await self._authorize(human_subject, task, Action.TASK_PROVIDE_INPUT)
                await self._authorize(subject, task, Action.EXECUTION_OPERATE)
                await read_handoff_resolution(session, task, opening, revision)
                artifacts: tuple[PayloadReference, ...] = ()
            elif isinstance(schema, TaskAgentReviewInputSchema):
                if not isinstance(values, TaskAgentReviewInputValues):
                    raise InvalidMutation("Review input value profile differs")
                await self._authorize(
                    human_subject,
                    task,
                    Action.APPROVAL_DECIDE,
                    approval_id=schema.origin.approval_id,
                )
                await self._authorize(subject, task, Action.EXECUTION_OPERATE)
                document = await read_review_document(session, task, schema, values)
                review_text, outcome = await read_review_command(session, task, schema)
                if (
                    document.revision.request_id,
                    document.revision.revision_id,
                    document.revision.submitted_by,
                    document.revision.input_digest,
                    outcome.decided_by,
                    opening.deadline_at,
                    opening.closed_at,
                    revision.created_at,
                ) != (
                    opening.id,
                    revision.id,
                    revision.submitted_by,
                    revision.input_digest,
                    revision.submitted_by,
                    schema.origin.deadline,
                    schema.origin.resumed_at,
                    schema.origin.resumed_at,
                ):
                    raise InvalidMutation(
                        "Review input rows differ from their actual completed human decision"
                    )
                artifacts = ()
            else:
                if not isinstance(values, TaskAgentInputValues) or not isinstance(
                    schema, TaskAgentInputRequestSchema
                ):
                    raise InvalidMutation("Parameter input value profile differs")
                await self._authorize(human_subject, task, Action.TASK_PROVIDE_INPUT)
                target = TaskInputValueTarget(
                    c.scope, task.id, task.employee_release_id, baseline, opening.id
                )
                submitted = await self._values.validate(human_subject, target, schema, values)
                consumed = await self._values.validate_for_cognition(
                    subject, target, schema, values
                )
                if submitted != consumed or consumed.values != values:
                    raise InvalidMutation("Current input normalization differs from accepted facts")
                artifacts = consumed.artifacts
            links = (
                await session.scalars(
                    select(InputRevisionArtifact)
                    .where(
                        InputRevisionArtifact.tenant_id == task.tenant_id,
                        InputRevisionArtifact.input_revision_id == revision.id,
                    )
                    .execution_options(populate_existing=True)
                )
            ).all()
            if len(links) != len(artifacts) or {
                (row.tenant_id, row.input_revision_id, row.artifact_id, row.artifact_version)
                for row in links
            } != {
                (task.tenant_id, revision.id, ref.artifact_id, ref.artifact_version)
                for ref in artifacts
            }:
                raise InvalidMutation("Accepted revision Artifact lineage differs")
            if egress:
                if self._export is None:
                    raise InvalidMutation("Current revision export proof is not configured")
                await self._export.verify_revision_export(session, subject, request, revision.id)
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
            added.update(artifacts)
            baseline = revision.input_digest
        expected = (*original_refs, *sorted(added - set(original_refs), key=_reference_key))
        if request.input_references != expected or c.input_digest != baseline:
            raise InvalidMutation("Cognition input digest or complete source references differ")
        result = None
        if facts:
            result = TaskModelInputRevisions(
                model_request_hash(request),
                payload_checksum(c.model_dump(mode="json")),
                tuple(facts),
                accepted_artifacts=tuple(sorted(added, key=_reference_key)),
            )
            result.payload(request)
        for opening, revision in zip(requests, revisions, strict=True):
            schema, values = parse_agent_input_revision(opening.schema, revision.values)
            human = await session.scalar(
                select(Principal)
                .where(Principal.id == revision.submitted_by)
                .execution_options(populate_existing=True)
            )
            if human is None or (human.status, human.actor_type) != ("active", "human"):
                raise AuthorizationDenied("Input submitter changed during current source reads")
            await self._authorize(
                AuthorizationSubject(
                    human.id,
                    ActorType.HUMAN,
                    AuthenticationMethod.TRUSTED_SYSTEM,
                    task.tenant_id,
                    "internal:input-revision-final",
                    subject.correlation_id,
                    subject.trace_id,
                ),
                task,
                Action.APPROVAL_DECIDE
                if isinstance(schema, TaskAgentReviewInputSchema)
                else Action.TASK_PROVIDE_INPUT,
                approval_id=schema.origin.approval_id
                if isinstance(schema, TaskAgentReviewInputSchema)
                else None,
            )
            if isinstance(schema, TaskAgentReviewInputSchema):
                if not isinstance(values, TaskAgentReviewInputValues):
                    raise InvalidMutation("Review value profile changed during source reads")
                await read_review_document(session, task, schema, values)
                current_reason, _ = await read_review_command(session, task, schema)
                if current_reason != next(
                    f.review_text for f in facts if f.revision_id == revision.id
                ):
                    raise InvalidMutation("Human review changed during current source reads")
                await self._authorize(subject, task, Action.EXECUTION_OPERATE)
            elif isinstance(schema, TaskAgentHandoffInputSchema):
                await read_handoff_resolution(session, task, opening, revision)
                await self._authorize(subject, task, Action.EXECUTION_OPERATE)
        await self._authorize(subject, task, Action.TASK_READ)
        _, _, _, current = await self._snapshot(session, request)
        if current != fingerprint:
            raise InvalidMutation("Input revision facts changed during current source reads")
        if egress:
            record_revision_prefix(model_request_hash(request), task.input_digest, result)
        return result

    async def read_for_preparation(
        self,
        session: AsyncSession,
        subject: AuthorizationSubject,
        request: ModelCallInputs,
    ) -> TaskModelInputRevisions:
        # Preparation is an input fact. The Model Gateway still independently calls
        # read() with its actual export proof before funding and every possible send.
        try:
            async with asyncio.timeout(TASK_INPUT_VALIDATION_SECONDS):
                result = await self._read(session, subject, request, egress=False)
                if result is None:
                    raise InvalidMutation("Revised preparation requires accepted input facts")
                return result
        except TimeoutError:
            raise TaskInputValidationUnavailable(
                "Input preparation sources are unavailable"
            ) from None

    async def _authorize(
        self,
        subject: AuthorizationSubject,
        task: Task,
        action: Action,
        *,
        approval_id: UUID | None = None,
    ) -> None:
        actor, decision = await self._authorization.authorize(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                action.value,
                "approval" if approval_id is not None else "task",
                approval_id if approval_id is not None else task.id,
                ResourceScope(task.tenant_id, task.organization_id, task.workspace_id),
            ),
            resource=ResourceAttributes(task.owner_principal_id, "active"),
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if (
            actor is None
            or not decision.allowed
            or (actor.tenant_id, actor.principal_id, actor.actor_type)
            != (subject.tenant_id, subject.principal_id, subject.actor_type)
        ):
            raise AuthorizationDenied("Current Task input revision permission is required")

    async def _snapshot(
        self, session: AsyncSession, request: ModelCallInputs | ModelCallRequest
    ) -> tuple[Task, tuple[InputRequest, ...], tuple[InputRevision, ...], str]:
        c = request.context
        task = await session.scalar(
            select(Task)
            .where(Task.tenant_id == c.scope.tenant_id, Task.id == c.owner_id)
            .execution_options(populate_existing=True)
        )
        if task is None:
            raise ResourceNotFound("Original input revision Task is unavailable")
        if (task.organization_id, task.workspace_id, task.employee_release_id) != (
            c.scope.organization_id,
            c.scope.workspace_id,
            c.release.object_id,
        ):
            raise InvalidMutation("Input revision Task scope or fixed Release differs")
        openings = tuple(
            (
                await session.scalars(
                    select(InputRequest)
                    .where(
                        InputRequest.tenant_id == task.tenant_id, InputRequest.task_id == task.id
                    )
                    .order_by(InputRequest.round)
                    .limit(7)
                    .execution_options(populate_existing=True)
                )
            ).all()
        )
        revisions = tuple(
            (
                await session.scalars(
                    select(InputRevision)
                    .where(
                        InputRevision.tenant_id == task.tenant_id, InputRevision.task_id == task.id
                    )
                    .order_by(InputRevision.round)
                    .limit(7)
                    .execution_options(populate_existing=True)
                )
            ).all()
        )
        body = {
            "task": [
                str(task.owner_principal_id),
                str(task.requester_principal_id),
                task.input_digest,
                task.input_manifest,
            ],
            "requests": [
                [
                    str(r.id),
                    str(r.tenant_id),
                    str(r.task_id),
                    r.round,
                    r.schema,
                    r.baseline_input_digest,
                    str(r.assignee_principal_id),
                    r.deadline_at.isoformat(),
                    r.close_reason,
                    r.closed_at.isoformat() if r.closed_at else None,
                ]
                for r in openings
            ],
            "revisions": [
                [
                    str(r.id),
                    str(r.tenant_id),
                    str(r.task_id),
                    str(r.request_id),
                    r.round,
                    r.revision,
                    str(r.submitted_by),
                    r.values,
                    r.input_digest,
                ]
                for r in revisions
            ],
        }
        links = (
            (
                await session.scalars(
                    select(InputRevisionArtifact)
                    .where(
                        InputRevisionArtifact.tenant_id == task.tenant_id,
                        InputRevisionArtifact.input_revision_id.in_([r.id for r in revisions]),
                    )
                    .limit(193)
                    .execution_options(populate_existing=True)
                )
            ).all()
            if revisions
            else []
        )
        if len(links) > 192:
            raise InvalidMutation("Input revision Artifact lineage exceeds its bound")
        body["links"] = sorted(
            [str(r.tenant_id), str(r.input_revision_id), str(r.artifact_id), r.artifact_version]
            for r in links
        )
        return task, openings, revisions, payload_checksum(body)
