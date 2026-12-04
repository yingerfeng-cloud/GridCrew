"""Persist authorization scope on audit events.

Revision ID: 0007_audit_event_scope
Revises: 0006_role_assignment_unique
Create Date: 2026-09-21
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0007_audit_event_scope"
down_revision: str | None = "0006_role_assignment_unique"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE audit_events
            ADD COLUMN organization_id uuid,
            ADD COLUMN workspace_id uuid,
            ADD CONSTRAINT fk_audit_events_organization
                FOREIGN KEY (tenant_id, organization_id)
                REFERENCES organizations (tenant_id, id),
            ADD CONSTRAINT fk_audit_events_workspace
                FOREIGN KEY (tenant_id, workspace_id)
                REFERENCES workspaces (tenant_id, id)
        """
    )
    op.execute(
        "CREATE INDEX ix_audit_events_organization_occurred "
        "ON audit_events (tenant_id, organization_id, occurred_at)"
    )
    op.execute(
        "CREATE INDEX ix_audit_events_workspace_occurred "
        "ON audit_events (tenant_id, workspace_id, occurred_at)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX ix_audit_events_workspace_occurred")
    op.execute("DROP INDEX ix_audit_events_organization_occurred")
    op.execute(
        """
        ALTER TABLE audit_events
            DROP CONSTRAINT fk_audit_events_workspace,
            DROP CONSTRAINT fk_audit_events_organization,
            DROP COLUMN workspace_id,
            DROP COLUMN organization_id
        """
    )
