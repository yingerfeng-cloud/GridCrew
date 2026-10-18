"""S3 human command boundary: authorize, bind rounds, then durably enqueue."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from typing import Protocol
from uuid import UUID

from gridcrew_contracts.assembly import AssetScopeContract
from gridcrew_contracts.task_agent_approval_review import TaskAgentApprovalReview
from gridcrew_contracts.task_agent_handoff_values import (
    TaskAgentHandoffInputSchema,
    TaskAgentHandoffInputValues,
)
from gridcrew_contracts.task_agent_input_values import (
    TaskAgentInputRequestSchema,
    TaskAgentInputValues,
)
from gridcrew_contracts.task_publication_recovery import (
    TaskPublicationRecoveryView,
    TaskPublicationResolutionSelection,
)
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application.authorization import (
    ActorContext,
    AuthorizationDecision,
    AuthorizationRequest,
    ResourceScope,
)
from gridcrew_application.platform import (
    AuthorizationDenied,
    AuthorizationSubject,
    InvalidMutation,
    MutationMetadata,
    ResourceConflict,
    ResourceNotFound,
    mutation_metadata,
)
from gridcrew_application.policy import (
    Action,
    AuthorizationService,
    ResourceAttributes,
)
from gridcrew_application.task_approval_reviews import TaskApprovalReviewReader
from gridcrew_application.task_input_values import (
    TaskAgentInputValueValidator,
    TaskInputValueTarget,
)
from gridcrew_application.task_publication_recovery import TaskPublicationRecoveryReader
from gridcrew_application.tasks import TaskRecord, TaskStore

REVIEW_CONTEXT_SCHEMA: dict[str, object] = {
    "type": "object",
    "required": ["review_context"],
    "properties": {"review_context": {"type": "string", "minLength": 1, "maxLength": 512}},
    "additionalProperties": False,
}


@dataclass(frozen=True, slots=True)
class InputRequestRecord:
    id: UUID
    task_id: UUID
    round: int
    schema: dict[str, object]
    baseline_input_digest: str
    assignee_principal_id: UUID
    deadline_at: datetime
    close_reason: str | None
    closed_at: datetime | None


@dataclass(frozen=True, slots=True)
class InputRevisionRecord:
    id: UUID
    request_id: UUID
    round: int
    revision: int
    submitted_by: UUID
    values: dict[str, object]
    input_digest: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class InputRequestDetailRecord:
    request: InputRequestRecord
    revisions: tuple[InputRevisionRecord, ...]


@dataclass(frozen=True, slots=True)
class ApprovalRoundRecord:
    approval_id: UUID
    task_id: UUID
    round: int
    target_action: str
    subject_digest: str
    risk_level: str
    approver_principal_id: UUID
    escalation_principal_id: UUID | None
    deadline_at: datetime
    status_view: str
    decision: str | None = None


@dataclass(frozen=True, slots=True)
class ApprovalDetailRecord:
    id: UUID
    task_id: UUID
    approval_type: str
    rounds: tuple[ApprovalRoundRecord, ...]


@dataclass(frozen=True, slots=True)
class CommandReceiptRecord:
    tenant_id: UUID
    task_id: UUID
    command_id: UUID
    command_type: str
    target_input_round: int | None
    target_approval_round: int | None
    phase: str
    result_code: str | None
    result_summary: dict[str, object]
    run_id: str | None
    run_generation: int
    accepted_at: datetime | None
    completed_at: datetime | None
    receipt_sequence: int


class TaskCommandStore(Protocol):
    async def list_input_requests(
        self, tenant_id: UUID, task_id: UUID
    ) -> tuple[InputRequestDetailRecord, ...]: ...

    async def list_approvals(
        self, tenant_id: UUID, principal_id: UUID
    ) -> tuple[ApprovalDetailRecord, ...]: ...

    async def get_approval(
        self, tenant_id: UUID, approval_id: UUID
    ) -> ApprovalDetailRecord | None: ...

    async def get_input_request(
        self, tenant_id: UUID, task_id: UUID, round: int
    ) -> InputRequestRecord | None: ...

    async def get_approval_round(
        self, tenant_id: UUID, approval_id: UUID, round: int
    ) -> ApprovalRoundRecord | None: ...

    async def persist_command(
        self,
        *,
        context: ActorContext,
        task: TaskRecord,
        command_id: UUID,
        command_type: str,
        target_input_round: int | None,
        target_approval_round: int | None,
        approval_id: UUID | None,
        payload: dict[str, object],
        metadata: MutationMetadata,
    ) -> CommandReceiptRecord: ...

    async def get_receipt(
        self, tenant_id: UUID, task_id: UUID, command_id: UUID
    ) -> CommandReceiptRecord | None: ...


class TaskCommandService:
    def __init__(
        self,
        authorization: AuthorizationService,
        tasks: TaskStore,
        commands: TaskCommandStore,
        *,
        input_values: TaskAgentInputValueValidator | None = None,
        approval_reviews: TaskApprovalReviewReader | None = None,
        publication_recovery: TaskPublicationRecoveryReader | None = None,
    ) -> None:
        self._authorization = authorization
        self._tasks = tasks
        self._commands = commands
        self._input_values = input_values
        self._approval_reviews = approval_reviews
        self._publication_recovery = publication_recovery

    async def list_input_requests(
        self, subject: AuthorizationSubject, task_id: UUID
    ) -> tuple[InputRequestDetailRecord, ...]:
        task = await self._task(subject, task_id)
        await self._require(subject, task, Action.TASK_READ)
        return await self._commands.list_input_requests(subject.tenant_id, task_id)

    async def list_approvals(
        self, subject: AuthorizationSubject
    ) -> tuple[ApprovalDetailRecord, ...]:
        if subject.actor_type is not ActorType.HUMAN:
            raise AuthorizationDenied("approval inbox requires a human principal")
        candidates = await self._commands.list_approvals(subject.tenant_id, subject.principal_id)
        visible: list[ApprovalDetailRecord] = []
        for candidate in candidates:
            task = await self._task(subject, candidate.task_id)
            try:
                await self._require(subject, task, Action.APPROVAL_READ, candidate.id)
            except AuthorizationDenied:
                continue
            visible.append(candidate)
        return tuple(visible)

    async def get_approval(
        self, subject: AuthorizationSubject, approval_id: UUID
    ) -> ApprovalDetailRecord:
        if subject.actor_type is not ActorType.HUMAN:
            raise AuthorizationDenied("approval inbox requires a human principal")
        approval = await self._commands.get_approval(subject.tenant_id, approval_id)
        if approval is None or not any(
            item.approver_principal_id == subject.principal_id for item in approval.rounds
        ):
            raise ResourceNotFound("approval not found")
        task = await self._task(subject, approval.task_id)
        await self._require(subject, task, Action.APPROVAL_READ, approval_id)
        return approval

    async def get_approval_subject(
        self, subject: AuthorizationSubject, approval_id: UUID, round: int
    ) -> TaskAgentApprovalReview:
        if subject.actor_type is not ActorType.HUMAN:
            raise AuthorizationDenied("approval review requires a human principal")
        if type(round) is not int or not 1 <= round <= 6:
            raise InvalidMutation("Agent approval round is outside its bound")
        record = await self._commands.get_approval_round(subject.tenant_id, approval_id, round)
        if record is None or record.approver_principal_id != subject.principal_id:
            raise ResourceNotFound("approval subject not found")
        task = await self._task(subject, record.task_id)
        await self._require(subject, task, Action.APPROVAL_READ, approval_id)
        await self._require(subject, task, Action.TASK_READ)
        if record.target_action != "task:execute_agent_plan":
            raise ResourceNotFound("Agent approval subject not found")
        if self._approval_reviews is None:
            raise InvalidMutation("Agent approval review is unavailable")
        view = await self._approval_reviews.read(subject, approval_id, round)
        if (view.approval_id, view.task_id, view.round, view.subject_digest) != (
            approval_id,
            task.id,
            round,
            record.subject_digest,
        ):
            raise InvalidMutation("Approval review differs from its assigned round")
        await self._require(subject, task, Action.APPROVAL_READ, approval_id)
        await self._require(subject, task, Action.TASK_READ)
        return view

    async def submit_input_revision(
        self,
        subject: AuthorizationSubject,
        *,
        task_id: UUID,
        round: int,
        command_id: UUID,
        review_context: str | None = None,
        agent_values: TaskAgentInputValues | None = None,
        reason: str,
    ) -> CommandReceiptRecord:
        if subject.actor_type is not ActorType.HUMAN:
            raise AuthorizationDenied("human input requires a human principal")
        if round < 1:
            raise InvalidMutation("input round must be positive")
        task = await self._task(subject, task_id)
        request = await self._commands.get_input_request(subject.tenant_id, task_id, round)
        if request is None:
            raise ResourceNotFound("input request not found")
        if request.assignee_principal_id != subject.principal_id:
            raise AuthorizationDenied("input is assigned to another principal")
        handoff = request.schema.get("profile") == "gridcrew.task.agent.handoff-input.v1"
        if handoff:
            if review_context is None or agent_values is not None:
                raise InvalidMutation("Handoff accepts only new human replanning context")
            try:
                descriptor = TaskAgentHandoffInputSchema.model_validate(request.schema)
                normalized_context = TaskAgentHandoffInputValues(review_context=review_context)
            except ValueError:
                raise InvalidMutation("Handoff input descriptor or context is invalid") from None
            if (
                descriptor.task_id,
                descriptor.release.object_id,
                descriptor.baseline_input_digest,
                descriptor.input_revision,
                descriptor.scope.tenant_id,
                descriptor.scope.organization_id,
                descriptor.scope.workspace_id,
            ) != (
                task.id,
                task.employee_release_id,
                request.baseline_input_digest,
                round,
                task.tenant_id,
                task.organization_id,
                task.workspace_id,
            ):
                raise InvalidMutation("Handoff input differs from its original Task")
            values: dict[str, object] = normalized_context.model_dump(mode="json")
        elif request.schema == REVIEW_CONTEXT_SCHEMA:
            if review_context is None or agent_values is not None:
                raise InvalidMutation("Input values do not match the review-context request")
            values = {"review_context": _bounded(review_context, "review_context", 512)}
        else:
            if agent_values is None or review_context is not None or self._input_values is None:
                raise InvalidMutation("input request schema is not supported")
            try:
                schema = TaskAgentInputRequestSchema.model_validate(request.schema)
            except ValueError:
                raise InvalidMutation("input request schema is not supported") from None
            await self._require(subject, task, Action.TASK_PROVIDE_INPUT)
            normalized = await self._input_values.validate(
                subject,
                TaskInputValueTarget(
                    AssetScopeContract(
                        tenant_id=task.tenant_id,
                        organization_id=task.organization_id,
                        workspace_id=task.workspace_id,
                    ),
                    task.id,
                    task.employee_release_id,
                    request.baseline_input_digest,
                    request.id,
                ),
                schema,
                agent_values,
            )
            values = normalized.values.model_dump(mode="json")
        normalized_reason = _bounded(reason, "reason", 512)
        context, decision = await self._require(subject, task, Action.TASK_PROVIDE_INPUT)
        payload: dict[str, object] = {
            "values": values,
            "reason": normalized_reason,
        }
        if agent_values is not None or handoff:
            payload["input_request_checksum"] = payload_checksum(request.schema)
        metadata = mutation_metadata(
            context,
            decision,
            Action.TASK_PROVIDE_INPUT,
            str(command_id),
            {
                "task_id": str(task_id),
                "organization_id": str(task.organization_id),
                "workspace_id": str(task.workspace_id),
                "round": round,
                "command_id": str(command_id),
                "actor_id": str(context.principal_id),
                "payload": payload,
            },
            reason=normalized_reason,
        )
        return await self._commands.persist_command(
            context=context,
            task=task,
            command_id=command_id,
            command_type="provide_input",
            target_input_round=round,
            target_approval_round=None,
            approval_id=None,
            payload=payload,
            metadata=metadata,
        )

    async def submit_approval_decision(
        self,
        subject: AuthorizationSubject,
        *,
        approval_id: UUID,
        round: int,
        command_id: UUID,
        decision_kind: str,
        conditions: dict[str, object] | None,
        reason: str,
        expected_subject_digest: str | None = None,
    ) -> CommandReceiptRecord:
        if subject.actor_type is not ActorType.HUMAN:
            raise AuthorizationDenied("approval requires a human principal")
        if round < 1:
            raise InvalidMutation("approval round must be positive")
        approval = await self._commands.get_approval_round(subject.tenant_id, approval_id, round)
        if approval is None:
            raise ResourceNotFound("approval round not found")
        task = await self._task(subject, approval.task_id)
        if subject.principal_id == task.requester_principal_id:
            raise AuthorizationDenied("the requester cannot approve their own task")
        if approval.approver_principal_id != subject.principal_id:
            raise AuthorizationDenied("approval is assigned to another principal")
        if approval.target_action == "task:execute_agent_plan" and expected_subject_digest is None:
            raise InvalidMutation("Agent approval requires the reviewed subject digest")
        if (
            expected_subject_digest is not None
            and expected_subject_digest != approval.subject_digest
        ):
            raise ResourceConflict("Approval subject changed; reload the recorded plan")
        _approval_conditions(decision_kind, conditions)
        normalized_reason = _bounded(reason, "reason", 512)
        context, auth = await self._require(
            subject, task, Action.APPROVAL_DECIDE, resource_id=approval_id
        )
        if approval.target_action == "task:execute_agent_plan":
            view = await self.get_approval_subject(subject, approval_id, round)
            if (
                view.subject_digest != expected_subject_digest
                or view.input_status != "current"
                or view.current_task_risk_level != view.subject.task_risk_level
                or any(item.status != "active" for item in view.capabilities)
            ):
                raise ResourceConflict(
                    "Approval input, capability, risk or subject changed; reload the recorded plan"
                )
            context, auth = await self._require(
                subject, task, Action.APPROVAL_DECIDE, resource_id=approval_id
            )
        payload: dict[str, object] = {
            "approval_id": str(approval_id),
            "decision": decision_kind,
            "conditions": conditions or {},
            "reason": normalized_reason,
            "subject_digest": approval.subject_digest,
        }
        metadata = mutation_metadata(
            context,
            auth,
            Action.APPROVAL_DECIDE,
            str(command_id),
            {
                "task_id": str(task.id),
                "organization_id": str(task.organization_id),
                "workspace_id": str(task.workspace_id),
                "approval_id": str(approval_id),
                "round": round,
                "command_id": str(command_id),
                "actor_id": str(context.principal_id),
                "payload": payload,
            },
            reason=normalized_reason,
        )
        return await self._commands.persist_command(
            context=context,
            task=task,
            command_id=command_id,
            command_type="approval_decide",
            target_input_round=None,
            target_approval_round=round,
            approval_id=approval_id,
            payload=payload,
            metadata=metadata,
        )

    async def get_receipt(
        self,
        subject: AuthorizationSubject,
        *,
        task_id: UUID,
        command_id: UUID,
    ) -> CommandReceiptRecord:
        task = await self._task(subject, task_id)
        await self._require(subject, task, Action.TASK_READ)
        receipt = await self._commands.get_receipt(subject.tenant_id, task_id, command_id)
        if receipt is None:
            raise ResourceNotFound("command receipt not found")
        return receipt

    async def request_cancel(
        self,
        subject: AuthorizationSubject,
        *,
        task_id: UUID,
        command_id: UUID,
        expected_projection_version: int,
        reason: str,
    ) -> CommandReceiptRecord:
        return await self._persist_lifecycle_command(
            subject,
            task_id=task_id,
            command_id=command_id,
            command_type="cancel",
            action=Action.TASK_CANCEL,
            expected_projection_version=expected_projection_version,
            reason=reason,
        )

    async def resume_compensation(
        self,
        subject: AuthorizationSubject,
        *,
        task_id: UUID,
        command_id: UUID,
        expected_projection_version: int,
        reason: str,
        publication_resolution: TaskPublicationResolutionSelection | None = None,
    ) -> CommandReceiptRecord:
        if subject.actor_type is not ActorType.HUMAN:
            raise AuthorizationDenied("compensation recovery requires a human operator")
        return await self._persist_lifecycle_command(
            subject,
            task_id=task_id,
            command_id=command_id,
            command_type="resume_compensation",
            action=Action.TASK_RECOVER,
            expected_projection_version=expected_projection_version,
            reason=reason,
            publication_resolution=publication_resolution,
        )

    async def get_publication_recovery(
        self, subject: AuthorizationSubject, task_id: UUID
    ) -> TaskPublicationRecoveryView:
        if subject.actor_type is not ActorType.HUMAN:
            raise AuthorizationDenied("Publication recovery review requires a human operator")
        task = await self._task(subject, task_id)
        for action in (Action.TASK_READ, Action.TASK_RECOVER, Action.TASK_RESOLVE_PUBLICATION):
            await self._require(subject, task, action)
        if self._publication_recovery is None:
            raise InvalidMutation("Publication recovery review is unavailable")
        view = await self._publication_recovery.read(subject, task_id)
        if view.task_id != task.id:
            raise InvalidMutation("Publication recovery review differs from its original Task")
        await self._require(subject, task, Action.TASK_RESOLVE_PUBLICATION)
        return view

    async def _persist_lifecycle_command(
        self,
        subject: AuthorizationSubject,
        *,
        task_id: UUID,
        command_id: UUID,
        command_type: str,
        action: Action,
        expected_projection_version: int,
        reason: str,
        publication_resolution: TaskPublicationResolutionSelection | None = None,
    ) -> CommandReceiptRecord:
        if type(expected_projection_version) is not int or expected_projection_version < 1:
            raise InvalidMutation("expected projection version must be positive")
        task = await self._task(subject, task_id)
        normalized_reason = _bounded(reason, "reason", 512)
        context, decision = await self._require(subject, task, action)
        payload: dict[str, object] = {
            "expected_projection_version": expected_projection_version,
            "reason": normalized_reason,
        }
        if publication_resolution is not None:
            if command_type != "resume_compensation":
                raise InvalidMutation(
                    "Publication disposition only belongs to fixed compensation recovery"
                )
            selection = TaskPublicationResolutionSelection.model_validate(
                publication_resolution.model_dump()
            )
            view = await self.get_publication_recovery(subject, task.id)
            if (selection.registration_id, selection.frame_checksum) != (
                view.registration_id,
                view.frame_checksum,
            ) or (selection.disposition == "retain_recorded_effect") != (view.effect == "recorded"):
                raise ResourceConflict(
                    "Publication disposition differs from current reviewed facts"
                )
            await self._require(subject, task, Action.TASK_RESOLVE_PUBLICATION)
            payload["publication_resolution"] = selection.model_dump(mode="json")
        metadata = mutation_metadata(
            context,
            decision,
            action,
            str(command_id),
            {
                "task_id": str(task.id),
                "organization_id": str(task.organization_id),
                "workspace_id": str(task.workspace_id),
                "command_type": command_type,
                "command_id": str(command_id),
                "actor_id": str(context.principal_id),
                "payload": payload,
            },
            reason=normalized_reason,
        )
        return await self._commands.persist_command(
            context=context,
            task=task,
            command_id=command_id,
            command_type=command_type,
            target_input_round=None,
            target_approval_round=None,
            approval_id=None,
            payload=payload,
            metadata=metadata,
        )

    async def _task(self, subject: AuthorizationSubject, task_id: UUID) -> TaskRecord:
        task = await self._tasks.get_task(subject.tenant_id, task_id)
        if task is None:
            raise ResourceNotFound("task not found")
        return task

    async def _require(
        self,
        subject: AuthorizationSubject,
        task: TaskRecord,
        action: Action,
        resource_id: UUID | None = None,
    ) -> tuple[ActorContext, AuthorizationDecision]:
        context, decision = await self._authorization.authorize(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                action=action.value,
                resource_type="approval"
                if action in {Action.APPROVAL_READ, Action.APPROVAL_DECIDE}
                else "task",
                resource_id=resource_id or task.id,
                scope=ResourceScope(
                    subject.tenant_id,
                    organization_id=task.organization_id,
                    workspace_id=task.workspace_id,
                ),
            ),
            resource=ResourceAttributes(
                owner_principal_id=task.owner_principal_id,
                status=task.execution.state if task.execution else "pending",
            ),
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if context is None or not decision.allowed:
            raise AuthorizationDenied("the requested action is not allowed")
        return replace(context, trace_parent=subject.trace_parent), decision


def _bounded(value: str, field: str, maximum: int) -> str:
    normalized = value.strip()
    if not normalized or len(normalized) > maximum or "\x00" in normalized:
        raise InvalidMutation(f"{field} must be non-blank and at most {maximum} characters")
    return normalized


def _approval_conditions(decision: str, conditions: dict[str, object] | None) -> None:
    if decision not in {"approved", "rejected", "changes_requested", "conditionally_approved"}:
        raise InvalidMutation("approval decision is not supported")
    if decision != "conditionally_approved":
        if conditions is not None:
            raise InvalidMutation("conditions require conditional approval")
        return
    if (
        not conditions
        or set(conditions) - {"require_source_checksum", "max_output_bytes"}
        or all(value is None for value in conditions.values())
    ):
        raise InvalidMutation("approval conditions must be fixed and verifiable")
    checksum = conditions.get("require_source_checksum")
    if checksum is not None and (
        not isinstance(checksum, str)
        or len(checksum) != 64
        or any(character not in "0123456789abcdef" for character in checksum)
    ):
        raise InvalidMutation("source checksum condition is invalid")
    max_bytes = conditions.get("max_output_bytes")
    if max_bytes is not None and (
        type(max_bytes) is not int or max_bytes < 1 or max_bytes > 10485760
    ):
        raise InvalidMutation("output byte limit condition is invalid")
