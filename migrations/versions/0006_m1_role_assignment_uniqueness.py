"""Reject duplicate role grants for the same effective scope.

Revision ID: 0006_role_assignment_unique
Revises: 0005_m1_assignment_versions
Create Date: 2026-09-21
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0006_role_assignment_unique"
down_revision: str | None = "0005_m1_assignment_versions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE role_assignments "
        "ADD CONSTRAINT uq_role_assignments_effective_scope "
        "UNIQUE NULLS NOT DISTINCT "
        "(tenant_id, principal_id, role_id, scope_type, organization_id, workspace_id)"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE role_assignments DROP CONSTRAINT uq_role_assignments_effective_scope")
