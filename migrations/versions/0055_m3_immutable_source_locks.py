"""Read immutable Evidence without requiring UPDATE for an unnecessary row lock."""

from typing import Any

from alembic import context, op

revision = "0055_m3_immutable_source_locks"
down_revision = "0054_m3_test_cost_basis"
branch_labels = None
depends_on = None

UPGRADE = r"""
CREATE OR REPLACE FUNCTION gridcrew_validate_typed_knowledge_time() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE typed boolean; source_time timestamptz; source_active boolean;
BEGIN
    SELECT snapshot->'definition'->>'kind' = 'knowledge_snapshot' INTO typed
        FROM knowledge_snapshot_versions WHERE tenant_id = NEW.tenant_id
            AND object_id = NEW.snapshot_id AND version = NEW.snapshot_version;
    IF typed IS DISTINCT FROM TRUE THEN RETURN NEW; END IF;
    IF NEW.artifact_id IS NOT NULL THEN
        SELECT v.created_at, a.status = 'active' INTO source_time, source_active
            FROM artifact_versions v JOIN artifacts a
                ON a.tenant_id = v.tenant_id AND a.id = v.artifact_id
            WHERE v.tenant_id = NEW.tenant_id AND v.artifact_id = NEW.artifact_id
                AND v.version = NEW.artifact_version FOR SHARE;
    ELSE
        SELECT coalesce(data_time, created_at), verification_status = 'verified'
            INTO source_time, source_active FROM evidence
            WHERE tenant_id = NEW.tenant_id AND id = NEW.evidence_id;
    END IF;
    IF source_active IS DISTINCT FROM TRUE OR source_time IS DISTINCT FROM NEW.data_time
    THEN
        RAISE EXCEPTION 'typed knowledge source time or status mismatch'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END $$;
"""

DOWNGRADE = UPGRADE.replace("AND id = NEW.evidence_id;", "AND id = NEW.evidence_id FOR SHARE;")


def _execute(sql: str) -> None:
    if context.is_offline_mode():
        op.execute(sql)
    else:
        connection: Any = op.get_bind().connection
        connection.run_async(lambda conn: conn.execute(sql))


def upgrade() -> None:
    _execute(UPGRADE)


def downgrade() -> None:
    _execute(DOWNGRADE)
