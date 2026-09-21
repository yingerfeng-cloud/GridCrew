"""Include aggregate type in projection checkpoint identity.

Revision ID: 0008_projection_aggregate_type
Revises: 0007_audit_event_scope
Create Date: 2026-09-21
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0008_projection_aggregate_type"
down_revision: str | None = "0007_audit_event_scope"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE projection_checkpoints "
        "ADD COLUMN aggregate_type varchar(128) NOT NULL DEFAULT 'legacy'"
    )
    op.execute(
        "ALTER TABLE projection_checkpoints "
        "DROP CONSTRAINT projection_checkpoints_pkey, "
        "ADD PRIMARY KEY (tenant_id, projector_name, aggregate_type, aggregate_id)"
    )


def downgrade() -> None:
    op.execute(
        """
        DELETE FROM projection_checkpoints current
        USING projection_checkpoints duplicate
        WHERE current.tenant_id = duplicate.tenant_id
          AND current.projector_name = duplicate.projector_name
          AND current.aggregate_id = duplicate.aggregate_id
          AND (
              current.applied_version < duplicate.applied_version
              OR (
                  current.applied_version = duplicate.applied_version
                  AND current.aggregate_type > duplicate.aggregate_type
              )
          );
        """
    )
    op.execute(
        "ALTER TABLE projection_checkpoints "
        "DROP CONSTRAINT projection_checkpoints_pkey, "
        "DROP COLUMN aggregate_type, "
        "ADD PRIMARY KEY (tenant_id, projector_name, aggregate_id)"
    )
