"""Enforce the exact tenant/Task/Run identity of native build proof in PostgreSQL.

Revision ID: 0016_m2_worker_build_scope
Revises: 0015_m2_worker_builds
Create Date: 2026-09-28
"""

from collections.abc import Sequence
from typing import Any

from alembic import context, op

revision: str = "0016_m2_worker_build_scope"
down_revision: str | None = "0015_m2_worker_builds"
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
        ALTER TABLE workflow_execution_runs ADD CONSTRAINT uq_workflow_runs_scoped_run
            UNIQUE (tenant_id, task_id, run_id);
        ALTER TABLE workflow_worker_build_observations
            ADD CONSTRAINT fk_worker_build_observations_run
            FOREIGN KEY (tenant_id, task_id, run_id)
            REFERENCES workflow_execution_runs(tenant_id, task_id, run_id);
        """
    )


def downgrade() -> None:
    _execute_script(
        """
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM workflow_worker_build_observations) THEN
                RAISE EXCEPTION 'cannot weaken preserved Worker build evidence scope';
            END IF;
        END $$;
        ALTER TABLE workflow_worker_build_observations
            DROP CONSTRAINT fk_worker_build_observations_run;
        ALTER TABLE workflow_execution_runs DROP CONSTRAINT uq_workflow_runs_scoped_run;
        """
    )
