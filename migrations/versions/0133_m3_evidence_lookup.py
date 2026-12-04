"""Index the two original evidence references used by model and tool verification."""

from alembic import op

revision = "0133_m3_evidence_lookup"
down_revision = "0132_m3_capture_retest"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Hash indexes keep equality lookups bounded even for non-M3 text evidence.
    op.execute("""
        CREATE INDEX ix_evidence_task_reference ON evidence
        USING hash ((verification_details ->> 'task_id'))
        WHERE (verification_details ->> 'task_id') IS NOT NULL
    """)
    op.execute("""
        CREATE INDEX ix_evidence_call_reference ON evidence
        USING hash ((verification_details ->> 'call_id'))
        WHERE (verification_details ->> 'call_id') IS NOT NULL
    """)


def downgrade() -> None:
    op.drop_index("ix_evidence_call_reference", table_name="evidence")
    op.drop_index("ix_evidence_task_reference", table_name="evidence")
