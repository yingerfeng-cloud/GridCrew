"""Protect the original model preparation without changing legacy M2 operations."""

from typing import Any

from alembic import context, op

revision = "0034_m3_model_preparation"
down_revision = "0033_m3_agent_decision_evidence"
branch_labels = None
depends_on = None

DDL = """
CREATE FUNCTION gridcrew_model_preparation_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.operation_type='model_call'
        AND OLD.external_receipt->>'profile'='gridcrew.model.preparation.v1'
    THEN
        IF TG_OP='DELETE' THEN
            RAISE EXCEPTION 'model preparation is immutable' USING ERRCODE='23514';
        END IF;
        IF (NEW.tenant_id,NEW.operation_id,NEW.task_id,NEW.operation_type,NEW.target_type,
            NEW.target_id,NEW.request_hash,NEW.first_run_id,NEW.external_receipt,NEW.result_digest)
            IS DISTINCT FROM
            (OLD.tenant_id,OLD.operation_id,OLD.task_id,OLD.operation_type,OLD.target_type,
            OLD.target_id,OLD.request_hash,OLD.first_run_id,OLD.external_receipt,OLD.result_digest)
        THEN
            RAISE EXCEPTION 'model preparation is immutable' USING ERRCODE='23514';
        END IF;
    END IF;
    IF TG_OP='DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_model_preparation_guard BEFORE UPDATE OR DELETE ON activity_operations
    FOR EACH ROW EXECUTE FUNCTION gridcrew_model_preparation_guard();

CREATE FUNCTION gridcrew_model_preparation_graph() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE d jsonb; pin jsonb;
BEGIN
    d := NEW.external_receipt;
    IF d->>'profile' IS DISTINCT FROM 'gridcrew.model.preparation.v1' THEN RETURN NEW; END IF;
    IF NEW.operation_type IS DISTINCT FROM 'model_call'
        OR NEW.target_type IS DISTINCT FROM 'employee_release'
        OR d->>'tenant_id' IS DISTINCT FROM NEW.tenant_id::text
        OR d->>'task_id' IS DISTINCT FROM NEW.task_id::text
        OR d->>'operation_id' IS DISTINCT FROM NEW.operation_id::text
        OR d->>'request_hash' IS DISTINCT FROM NEW.request_hash
        OR NEW.result_digest IS NULL OR NEW.result_digest !~ '^[0-9a-f]{64}$'
        OR jsonb_typeof(d->'quote_pins') IS DISTINCT FROM 'array'
        OR jsonb_array_length(d->'quote_pins') IS DISTINCT FROM 2
        OR jsonb_typeof(d->'counter_profiles') IS DISTINCT FROM 'array'
        OR jsonb_array_length(d->'counter_profiles') IS DISTINCT FROM 2
        OR jsonb_typeof(d->'count_checksums') IS DISTINCT FROM 'array'
        OR jsonb_array_length(d->'count_checksums') IS DISTINCT FROM 2
        OR d->>'messages_checksum' IS NULL
        OR d->>'messages_checksum' !~ '^[0-9a-f]{64}$'
        OR octet_length(d::text)>8192
    THEN
        RAISE EXCEPTION 'invalid model preparation shape' USING ERRCODE='23514';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM model_budget_reservations r
        JOIN tasks t ON (t.tenant_id,t.id)=(NEW.tenant_id,NEW.task_id)
        WHERE r.tenant_id=NEW.tenant_id AND r.operation_id=NEW.operation_id
            AND r.id=(d->>'reservation_id')::uuid
            AND r.request_hash=NEW.request_hash AND r.amount=(d->>'amount_cny')::numeric
            AND r.amount>0 AND r.amount<=1 AND t.employee_release_id=NEW.target_id
    ) THEN
        RAISE EXCEPTION 'model preparation differs from actual funds' USING ERRCODE='23514';
    END IF;
    FOR pin IN SELECT value FROM jsonb_array_elements(d->'quote_pins') LOOP
        IF NOT EXISTS (
            SELECT 1 FROM evidence a JOIN evidence p ON p.tenant_id=a.tenant_id
            WHERE a.tenant_id=NEW.tenant_id
                AND a.id=(pin->>'access_evidence_id')::uuid
                AND p.id=(pin->>'price_evidence_id')::uuid
                AND a.checksum=pin->>'access_evidence_checksum'
                AND p.checksum=pin->>'price_evidence_checksum'
                AND a.source_kind='model_account_access_v1'
                AND p.source_kind='model_account_price_v1'
                AND a.verification_status='verified' AND p.verification_status='verified'
                AND a.verification_details->'target'=pin->'target'
                AND p.verification_details->'target'=pin->'target'
                AND p.verification_details->>'access_evidence_checksum'=a.checksum
        ) THEN
            RAISE EXCEPTION 'model preparation differs from original quote Evidence'
                USING ERRCODE='23514';
        END IF;
    END LOOP;
    RETURN NEW;
END $$;
CREATE CONSTRAINT TRIGGER trg_model_preparation_graph
    AFTER INSERT OR UPDATE ON activity_operations DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION gridcrew_model_preparation_graph();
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
        IF EXISTS (SELECT 1 FROM activity_operations
            WHERE external_receipt->>'profile'='gridcrew.model.preparation.v1') THEN
            RAISE EXCEPTION 'model preparation history prevents downgrade' USING ERRCODE='23514';
        END IF;
    END $$;
    DROP TRIGGER trg_model_preparation_graph ON activity_operations;
    DROP TRIGGER trg_model_preparation_guard ON activity_operations;
    DROP FUNCTION gridcrew_model_preparation_graph();
    DROP FUNCTION gridcrew_model_preparation_guard();
    """)
