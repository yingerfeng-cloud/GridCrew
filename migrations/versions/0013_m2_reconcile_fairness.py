"""Persist fair close-reconciliation attempts without changing execution authority.

Revision ID: 0013_m2_reconcile_fairness
Revises: 0012_m2_schedules_execution
Create Date: 2026-09-27
"""

from collections.abc import Sequence
from typing import Any

from alembic import context, op

revision: str = "0013_m2_reconcile_fairness"
down_revision: str | None = "0012_m2_schedules_execution"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _execute_script(script: str) -> None:
    if context.is_offline_mode():
        op.execute(script)
        return
    adapted_connection: Any = op.get_bind().connection
    adapted_connection.run_async(lambda connection: connection.execute(script))


def upgrade() -> None:
    _execute_script(
        """
        ALTER TABLE workflow_execution_runs
            ADD COLUMN last_reconcile_attempt_at timestamptz;
        CREATE INDEX ix_workflow_execution_runs_reconcile_fairness
            ON workflow_execution_runs
            (last_reconcile_attempt_at NULLS FIRST, started_at)
            WHERE close_status IS NULL;
        """
    )


def downgrade() -> None:
    _execute_script(
        """
        DROP INDEX ix_workflow_execution_runs_reconcile_fairness;
        ALTER TABLE workflow_execution_runs
            DROP COLUMN last_reconcile_attempt_at;
        """
    )
