"""Append-only exact send target snapshots; historical unbound attempts stay untrusted."""

from typing import Any

from alembic import context, op

revision = "0031_m3_model_send_bindings"
down_revision = "0030_m3_evaluation_suites"
branch_labels = None
depends_on = None

DDL = """
CREATE TABLE model_call_send_bindings (
    tenant_id UUID NOT NULL,
    call_id UUID NOT NULL,
    attempt_number INTEGER NOT NULL,
    snapshot JSONB NOT NULL,
    checksum VARCHAR(64) NOT NULL,
    PRIMARY KEY (tenant_id,call_id,attempt_number),
    CONSTRAINT fk_model_send_binding_attempt FOREIGN KEY (tenant_id,call_id,attempt_number)
        REFERENCES model_call_attempts (tenant_id,call_id,number),
    CONSTRAINT ck_model_send_binding_checksum CHECK (checksum ~ '^[0-9a-f]{64}$'),
    CONSTRAINT ck_model_send_binding_snapshot CHECK (
        jsonb_typeof(snapshot)='object' AND octet_length(snapshot::text)<=8192)
);
CREATE FUNCTION gridcrew_model_send_binding_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'model send binding is append only' USING ERRCODE='23514';
END $$;
CREATE TRIGGER trg_model_send_binding_guard BEFORE UPDATE OR DELETE ON model_call_send_bindings
    FOR EACH ROW EXECUTE FUNCTION gridcrew_model_send_binding_guard();

CREATE FUNCTION gridcrew_model_send_binding_graph() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM model_call_send_bindings b
        JOIN model_call_attempts a ON (a.tenant_id,a.call_id,a.number) =
            (b.tenant_id,b.call_id,b.attempt_number)
        JOIN model_calls c ON (c.tenant_id,c.id)=(a.tenant_id,a.call_id)
        WHERE (b.snapshot->>'profile') IS DISTINCT FROM 'gridcrew.model.send.v1'
           OR (b.snapshot->>'tenant_id') IS DISTINCT FROM b.tenant_id::text
           OR (b.snapshot->>'call_id') IS DISTINCT FROM b.call_id::text
           OR (b.snapshot->>'attempt')::integer IS DISTINCT FROM a.number
           OR (b.snapshot->>'fence')::integer IS DISTINCT FROM a.fence
           OR (b.snapshot->>'request_hash') IS DISTINCT FROM c.request_hash
           OR (b.snapshot->'target'->>'target_key') IS DISTINCT FROM a.target_key
           OR (b.snapshot->>'sent_at')::timestamptz IS DISTINCT FROM a.sent_at
           OR a.sent_at IS NULL OR a.state NOT IN ('sending','unknown','received')
    ) THEN
        RAISE EXCEPTION 'model send binding differs from actual attempt' USING ERRCODE='23514';
    END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER trg_model_send_binding_graph
    AFTER INSERT ON model_call_send_bindings DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION gridcrew_model_send_binding_graph();
CREATE CONSTRAINT TRIGGER trg_model_attempt_send_binding_graph
    AFTER UPDATE ON model_call_attempts DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION gridcrew_model_send_binding_graph();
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
        IF EXISTS (SELECT 1 FROM model_call_send_bindings) THEN
            RAISE EXCEPTION 'model send history prevents downgrade' USING ERRCODE='23514';
        END IF;
    END $$;
    DROP TRIGGER trg_model_attempt_send_binding_graph ON model_call_attempts;
    DROP TABLE model_call_send_bindings;
    DROP FUNCTION gridcrew_model_send_binding_graph();
    DROP FUNCTION gridcrew_model_send_binding_guard();
    """)
