"""Add optimistic versions to mutable M1 assignments.

Revision ID: 0005_m1_assignment_versions
Revises: 0004_m1_artifacts_events
Create Date: 2026-09-21
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0005_m1_assignment_versions"
down_revision: str | None = "0004_m1_artifacts_events"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    for table_name in (
        "organization_memberships",
        "workspace_memberships",
        "role_assignments",
    ):
        op.execute(f"ALTER TABLE {table_name} ADD COLUMN version integer NOT NULL DEFAULT 1")
        op.execute(
            f"ALTER TABLE {table_name} ADD CONSTRAINT ck_{table_name}_version CHECK (version >= 1)"
        )


def downgrade() -> None:
    for table_name in (
        "role_assignments",
        "workspace_memberships",
        "organization_memberships",
    ):
        op.execute(f"ALTER TABLE {table_name} DROP CONSTRAINT ck_{table_name}_version")
        op.execute(f"ALTER TABLE {table_name} DROP COLUMN version")
