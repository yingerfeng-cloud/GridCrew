"""Immutable registration authoring inputs; no mutable progress or scheduling state."""

from typing import Any

from alembic import context, op

revision = "0028_m3_source_intent"
down_revision = "0027_m3_source_registration"
branch_labels = None
depends_on = None

DDL = """
CREATE TABLE connector_source_intents (
    id UUID PRIMARY KEY, tenant_id UUID NOT NULL, actor_id UUID NOT NULL,
    source_read_id UUID NOT NULL, organization_id UUID NOT NULL, workspace_id UUID NOT NULL,
    operation_key VARCHAR(119) NOT NULL, business_key VARCHAR(128) NOT NULL,
    title VARCHAR(512) NOT NULL, created_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT uq_source_intent_operation UNIQUE (tenant_id,actor_id,operation_key),
    CONSTRAINT fk_source_intent_actor FOREIGN KEY (tenant_id,actor_id)
        REFERENCES tenant_memberships (tenant_id,principal_id),
    CONSTRAINT fk_source_intent_read FOREIGN KEY (tenant_id,source_read_id)
        REFERENCES connector_source_reads (tenant_id,id),
    CONSTRAINT fk_source_intent_workspace FOREIGN KEY (tenant_id,organization_id,workspace_id)
        REFERENCES workspaces (tenant_id,organization_id,id),
    CONSTRAINT ck_source_intent_inputs CHECK (operation_key ~ '^[a-zA-Z0-9_.:-]+$'
        AND length(business_key) > 0 AND business_key = btrim(business_key)
        AND length(title) > 0 AND title = btrim(title))
);
CREATE INDEX ix_source_intent_recent ON connector_source_intents (tenant_id,actor_id,created_at,id);
CREATE FUNCTION gridcrew_source_intent_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'source registration intent is immutable' USING ERRCODE='23514';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM connector_source_reads r JOIN workspaces w ON w.tenant_id=r.tenant_id
        WHERE r.tenant_id=NEW.tenant_id AND r.id=NEW.source_read_id AND r.actor_id=NEW.actor_id
            AND w.id=NEW.workspace_id AND w.organization_id=NEW.organization_id
            AND w.status='active'
            AND (r.snapshot->'environment'->'scope'->>'organization_id' IS NULL
                OR r.snapshot->'environment'->'scope'->>'organization_id'=NEW.organization_id::text)
            AND (r.snapshot->'environment'->'scope'->>'workspace_id' IS NULL
                OR r.snapshot->'environment'->'scope'->>'workspace_id'=NEW.workspace_id::text)
    ) THEN
        RAISE EXCEPTION 'source registration intent scope or source actor mismatch'
            USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_source_intent_guard BEFORE INSERT OR UPDATE OR DELETE
    ON connector_source_intents FOR EACH ROW EXECUTE FUNCTION gridcrew_source_intent_guard();
"""


def _execute(sql: str) -> None:
    if context.is_offline_mode():
        op.execute(sql)
    else:
        connection: Any = op.get_bind().connection
        connection.run_async(lambda conn: conn.execute(sql))


def upgrade() -> None:
    _execute(DDL)


def downgrade() -> None:
    _execute("""
    DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM connector_source_intents) THEN
            RAISE EXCEPTION 'source intent history prevents downgrade' USING ERRCODE='23514';
        END IF;
    END $$;
    DROP TABLE connector_source_intents;
    DROP FUNCTION gridcrew_source_intent_guard();
    """)
