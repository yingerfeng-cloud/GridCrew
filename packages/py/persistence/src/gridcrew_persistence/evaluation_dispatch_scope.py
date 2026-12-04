"""Optional transport selection over original immutable case assignments, never a permit."""

from dataclasses import dataclass
from uuid import UUID

from gridcrew_application.dispatch import EVALUATION_DISPATCH_POLICY
from sqlalchemy import and_, select
from sqlalchemy.sql.elements import ColumnElement, SQLColumnExpression

from gridcrew_persistence.evaluation_run_models import EvaluationCaseTask
from gridcrew_persistence.models import TaskCommand, TemporalDispatchRecord
from gridcrew_persistence.sandbox_dispatch_scope import SandboxDispatchScope


@dataclass(frozen=True, slots=True)
class EvaluationDispatchScope:
    tenant_id: UUID
    run_id: UUID

    def __post_init__(self) -> None:
        if any(
            not isinstance(value, UUID) or value.int == 0 for value in (self.tenant_id, self.run_id)
        ):
            raise ValueError("Evaluation dispatch requires two concrete non-nil identities")

    @property
    def maximum_in_flight(self) -> int:
        # This is an actual scoped reservation limit, independent of batch_size.
        return EVALUATION_DISPATCH_POLICY.maximum_in_flight

    def tasks(
        self, tenant: SQLColumnExpression[UUID], task: SQLColumnExpression[UUID]
    ) -> ColumnElement[bool]:
        return and_(
            tenant == self.tenant_id,
            task.in_(
                select(EvaluationCaseTask.task_id).where(
                    EvaluationCaseTask.tenant_id == self.tenant_id,
                    EvaluationCaseTask.run_id == self.run_id,
                )
            ),
        )

    def root(
        self, tenant: SQLColumnExpression[UUID], run: SQLColumnExpression[UUID]
    ) -> ColumnElement[bool]:
        return and_(tenant == self.tenant_id, run == self.run_id)

    def commands(self) -> ColumnElement[bool]:
        # Approval Update target_id is an approval ID, not its owning Task ID.
        return and_(
            TemporalDispatchRecord.tenant_id == self.tenant_id,
            TemporalDispatchRecord.command_id.in_(
                select(TaskCommand.command_id).where(
                    self.tasks(TaskCommand.tenant_id, TaskCommand.task_id)
                )
            ),
        )


type DispatchScope = EvaluationDispatchScope | SandboxDispatchScope
