"""Represent a native continued Run close without terminating its business Task.

Revision ID: 0014_m2_continued_runs
Revises: 0013_m2_reconcile_fairness
Create Date: 2026-09-28
"""

from collections.abc import Sequence
from typing import Any

from alembic import context, op

revision: str = "0014_m2_continued_runs"
down_revision: str | None = "0013_m2_reconcile_fairness"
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
            DROP CONSTRAINT ck_workflow_execution_runs_close_status;
        ALTER TABLE workflow_execution_runs
            ADD CONSTRAINT ck_workflow_execution_runs_close_status CHECK (
                close_status IS NULL OR close_status IN (
                    'completed', 'failed', 'timed_out', 'cancelled', 'terminated',
                    'continued_as_new'
                )
            );
        """
    )


def downgrade() -> None:
    # The old constraint itself refuses any existing continued Run. Never
    # silently rewrite/delete that execution history to permit a downgrade.
    _execute_script(
        """
        ALTER TABLE workflow_execution_runs
            DROP CONSTRAINT ck_workflow_execution_runs_close_status;
        ALTER TABLE workflow_execution_runs
            ADD CONSTRAINT ck_workflow_execution_runs_close_status CHECK (
                close_status IS NULL OR close_status IN (
                    'completed', 'failed', 'timed_out', 'cancelled', 'terminated'
                )
            );
        """
    )
