"""Add explicit artifact scan state and Evidence authorization scope.

Revision ID: 0009_artifact_security_scope
Revises: 0008_projection_aggregate_type
Create Date: 2026-09-21
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0009_artifact_security_scope"
down_revision: str | None = "0008_projection_aggregate_type"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE artifact_versions
            ADD COLUMN scan_status varchar(32) NOT NULL DEFAULT 'not_scanned',
            ADD CONSTRAINT ck_artifact_versions_scan_status CHECK (
                scan_status IN ('not_scanned', 'clean', 'blocked', 'failed')
            )
        """
    )
    op.execute(
        """
        ALTER TABLE evidence
            ADD COLUMN organization_id uuid,
            ADD COLUMN workspace_id uuid,
            ADD CONSTRAINT fk_evidence_organization
                FOREIGN KEY (tenant_id, organization_id)
                REFERENCES organizations (tenant_id, id),
            ADD CONSTRAINT fk_evidence_workspace
                FOREIGN KEY (tenant_id, workspace_id)
                REFERENCES workspaces (tenant_id, id),
            ADD CONSTRAINT ck_evidence_scope CHECK (
                (workspace_id IS NULL AND organization_id IS NULL)
                OR workspace_id IS NOT NULL
            )
        """
    )
    op.execute(
        "CREATE INDEX ix_evidence_organization_created "
        "ON evidence (tenant_id, organization_id, created_at)"
    )
    op.execute(
        "CREATE INDEX ix_evidence_workspace_created "
        "ON evidence (tenant_id, workspace_id, created_at)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX ix_evidence_workspace_created")
    op.execute("DROP INDEX ix_evidence_organization_created")
    op.execute(
        """
        ALTER TABLE evidence
            DROP CONSTRAINT ck_evidence_scope,
            DROP CONSTRAINT fk_evidence_workspace,
            DROP CONSTRAINT fk_evidence_organization,
            DROP COLUMN workspace_id,
            DROP COLUMN organization_id
        """
    )
    op.execute(
        """
        ALTER TABLE artifact_versions
            DROP CONSTRAINT ck_artifact_versions_scan_status,
            DROP COLUMN scan_status
        """
    )
