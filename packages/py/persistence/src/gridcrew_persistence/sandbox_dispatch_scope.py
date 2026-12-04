"""Transport selection over immutable sandbox provenance; this grants no permission."""

from dataclasses import dataclass
from uuid import UUID

from gridcrew_application.dispatch import EVALUATION_DISPATCH_POLICY
from sqlalchemy import and_, false, select
from sqlalchemy.sql.elements import ColumnElement, SQLColumnExpression

from gridcrew_persistence.models import TaskCommand, TemporalDispatchRecord
from gridcrew_persistence.sandbox_task_models import SandboxTaskBinding


@dataclass(frozen=True, slots=True)
class SandboxDispatchScope:
    tenant_id: UUID
    task_id: UUID | None = None

    def __post_init__(self) -> None:
        values = (self.tenant_id,) if self.task_id is None else (self.tenant_id, self.task_id)
        if any(not isinstance(value, UUID) or value.int == 0 for value in values):
            raise ValueError("Sandbox dispatch requires concrete non-nil identities")

    @property
    def maximum_in_flight(self) -> int:
        return EVALUATION_DISPATCH_POLICY.maximum_in_flight

    def tasks(
        self, tenant: SQLColumnExpression[UUID], task: SQLColumnExpression[UUID]
    ) -> ColumnElement[bool]:
        bindings = select(SandboxTaskBinding.task_id).where(
            SandboxTaskBinding.tenant_id == self.tenant_id
        )
        if self.task_id is not None:
            bindings = bindings.where(SandboxTaskBinding.task_id == self.task_id)
        return and_(tenant == self.tenant_id, task.in_(bindings))

    def root(
        self, tenant: SQLColumnExpression[UUID], run: SQLColumnExpression[UUID]
    ) -> ColumnElement[bool]:
        # Sandbox Tasks have no EvaluationRun and must never claim evaluation roots.
        return false()

    def commands(self) -> ColumnElement[bool]:
        # Approval dispatch targets are Approval IDs, so follow the owning Task command.
        return and_(
            TemporalDispatchRecord.tenant_id == self.tenant_id,
            TemporalDispatchRecord.command_id.in_(
                select(TaskCommand.command_id).where(
                    self.tasks(TaskCommand.tenant_id, TaskCommand.task_id)
                )
            ),
        )
