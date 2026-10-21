"""Original native Schedule/Task link; no current execution permission is inferred."""

from gridcrew_application import InvalidMutation
from gridcrew_contracts.formal_schedules import (
    FormalScheduleOccurrenceOrigin,
    occurrence_identity,
    occurrence_task_request,
)
from gridcrew_contracts.formal_tasks import FormalTaskBindingDocument, formal_task_identity
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.formal_schedule_models import (
    FormalScheduleOccurrenceSource,
    FormalScheduleRevisionBinding,
)
from gridcrew_persistence.formal_schedule_sources import read_formal_schedule_revision
from gridcrew_persistence.models import ScheduleOccurrence, Task


async def read_formal_schedule_occurrence(
    session: AsyncSession, task: Task, binding: FormalTaskBindingDocument
) -> FormalScheduleOccurrenceOrigin:
    row = await session.get(FormalScheduleOccurrenceSource, (task.tenant_id, task.id))
    if row is None:
        raise InvalidMutation("Scheduled Task has no original native occurrence source")
    try:
        origin = FormalScheduleOccurrenceOrigin.model_validate(row.origin)
    except ValueError:
        raise InvalidMutation("Scheduled Task original native source is invalid") from None
    revision = await read_formal_schedule_revision(
        session, task.tenant_id, row.schedule_id, row.revision
    )
    pin = await session.get(
        FormalScheduleRevisionBinding, (task.tenant_id, row.schedule_id, row.revision)
    )
    occurrence = await session.scalar(
        select(ScheduleOccurrence).where(
            ScheduleOccurrence.tenant_id == task.tenant_id,
            ScheduleOccurrence.schedule_id == row.schedule_id,
            ScheduleOccurrence.occurrence_key == row.occurrence_key,
        )
    )
    business_key, raw_key = occurrence_identity(task.tenant_id, row.schedule_id, row.occurrence_key)
    if (
        pin is None
        or occurrence is None
        or row.checksum != payload_checksum(row.origin)
        or row.revision_checksum != pin.checksum
        or (row.tenant_id, row.schedule_id, row.revision, row.occurrence_key)
        != (origin.tenant_id, origin.schedule_id, origin.revision, origin.occurrence_key)
        or (
            occurrence.task_id,
            occurrence.scheduled_at,
            occurrence.trigger_kind,
            occurrence.workflow_id,
            occurrence.run_id,
            occurrence.created_at,
        )
        != (
            task.id,
            origin.scheduled_at,
            origin.trigger_kind,
            origin.workflow_id,
            origin.run_id,
            task.created_at,
        )
        or row.created_at != task.created_at
        or binding.employee_version < revision.employee_version
        or task.business_key != business_key
        or task.id != formal_task_identity(task.tenant_id, revision.service_principal_id, raw_key)
        or binding.request != occurrence_task_request(revision, origin)
        or (
            binding.scope,
            binding.employee_id,
            binding.execution_principal_id,
            binding.owner_principal_id,
            binding.requested_by,
            binding.release_version,
            binding.dependency_checksum,
            binding.publication_id,
            binding.activation_event_id,
            binding.activation_operation_id,
        )
        != (
            revision.scope,
            revision.employee_id,
            revision.execution_principal_id,
            revision.owner_principal_id,
            revision.service_principal_id,
            revision.release_version,
            revision.dependency_checksum,
            revision.publication_id,
            revision.activation_event_id,
            revision.activation_operation_id,
        )
    ):
        raise InvalidMutation(
            "Scheduled Task differs from its exact original native revision source"
        )
    return origin
