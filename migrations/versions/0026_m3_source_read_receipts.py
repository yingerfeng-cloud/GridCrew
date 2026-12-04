"""Immutable source-read metadata; no content, task state or evaluation verdict."""

from typing import Any

from alembic import context, op

revision = "0026_m3_source_read_receipts"
down_revision = "0025_m3_budget_task_binding"
branch_labels = None
depends_on = None

DDL = """
CREATE TABLE connector_source_reads (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL,
    actor_id UUID NOT NULL,
    connector_id UUID NOT NULL,
    connector_version INTEGER NOT NULL,
    environment_id UUID NOT NULL,
    environment_version INTEGER NOT NULL,
    operation_key VARCHAR(256) NOT NULL,
    request_checksum VARCHAR(64) NOT NULL,
    response_checksum VARCHAR(64) NOT NULL,
    observed_at TIMESTAMPTZ NOT NULL,
    snapshot JSONB NOT NULL,
    CONSTRAINT uq_source_read_operation UNIQUE (tenant_id, actor_id, operation_key),
    CONSTRAINT fk_source_read_actor FOREIGN KEY (tenant_id, actor_id)
        REFERENCES tenant_memberships (tenant_id, principal_id),
    CONSTRAINT fk_source_read_connector FOREIGN KEY (tenant_id, connector_id, connector_version)
        REFERENCES connector_versions (tenant_id, object_id, version),
    CONSTRAINT fk_source_read_environment FOREIGN KEY
        (tenant_id, environment_id, environment_version)
        REFERENCES connector_environment_bindings (tenant_id, object_id, version),
    CONSTRAINT ck_source_read_checksums CHECK (request_checksum ~ '^[0-9a-f]{64}$'
        AND response_checksum ~ '^[0-9a-f]{64}$'),
    CONSTRAINT ck_source_read_key CHECK (operation_key ~ '^[a-zA-Z0-9_.:-]+$'),
    CONSTRAINT ck_source_read_snapshot CHECK (jsonb_typeof(snapshot) = 'object'
        AND octet_length(snapshot::text) <= 8192 AND NOT (snapshot ? 'content_base64'))
);
CREATE INDEX ix_source_read_recent ON connector_source_reads
    (tenant_id, actor_id, environment_id, observed_at, id);
CREATE FUNCTION gridcrew_source_read_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'source observation is immutable' USING ERRCODE = '23514';
    END IF;
    IF (NEW.snapshot->>'id') IS DISTINCT FROM NEW.id::text
        OR (NEW.snapshot->>'tenant_id') IS DISTINCT FROM NEW.tenant_id::text
        OR (NEW.snapshot->>'actor_id') IS DISTINCT FROM NEW.actor_id::text
        OR (NEW.snapshot->>'operation_key') IS DISTINCT FROM NEW.operation_key
        OR (NEW.snapshot->>'request_checksum') IS DISTINCT FROM NEW.request_checksum
        OR (NEW.snapshot->>'response_checksum') IS DISTINCT FROM NEW.response_checksum
        OR (NEW.snapshot->>'observed_at')::timestamptz IS DISTINCT FROM NEW.observed_at
        OR (NEW.snapshot->>'purpose') IS DISTINCT FROM 'registry_diagnostic'
        OR NEW.snapshot - ARRAY['id','tenant_id','actor_id','purpose','operation_key',
            'connector','environment','input','request_checksum','response_checksum',
            'receipt_id','service_version','media_type','size_bytes','data_time','observed_at']
            <> '{}'::jsonb
        OR NOT EXISTS (
            SELECT 1 FROM connector_environment_bindings e JOIN connector_versions c
                ON c.tenant_id = e.tenant_id AND c.object_id = e.connector_id
                AND c.version = e.connector_version
            WHERE e.tenant_id = NEW.tenant_id AND e.object_id = NEW.environment_id
                AND e.version = NEW.environment_version AND e.connector_id = NEW.connector_id
                AND e.connector_version = NEW.connector_version
                AND NEW.snapshot->'environment'->>'object_id' = e.object_id::text
                AND NEW.snapshot->'environment'->>'version' = e.version::text
                AND NEW.snapshot->'environment'->>'checksum' = e.checksum
                AND NEW.snapshot->'environment'->>'kind' = 'connector_environment'
                AND NEW.snapshot->'environment'->'scope' = e.snapshot->'scope'
                AND NEW.snapshot->'connector'->>'object_id' = c.object_id::text
                AND NEW.snapshot->'connector'->>'version' = c.version::text
                AND NEW.snapshot->'connector'->>'checksum' = c.checksum
                AND NEW.snapshot->'connector'->>'kind' = 'connector'
                AND NEW.snapshot->'connector'->'scope' = c.snapshot->'scope'
        ) THEN
        RAISE EXCEPTION 'source observation identity or exact dependency mismatch'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_source_read_guard BEFORE INSERT OR UPDATE OR DELETE
    ON connector_source_reads FOR EACH ROW EXECUTE FUNCTION gridcrew_source_read_guard();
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
        IF EXISTS (SELECT 1 FROM connector_source_reads) THEN
            RAISE EXCEPTION 'source observation history prevents downgrade'
                USING ERRCODE = '23514';
        END IF;
    END $$;
    DROP TABLE connector_source_reads;
    DROP FUNCTION gridcrew_source_read_guard();
    """)
