"""Immutable original handoff and accepted input facts in the existing Task model."""

import hashlib
import json
from datetime import datetime
from uuid import UUID, uuid5

from gridcrew_application import InvalidMutation, ResourceNotFound
from gridcrew_application.agent_handoff_context import handoff_context_checksum
from gridcrew_contracts.model_execution import ModelExecutionBinding
from gridcrew_contracts.task_agent import TaskAgentPlan
from gridcrew_contracts.task_agent_handoff import (
    TaskAgentHandoffDocument,
    TaskAgentHandoffResolution,
    handoff_input_schema,
    handoff_operation_id,
)
from gridcrew_contracts.task_agent_handoff_values import (
    TaskAgentHandoffInputSchema,
    TaskAgentHandoffInputValues,
)
from gridcrew_contracts.task_agent_input_opening import (
    TaskAgentInputOpenRequest,
    task_agent_input_open_checksum,
)
from gridcrew_contracts.task_commands import InputRevisionOutcome
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.models import (
    ActivityOperation,
    AuditEvent,
    CommandReceipt,
    InputRequest,
    InputRevision,
    OutboxEvent,
    Task,
    TaskCommand,
)

OPERATION = "task_agent_handoff_prepare"
RESOLUTION = "task_agent_handoff_input"


def handoff_command_checksum(command: TaskCommand) -> str:
    # This is the original M2 mutation_metadata digest, including actor and scope.
    body = {
        "task_id": str(command.task_id),
        "organization_id": str(command.organization_id),
        "workspace_id": str(command.workspace_id),
        "round": command.target_input_round,
        "command_id": str(command.command_id),
        "actor_id": str(command.actor_id),
        "payload": command.payload,
    }
    return hashlib.sha256(
        json.dumps(body, default=str, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def add_handoff_preparation(
    session: AsyncSession,
    task: Task,
    request_id: UUID,
    request: TaskAgentInputOpenRequest,
    plan: TaskAgentPlan,
    binding: ModelExecutionBinding,
    now: datetime,
) -> None:
    document = TaskAgentHandoffDocument(
        request=request, plan=plan, binding=binding, prepared_at=now
    )
    schema = handoff_input_schema(request, plan)
    body = document.model_dump(mode="json")
    session.add(
        ActivityOperation(
            tenant_id=task.tenant_id,
            operation_id=schema.preparation_operation_id,
            task_id=task.id,
            operation_type=OPERATION,
            target_type="input_request",
            target_id=request_id,
            request_hash=schema.opening_checksum,
            state="applied",
            external_receipt=body,
            result_digest=payload_checksum(body),
            first_run_id=binding.run_id,
            completed_run_id=binding.run_id,
            attempt_count=1,
            outcome_verified_at=now,
        )
    )


async def read_handoff_preparation(
    session: AsyncSession, task: Task, opening: InputRequest
) -> tuple[TaskAgentHandoffDocument, str]:
    schema = TaskAgentHandoffInputSchema.model_validate(opening.schema)
    identity = handoff_operation_id(task.tenant_id, task.id, opening.round)
    operation = await session.get(ActivityOperation, (task.tenant_id, identity))
    if operation is None:
        raise ResourceNotFound("Original handoff preparation is unavailable")
    document = TaskAgentHandoffDocument.model_validate(operation.external_receipt)
    original = document.request
    c = original.decision.inputs.context
    checksum = payload_checksum(document.model_dump(mode="json"))
    if (
        schema != handoff_input_schema(original, document.plan)
        or (schema.scope.tenant_id, schema.scope.organization_id, schema.scope.workspace_id)
        != (task.tenant_id, task.organization_id, task.workspace_id)
        or (schema.task_id, schema.release.object_id, original.assignee_principal_id)
        != (task.id, task.employee_release_id, task.requester_principal_id)
        or (
            opening.tenant_id,
            opening.task_id,
            opening.round,
            opening.baseline_input_digest,
            opening.assignee_principal_id,
            opening.deadline_at,
        )
        != (
            task.tenant_id,
            task.id,
            original.input_round,
            c.input_digest,
            original.assignee_principal_id,
            original.deadline_at,
        )
        or (
            operation.tenant_id,
            operation.operation_id,
            operation.task_id,
            operation.operation_type,
            operation.target_type,
            operation.target_id,
            operation.request_hash,
            operation.state,
            operation.result_digest,
            operation.first_run_id,
            operation.completed_run_id,
        )
        != (
            task.tenant_id,
            identity,
            task.id,
            OPERATION,
            "input_request",
            opening.id,
            task_agent_input_open_checksum(original),
            "applied",
            checksum,
            document.binding.run_id,
            document.binding.run_id,
        )
    ):
        raise InvalidMutation("Handoff differs from its immutable original checked Task")
    audit = await session.get(AuditEvent, uuid5(identity, "audit"))
    event = await session.get(OutboxEvent, uuid5(identity, "event"))
    if (
        audit is None
        or event is None
        or (
            audit.tenant_id,
            audit.organization_id,
            audit.workspace_id,
            audit.actor_id,
            audit.action,
            audit.object_type,
            audit.object_id,
            audit.occurred_at,
        )
        != (
            task.tenant_id,
            task.organization_id,
            task.workspace_id,
            c.actor_principal_id,
            "task:request_handoff",
            "input_request",
            opening.id,
            document.prepared_at,
        )
        or (
            event.tenant_id,
            event.organization_id,
            event.workspace_id,
            event.actor_id,
            event.event_type,
            event.aggregate_id,
            event.occurred_at,
        )
        != (
            task.tenant_id,
            task.organization_id,
            task.workspace_id,
            c.actor_principal_id,
            "gridcrew.task.handoff_request.v1",
            task.id,
            document.prepared_at,
        )
        or audit.after_summary != event.payload.get("result")
        or not isinstance(audit.after_summary, dict)
        or audit.after_summary.get("schema_checksum") != payload_checksum(opening.schema)
        or audit.after_summary.get("input_request_id") != str(opening.id)
    ):
        raise InvalidMutation("Original handoff audit and Outbox graph differs")
    return document, checksum


async def add_handoff_resolution(
    session: AsyncSession,
    task: Task,
    opening: InputRequest,
    command: TaskCommand,
    outcome: InputRevisionOutcome,
    run_id: str,
) -> None:
    _, preparation_checksum = await read_handoff_preparation(session, task, opening)
    assert opening.closed_at is not None
    values = TaskAgentHandoffInputValues.model_validate(command.payload.get("values"))
    document = TaskAgentHandoffResolution(
        input_schema=TaskAgentHandoffInputSchema.model_validate(opening.schema),
        preparation_checksum=preparation_checksum,
        command_id=command.command_id,
        command_payload_checksum=command.payload_hash,
        context_checksum=handoff_context_checksum(values.review_context),
        revision=outcome,
        run_id=run_id,
        accepted_at=opening.closed_at,
    )
    body = document.model_dump(mode="json")
    session.add(
        ActivityOperation(
            tenant_id=task.tenant_id,
            operation_id=outcome.revision_id,
            task_id=task.id,
            operation_type=RESOLUTION,
            target_type="input_revision",
            target_id=outcome.revision_id,
            request_hash=command.payload_hash,
            state="applied",
            external_receipt=body,
            result_digest=payload_checksum(body),
            first_run_id=run_id,
            completed_run_id=run_id,
            attempt_count=1,
            outcome_verified_at=opening.closed_at,
        )
    )


async def read_handoff_resolution(
    session: AsyncSession, task: Task, opening: InputRequest, revision: InputRevision
) -> TaskAgentHandoffResolution:
    preparation, checksum = await read_handoff_preparation(session, task, opening)
    row = await session.get(ActivityOperation, (task.tenant_id, revision.id))
    if row is None:
        raise ResourceNotFound("Accepted handoff input operation is unavailable")
    document = TaskAgentHandoffResolution.model_validate(row.external_receipt)
    values = TaskAgentHandoffInputValues.model_validate(revision.values)
    command = await session.scalar(
        select(TaskCommand)
        .where(
            TaskCommand.tenant_id == task.tenant_id, TaskCommand.command_id == document.command_id
        )
        .execution_options(populate_existing=True)
    )
    receipt = await session.scalar(
        select(CommandReceipt)
        .where(
            CommandReceipt.tenant_id == task.tenant_id,
            CommandReceipt.command_id == document.command_id,
            CommandReceipt.phase == "completed",
        )
        .order_by(CommandReceipt.receipt_sequence.desc())
        .limit(1)
        .execution_options(populate_existing=True)
    )
    outcome = InputRevisionOutcome(
        request_id=opening.id,
        revision_id=revision.id,
        round=revision.round,
        revision=revision.revision,
        input_digest=revision.input_digest,
        submitted_by=revision.submitted_by,
    )
    if (
        command is None
        or receipt is None
        or document.input_schema.model_dump(mode="json") != opening.schema
        or document.preparation_checksum != checksum
        or document.revision != outcome
        or document.accepted_at != opening.closed_at
        or document.accepted_at < preparation.prepared_at
        or document.accepted_at > opening.deadline_at
        or revision.created_at != opening.closed_at
        or document.context_checksum != handoff_context_checksum(values.review_context)
        or document.run_id != preparation.binding.run_id
        or (
            row.tenant_id,
            row.operation_id,
            row.task_id,
            row.operation_type,
            row.target_type,
            row.target_id,
            row.state,
            row.request_hash,
            row.result_digest,
            row.first_run_id,
            row.completed_run_id,
        )
        != (
            task.tenant_id,
            revision.id,
            task.id,
            RESOLUTION,
            "input_revision",
            revision.id,
            "applied",
            document.command_payload_checksum,
            payload_checksum(document.model_dump(mode="json")),
            document.run_id,
            document.run_id,
        )
        or (
            command.task_id,
            command.command_type,
            command.target_input_round,
            command.actor_id,
            command.organization_id,
            command.workspace_id,
            command.payload_hash,
        )
        != (
            task.id,
            "provide_input",
            opening.round,
            revision.submitted_by,
            task.organization_id,
            task.workspace_id,
            document.command_payload_checksum,
        )
        or command.payload.get("values") != values.model_dump(mode="json")
        or command.payload.get("input_request_checksum") != payload_checksum(opening.schema)
        or command.payload_hash != handoff_command_checksum(command)
        or command.expires_at <= document.accepted_at
        or (receipt.phase, receipt.result_code, receipt.run_id, receipt.run_generation)
        != (
            "completed",
            "input_revision_added",
            document.run_id,
            preparation.binding.run_generation,
        )
        or receipt.completed_at is None
        or receipt.completed_at < document.accepted_at
    ):
        raise InvalidMutation("Accepted handoff differs from its actual human command and receipt")
    return document
