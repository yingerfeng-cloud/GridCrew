"""Keep native Worker build evidence separate from EmployeeRelease build identity.

Revision ID: 0015_m2_worker_builds
Revises: 0014_m2_continued_runs
Create Date: 2026-09-28
"""

from collections.abc import Sequence
from typing import Any

from alembic import context, op

revision: str = "0015_m2_worker_builds"
down_revision: str | None = "0014_m2_continued_runs"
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
        CREATE TABLE workflow_worker_build_observations (
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            task_id uuid NOT NULL,
            run_id varchar(64) NOT NULL REFERENCES workflow_execution_runs(run_id),
            event_id bigint NOT NULL,
            build_id varchar(256) NOT NULL,
            observed_at timestamptz NOT NULL,
            PRIMARY KEY (tenant_id, task_id, run_id, event_id),
            CONSTRAINT fk_worker_build_observations_task
                FOREIGN KEY (tenant_id, task_id) REFERENCES tasks(tenant_id, id),
            CONSTRAINT ck_worker_build_observations_event CHECK (event_id > 0),
            CONSTRAINT ck_worker_build_observations_build CHECK (length(build_id) > 0)
        );
        CREATE TRIGGER trg_worker_build_observations_immutable
            BEFORE UPDATE OR DELETE ON workflow_worker_build_observations
            FOR EACH ROW EXECUTE FUNCTION gridcrew_reject_immutable_row();
        """
    )


def downgrade() -> None:
    # An empty development schema may roll back. Never discard actual build proof.
    _execute_script(
        """
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM workflow_worker_build_observations) THEN
                RAISE EXCEPTION 'cannot downgrade with preserved Worker build evidence';
            END IF;
        END $$;
        DROP TABLE workflow_worker_build_observations;
        """
    )
