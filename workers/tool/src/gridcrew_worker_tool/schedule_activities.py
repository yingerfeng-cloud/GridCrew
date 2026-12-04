"""Trusted Schedule occurrence creation and short Temporal close observations."""

from __future__ import annotations

import asyncio
import hashlib
import json
from contextlib import suppress
from datetime import UTC, datetime

from gridcrew_application import (
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationSubject,
    InvalidMutation,
    ResourceConflict,
    ResourceNotFound,
    ScheduleRecord,
    TaskRecord,
    TaskService,
    task_workflow_id,
)
from gridcrew_application.formal_schedule_occurrences import FormalScheduleOccurrenceService
from gridcrew_contracts import (
    CheckScheduledTaskInput,
    CheckScheduledTaskResult,
    ScheduleTaskTemplate,
    StartedScheduleOccurrence,
    StartScheduleOccurrenceInput,
)
from gridcrew_contracts.schedules import FormalScheduleTaskTemplate
from gridcrew_domain import ActorType
from gridcrew_observability.tracing import current_trace_parent
from gridcrew_persistence import SqlScheduleStore, SqlTaskStore
from gridcrew_temporal_workflows import (
    SCHEDULE_CHECK_TASK_ACTIVITY_NAME,
    SCHEDULE_START_OCCURRENCE_ACTIVITY_NAME,
    SCHEDULE_WORKFLOW_NAME,
    TASK_WORKFLOW_TASK_QUEUE,
)
from temporalio import activity
from temporalio.client import Client
from temporalio.exceptions import ApplicationError
from temporalio.service import RPCError, RPCStatusCode


class ScheduleControlActivities:
    def __init__(
        self,
        schedule_store: SqlScheduleStore,
        task_store: SqlTaskStore,
        task_service: TaskService,
        temporal_client: Client,
        *,
        formal: FormalScheduleOccurrenceService | None = None,
    ) -> None:
        self._schedules = schedule_store
        self._tasks = task_store
        self._task_service = task_service
        self._temporal_client = temporal_client
        self._formal = formal

    @activity.defn(name=SCHEDULE_START_OCCURRENCE_ACTIVITY_NAME)
    async def start_occurrence(
        self, request: StartScheduleOccurrenceInput
    ) -> StartedScheduleOccurrence:
        info = activity.info()
        if info.workflow_id != request.workflow_id or info.workflow_run_id != request.run_id:
            raise ApplicationError(
                "Schedule Activity invocation identity mismatch",
                type="GridCrewInvalidScheduleAction",
                non_retryable=True,
            )
        activity.heartbeat(
            {"phase": "resolve-schedule-action", "schedule_id": str(request.schedule_id)}
        )
        try:
            schedule = await self._schedules.get_schedule(request.tenant_id, request.schedule_id)
            template = await self._schedules.get_revision_template(
                request.tenant_id, request.schedule_id, request.revision
            )
            if schedule is None or template is None:
                raise ResourceNotFound("Schedule binding or fixed revision is missing")
            if isinstance(template, FormalScheduleTaskTemplate):
                if self._formal is None:
                    raise InvalidMutation("Formal Schedule occurrence service is unavailable")

                async def pulse() -> None:
                    while True:
                        await asyncio.sleep(2)
                        activity.heartbeat(
                            {
                                "phase": "qualify-formal-schedule",
                                "schedule_id": str(request.schedule_id),
                            }
                        )

                heartbeat = asyncio.create_task(pulse())
                try:
                    try:
                        created = await self._formal.start(
                            request,
                            activity_id=info.activity_id,
                            trace_parent=current_trace_parent(),
                        )
                    except ValueError as error:
                        raise InvalidMutation(
                            "Formal Schedule native source was rejected"
                        ) from error
                finally:
                    heartbeat.cancel()
                    with suppress(asyncio.CancelledError):
                        await heartbeat
                return StartedScheduleOccurrence(
                    tenant_id=request.tenant_id,
                    schedule_id=request.schedule_id,
                    occurrence_key=created.origin.occurrence_key,
                    scheduled_at=created.origin.scheduled_at,
                    task_id=created.task.id,
                )
            if request.schema_version != 1:
                raise InvalidMutation("Formal wrapper requires its exact formal Schedule revision")
            history = await self._temporal_client.get_workflow_handle(
                request.workflow_id, run_id=request.run_id
            ).fetch_history()
            if not history.events or not history.events[0].HasField(
                "workflow_execution_started_event_attributes"
            ):
                raise ResourceConflict("Temporal Schedule start event is missing")
            started = history.events[0].workflow_execution_started_event_attributes
            if (
                started.first_execution_run_id != request.run_id
                or started.workflow_type.name != SCHEDULE_WORKFLOW_NAME
                or started.task_queue.name != TASK_WORKFLOW_TASK_QUEUE
            ):
                raise ResourceConflict("Temporal Schedule Workflow identity differs")
            try:
                raw_schedule_id = started.search_attributes.indexed_fields["TemporalScheduledById"]
                raw_scheduled_at = started.search_attributes.indexed_fields[
                    "TemporalScheduledStartTime"
                ]
                scheduled_by = json.loads(raw_schedule_id.data)
                scheduled_at = datetime.fromisoformat(json.loads(raw_scheduled_at.data))
            except (KeyError, TypeError, ValueError) as error:
                raise ResourceConflict("Temporal Schedule start metadata is invalid") from error
            if (
                scheduled_by != schedule.temporal_schedule_id
                or scheduled_at.tzinfo is None
                or scheduled_at.microsecond != 0
            ):
                raise ResourceConflict("Temporal Schedule start metadata differs")
            scheduled_at = scheduled_at.astimezone(UTC)
            manual_command_id = await self._schedules.get_manual_trigger(
                request.tenant_id, request.schedule_id, scheduled_at, request.revision
            )
            is_backfill = (
                await self._schedules.is_backfill_occurrence(
                    request.tenant_id, request.schedule_id, scheduled_at, request.revision
                )
                if manual_command_id is None
                else False
            )
            occurrence_key = (
                f"manual:{manual_command_id}"
                if manual_command_id is not None
                else f"scheduled:{scheduled_at.isoformat(timespec='microseconds')}"
            )
            digest = hashlib.sha256(
                f"{request.tenant_id}:{request.schedule_id}:{occurrence_key}".encode()
            ).hexdigest()
            # Only the real current Activity context crosses the persisted
            # start transport. No fabricated parent from an execution UUID.
            trace_parent = current_trace_parent()
            subject = AuthorizationSubject(
                principal_id=schedule.service_principal_id,
                actor_type=ActorType.SERVICE,
                authentication_method=AuthenticationMethod.SERVICE_BEARER,
                tenant_id=request.tenant_id,
                source_fingerprint=f"schedule-occurrence:{request.schedule_id.hex}"[:128],
                correlation_id=f"schedule-{request.schedule_id.hex}-{digest[:16]}",
                trace_id=trace_parent.split("-")[1] if trace_parent else request.run_id,
                trace_parent=trace_parent,
            )
            business_key = f"schedule-{request.schedule_id.hex}-{digest[:32]}"
            task = await self._tasks.get_task_by_business_key(request.tenant_id, business_key)
            if task is None:
                try:
                    task = await self._task_service.create_task(
                        subject,
                        business_key=business_key,
                        workspace_id=schedule.workspace_id,
                        employee_release_id=schedule.employee_release_id,
                        goal=template.goal,
                        risk_level=template.risk_level,
                        artifact_id=template.artifact_id,
                        artifact_version=template.artifact_version,
                        expected_checksum=template.expected_checksum,
                        require_approval=template.require_approval,
                        approver_principal_id=template.approver_principal_id,
                        escalation_principal_id=template.escalation_principal_id,
                        reason="Scheduled employee occurrence",
                        idempotency_key=f"schedule-occurrence-{digest}",
                    )
                except (AuthorizationDenied, ResourceConflict, ResourceNotFound):
                    # An earlier attempt may have committed its Task before losing
                    # the Activity acknowledgement. Recover only that exact Task.
                    task = await self._tasks.get_task_by_business_key(
                        request.tenant_id, business_key
                    )
                    if task is None:
                        raise
            if not _matches_fixed_occurrence_task(task, schedule, template):
                raise ResourceConflict("existing occurrence Task differs from fixed Schedule input")
            await self._schedules.link_occurrence(
                tenant_id=request.tenant_id,
                schedule_id=request.schedule_id,
                occurrence_key=occurrence_key,
                scheduled_at=scheduled_at,
                trigger_kind=(
                    "manual"
                    if manual_command_id is not None
                    else "backfill"
                    if is_backfill
                    else "scheduled"
                ),
                task_id=task.id,
                workflow_id=request.workflow_id,
                run_id=request.run_id,
            )
            return StartedScheduleOccurrence(
                tenant_id=request.tenant_id,
                schedule_id=request.schedule_id,
                occurrence_key=occurrence_key,
                scheduled_at=scheduled_at,
                task_id=task.id,
            )
        except (AuthorizationDenied, InvalidMutation, ResourceConflict, ResourceNotFound) as error:
            raise ApplicationError(
                "Schedule occurrence rejected by trusted facts",
                type=type(error).__name__,
                non_retryable=True,
            ) from error

    @activity.defn(name=SCHEDULE_CHECK_TASK_ACTIVITY_NAME)
    async def check_task(self, request: CheckScheduledTaskInput) -> CheckScheduledTaskResult:
        activity.heartbeat({"phase": "observe-task-close", "task_id": str(request.task_id)})
        task = await self._tasks.get_task(request.tenant_id, request.task_id)
        linked_task_id = await self._schedules.get_occurrence_task(
            request.tenant_id, request.schedule_id, request.occurrence_key
        )
        if task is None or linked_task_id != task.id:
            raise ApplicationError(
                "Schedule occurrence Task binding is invalid",
                type="GridCrewInvalidScheduleOccurrence",
                non_retryable=True,
            )
        workflow_id = task_workflow_id(request.tenant_id, request.task_id)
        try:
            description = await self._temporal_client.get_workflow_handle(workflow_id).describe()
        except RPCError as error:
            if error.status is not RPCStatusCode.NOT_FOUND:
                raise
            decision_status = (
                "rejected" if task.dispatch_status in {"rejected", "quarantined"} else "pending"
            )
            return CheckScheduledTaskResult.model_validate({"status": decision_status})
        observed_status: str | None = (
            {
                "completed": "completed",
                "failed": "failed",
                "canceled": "cancelled",
                "timed_out": "timed_out",
                "terminated": "terminated",
            }.get(description.status.name.lower())
            if description.status is not None
            else None
        )
        if description.close_time is None or observed_status is None:
            return CheckScheduledTaskResult(status="pending")
        await self._schedules.record_occurrence_result(
            tenant_id=request.tenant_id,
            schedule_id=request.schedule_id,
            occurrence_key=request.occurrence_key,
            task_id=request.task_id,
            result=observed_status,
        )
        return CheckScheduledTaskResult.model_validate({"status": observed_status})


def _matches_fixed_occurrence_task(
    task: TaskRecord, schedule: ScheduleRecord, template: ScheduleTaskTemplate
) -> bool:
    artifact = task.input_manifest.get("artifact")
    if not isinstance(artifact, dict):
        return False
    expected_approver = (
        str(template.approver_principal_id) if template.approver_principal_id is not None else None
    )
    expected_escalation = (
        str(template.escalation_principal_id)
        if template.escalation_principal_id is not None
        else None
    )
    return (
        task.tenant_id == schedule.tenant_id
        and task.organization_id == schedule.organization_id
        and task.workspace_id == schedule.workspace_id
        and task.requester_principal_id == schedule.service_principal_id
        and task.employee_release_id == schedule.employee_release_id
        and task.goal == template.goal.strip()
        and task.risk_level == template.risk_level
        and artifact.get("id") == str(template.artifact_id)
        and artifact.get("version") == template.artifact_version
        and artifact.get("expected_checksum") == template.expected_checksum
        and task.input_manifest.get("require_approval") is template.require_approval
        and task.input_manifest.get("approver_principal_id") == expected_approver
        and task.input_manifest.get("escalation_principal_id") == expected_escalation
    )
