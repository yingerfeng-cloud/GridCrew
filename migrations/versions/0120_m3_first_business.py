"""Retain counted and account proofs, admitting only the approved N02 bootstrap."""

from importlib import import_module

revision = "0120_m3_first_business"
down_revision = "0119_m3_file_byte_locators"
branch_labels = None
depends_on = None

BASE = import_module("migrations.versions.0062_m3_estimated_decision_graph")
FUNCTION = "gridcrew_model_preparation_graph"
OLD = BASE.updated_bodies()[FUNCTION]
ACCOUNT = "a.source_kind='model_account_access_v1'"
BASIS = """(a.source_kind='model_account_access_v1' OR (
                    d->>'profile'='gridcrew.model.preparation.v2'
                    AND p.source_kind='model_public_reference_price_v1'
                    AND a.source_kind='model_first_business_authorization_v1'
                    AND a.source='gridcrew.server.m3.adr015.v1' AND a.schema_version=1
                    AND a.verification_details->>'profile'='gridcrew.m3.first-business-basis.v1'
                    AND a.verification_details->'target'->>'provider_profile'=
                        'openai_global_chat_v1'
                    AND EXISTS (
                        SELECT 1 FROM evaluation_case_tasks c JOIN evaluation_runs r
                        ON (r.tenant_id,r.id)=(c.tenant_id,c.run_id)
                        WHERE (c.tenant_id,c.task_id)=(NEW.tenant_id,NEW.task_id)
                        AND (r.organization_id,r.workspace_id)=(a.organization_id,a.workspace_id)
                        AND r.requested_by=a.actor_id AND r.id::text=a.request_id
                        AND r.release_id=NEW.target_id AND r.snapshot->>'position_key'='file_verify'
                        AND r.snapshot->>'suite_checksum'=
                            a.verification_details->'approval'->>'suite_checksum'
                        AND r.snapshot->'candidate'->>'checksum'=
                            a.verification_details->'approval'->>'candidate_checksum'
                        AND ((a.id='a9cf39c1-8479-5e45-bada-eeefe87c022b'
                            AND pin->'target'->>'target_key'='openai.global.terra61.none.v1'
                            AND c.round_number=1 AND c.case_id='file_verify-N02')
                        OR (a.id='bb8c5683-7750-5302-b53e-488311cb296d'
                            AND pin->'target'->>'target_key'='openai.global.luna6.v1')))))"""
assert OLD.count(ACCOUNT) == 1
NEW = OLD.replace(ACCOUNT, BASIS)

GUARDS = """
CREATE FUNCTION gridcrew_first_business_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'first business records are append only' USING ERRCODE='23514';
END $$;
CREATE TRIGGER trg_first_business_immutable BEFORE UPDATE OR DELETE ON evidence FOR EACH ROW
    WHEN (OLD.id IN ('a9cf39c1-8479-5e45-bada-eeefe87c022b','bb8c5683-7750-5302-b53e-488311cb296d',
                     'dba38525-5df6-5d3d-9e36-ac0ee479a5f1','e3f63572-8299-5e4f-9b11-721b0ec99cc2'))
    EXECUTE FUNCTION gridcrew_first_business_immutable();
CREATE FUNCTION gridcrew_first_business_send() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE pin_id text;
BEGIN
    SELECT pin->>'access_evidence_id' INTO pin_id FROM model_calls c JOIN activity_operations o
        ON (o.tenant_id,o.operation_id)=(c.tenant_id,c.operation_id)
        CROSS JOIN LATERAL jsonb_array_elements(o.external_receipt->'quote_pins') pin
        WHERE (c.tenant_id,c.id)=(NEW.tenant_id,NEW.call_id)
            AND pin->'target'=NEW.snapshot->'target';
    IF pin_id='bb8c5683-7750-5302-b53e-488311cb296d' OR (
        pin_id='a9cf39c1-8479-5e45-bada-eeefe87c022b' AND NOT EXISTS (
            SELECT 1 FROM evidence e WHERE e.id='dba38525-5df6-5d3d-9e36-ac0ee479a5f1'
                AND e.tenant_id=NEW.tenant_id AND e.source_kind='model_first_business_send_v1'
                AND e.request_id=NEW.call_id::text AND NEW.attempt_number=1
                AND e.verification_details->>'send_checksum'=NEW.checksum
                AND e.verification_details->>'request_hash'=NEW.snapshot->>'request_hash'
                AND NEW.input_evidence_id IS NOT NULL AND NEW.snapshot ? 'authorization'
                AND NEW.snapshot ? 'native_window'
        )) THEN
        RAISE EXCEPTION 'first business send differs from consumed authorization'
            USING ERRCODE='23514';
    END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER trg_first_business_send AFTER INSERT ON model_call_send_bindings
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION gridcrew_first_business_send();
"""


def upgrade() -> None:
    BASE._execute(BASE.replacement_sql(FUNCTION, OLD, NEW))
    BASE._execute(GUARDS)


def downgrade() -> None:
    BASE._execute("""
    DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM evidence WHERE source_kind IN
            ('model_first_business_authorization_v1','model_first_business_send_v1')) THEN
            RAISE EXCEPTION 'first business history prevents downgrade' USING ERRCODE='23514';
        END IF;
    END $$;
    DROP TRIGGER trg_first_business_send ON model_call_send_bindings;
    DROP FUNCTION gridcrew_first_business_send();
    DROP TRIGGER trg_first_business_immutable ON evidence;
    DROP FUNCTION gridcrew_first_business_immutable();
    """)
    BASE._execute(BASE.replacement_sql(FUNCTION, NEW, OLD))
