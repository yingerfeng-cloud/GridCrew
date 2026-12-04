"""Bind a new governed send to its captured input Evidence; legacy rows retain their provenance."""

from typing import Any

from alembic import context, op

revision = "0032_m3_model_input_evidence"
down_revision = "0031_m3_model_send_bindings"
branch_labels = None
depends_on = None

DDL = """
ALTER TABLE model_call_send_bindings
    ADD COLUMN input_evidence_id UUID,
    ADD COLUMN input_evidence_checksum VARCHAR(64),
    ADD COLUMN input_payload_checksum VARCHAR(64),
    ADD CONSTRAINT fk_model_send_input_evidence FOREIGN KEY (tenant_id,input_evidence_id)
        REFERENCES evidence (tenant_id,id),
    ADD CONSTRAINT ck_model_send_input_evidence CHECK (
        (input_evidence_id IS NULL AND input_evidence_checksum IS NULL
            AND input_payload_checksum IS NULL)
        OR (input_evidence_id IS NOT NULL AND input_evidence_checksum IS NOT NULL
            AND input_payload_checksum IS NOT NULL
            AND input_evidence_checksum ~ '^[0-9a-f]{64}$'
            AND input_payload_checksum ~ '^[0-9a-f]{64}$'));

CREATE FUNCTION gridcrew_model_input_binding_graph() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM model_call_send_bindings b
        JOIN model_call_attempts a ON (a.tenant_id,a.call_id,a.number)=
            (b.tenant_id,b.call_id,b.attempt_number)
        JOIN model_calls c ON (c.tenant_id,c.id)=(b.tenant_id,b.call_id)
        JOIN activity_operations o ON (o.tenant_id,o.operation_id)=(c.tenant_id,c.operation_id)
        JOIN tasks t ON (t.tenant_id,t.id)=(o.tenant_id,o.task_id)
        JOIN evidence e ON (e.tenant_id,e.id)=(b.tenant_id,b.input_evidence_id)
        WHERE b.input_evidence_id IS NOT NULL AND (
            e.source_kind IS DISTINCT FROM 'model_input_envelope_v1'
            OR e.organization_id IS DISTINCT FROM t.organization_id
            OR e.workspace_id IS DISTINCT FROM t.workspace_id
            OR e.source IS DISTINCT FROM 'gridcrew.model-gateway.input.v1'
            OR e.verification_status IS DISTINCT FROM 'verified'
            OR e.schema_version IS DISTINCT FROM 1
            OR e.checksum IS DISTINCT FROM b.input_evidence_checksum
            OR e.request_id IS DISTINCT FROM e.id::text
            OR (e.verification_details->>'profile')
                IS DISTINCT FROM 'gridcrew.model.input-envelope.v1'
            OR (e.verification_details->>'tenant_id') IS DISTINCT FROM b.tenant_id::text
            OR (e.verification_details->>'call_id') IS DISTINCT FROM b.call_id::text
            OR (e.verification_details->>'attempt')::integer IS DISTINCT FROM a.number
            OR (e.verification_details->>'fence')::integer IS DISTINCT FROM a.fence
            OR (e.verification_details->>'request_hash') IS DISTINCT FROM c.request_hash
            OR (e.verification_details->>'payload_checksum')
                IS DISTINCT FROM b.input_payload_checksum
            OR (e.verification_details->'token_count'->>'request_hash')
                IS DISTINCT FROM c.request_hash
            OR (e.verification_details->'token_count'->'target')
                IS DISTINCT FROM (b.snapshot->'target')
            OR (e.verification_details->'token_count'->'includes_chat_framing')
                IS DISTINCT FROM 'true'::jsonb
            OR (e.verification_details->'token_count'->>'input_token_upper_bound')::integer < 1
            OR (e.verification_details->'token_count'->>'input_token_upper_bound')::integer
                > (c.request_body->>'max_input_tokens')::integer
            OR (e.verification_details->'token_count'->>'input_token_upper_bound') IS NULL
            OR (e.verification_details->>'captured_at')::timestamptz IS DISTINCT FROM e.data_time
            OR e.data_time IS NULL OR e.data_time > a.sent_at OR a.sent_at IS NULL
            OR e.data_time >= a.lease_until OR e.data_time >= c.deadline
            OR (e.verification_details->'token_count'->'target'->>'model')
                IS DISTINCT FROM e.service_or_model_version
        )
    ) THEN
        RAISE EXCEPTION 'model send differs from captured input' USING ERRCODE='23514';
    END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER trg_model_send_input_graph AFTER INSERT ON model_call_send_bindings
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
    EXECUTE FUNCTION gridcrew_model_input_binding_graph();
CREATE CONSTRAINT TRIGGER trg_model_attempt_input_graph AFTER UPDATE ON model_call_attempts
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
    EXECUTE FUNCTION gridcrew_model_input_binding_graph();
CREATE CONSTRAINT TRIGGER trg_model_input_evidence_graph AFTER UPDATE ON evidence
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
    EXECUTE FUNCTION gridcrew_model_input_binding_graph();

CREATE FUNCTION gridcrew_model_input_evidence_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.source_kind='model_input_envelope_v1' THEN
        RAISE EXCEPTION 'model input Evidence is append only' USING ERRCODE='23514';
    END IF;
    IF TG_OP='UPDATE' THEN
        IF NEW.source_kind='model_input_envelope_v1' THEN
            RAISE EXCEPTION 'model input Evidence is append only' USING ERRCODE='23514';
        END IF;
        RETURN NEW;
    END IF;
    RETURN OLD;
END $$;
CREATE TRIGGER trg_model_input_evidence_guard BEFORE UPDATE OR DELETE ON evidence
    FOR EACH ROW EXECUTE FUNCTION gridcrew_model_input_evidence_guard();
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
        IF EXISTS (SELECT 1 FROM evidence WHERE source_kind='model_input_envelope_v1') THEN
            RAISE EXCEPTION 'model input history prevents downgrade' USING ERRCODE='23514';
        END IF;
    END $$;
    DROP TRIGGER trg_model_send_input_graph ON model_call_send_bindings;
    DROP TRIGGER trg_model_attempt_input_graph ON model_call_attempts;
    DROP TRIGGER trg_model_input_evidence_graph ON evidence;
    DROP TRIGGER trg_model_input_evidence_guard ON evidence;
    DROP FUNCTION gridcrew_model_input_binding_graph();
    DROP FUNCTION gridcrew_model_input_evidence_guard();
    ALTER TABLE model_call_send_bindings DROP CONSTRAINT fk_model_send_input_evidence,
        DROP CONSTRAINT ck_model_send_input_evidence,
        DROP COLUMN input_evidence_id, DROP COLUMN input_evidence_checksum,
        DROP COLUMN input_payload_checksum;
    """)
