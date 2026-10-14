"""Protect appended Agent validation Evidence and its concrete model input/response graph."""

from typing import Any

from alembic import context, op

revision = "0033_m3_agent_decision_evidence"
down_revision = "0032_m3_model_input_evidence"
branch_labels = None
depends_on = None

DDL = """
CREATE FUNCTION gridcrew_agent_decision_evidence_graph() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.source_kind <> 'agent_decision_validation_v1' THEN
        RETURN NEW;
    END IF;
    IF NEW.source IS DISTINCT FROM 'gridcrew.agent-runtime.decision-validation.v1'
        OR jsonb_typeof(NEW.verification_details) IS DISTINCT FROM 'object'
        OR octet_length(NEW.verification_details::text)>8192
        OR NEW.verification_status IS DISTINCT FROM 'verified'
        OR NEW.schema_version IS DISTINCT FROM 1
        OR NEW.request_id IS DISTINCT FROM NEW.id::text
        OR NEW.data_time IS NULL
        OR (NEW.verification_details->>'profile')
            IS DISTINCT FROM 'gridcrew.agent.decision-validation.v1'
        OR (NEW.verification_details->>'tenant_id') IS DISTINCT FROM NEW.tenant_id::text
        OR (NEW.verification_details->>'checked_at')::timestamptz IS DISTINCT FROM NEW.data_time
        OR (NEW.verification_details->>'checker_checksum')
            IS DISTINCT FROM NEW.service_or_model_version
        OR (NEW.verification_details->>'result') IS NULL
        OR (NEW.verification_details->>'result') NOT IN ('checked_candidate','invalid')
        OR (NEW.verification_details->>'body_bytes') IS NULL
        OR (NEW.verification_details->>'body_bytes')::integer NOT BETWEEN 1 AND 262144
        OR (NEW.verification_details->>'reason_code') IS NULL
        OR (NEW.verification_details->>'reason_code') !~ '^[a-z][a-z0-9_.-]{0,127}$'
        OR (NEW.verification_details->>'body_checksum') IS NULL
        OR (NEW.verification_details->>'body_checksum') !~ '^[0-9a-f]{64}$'
        OR (NEW.verification_details->>'candidate_checksum') IS NULL
        OR (NEW.verification_details->>'candidate_checksum') !~ '^[0-9a-f]{64}$'
        OR (NEW.verification_details->>'checker_checksum') IS NULL
        OR (NEW.verification_details->>'checker_checksum') !~ '^[0-9a-f]{64}$'
        OR (NEW.verification_details->'identity'->>'context_checksum') IS NULL
        OR (NEW.verification_details->'identity'->>'context_checksum') !~ '^[0-9a-f]{64}$'
        OR (NEW.verification_details->>'object_key') IS NULL
        OR length(NEW.verification_details->>'object_key') NOT BETWEEN 1 AND 1024
        OR ((NEW.verification_details->>'result')='checked_candidate' AND (
            (NEW.verification_details->>'reason_code')
                IS DISTINCT FROM 'agent.decision.checked_candidate'
            OR (NEW.verification_details->>'parsed_decision_checksum') IS NULL
            OR (NEW.verification_details->>'parsed_decision_checksum') !~ '^[0-9a-f]{64}$'
            OR jsonb_typeof(NEW.verification_details->'requires_approval')
                IS DISTINCT FROM 'boolean'))
        OR ((NEW.verification_details->>'result')='invalid' AND (
            (NEW.verification_details->>'reason_code')='agent.decision.checked_candidate'
            OR (NEW.verification_details->>'parsed_decision_checksum') IS NOT NULL
            OR (NEW.verification_details->>'requires_approval') IS NOT NULL))
    THEN
        RAISE EXCEPTION 'invalid Agent validation Evidence shape' USING ERRCODE='23514';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM model_call_receipts r
        JOIN model_calls c ON (c.tenant_id,c.id)=(r.tenant_id,r.call_id)
        JOIN activity_operations o ON (o.tenant_id,o.operation_id)=(c.tenant_id,c.operation_id)
        JOIN tasks t ON (t.tenant_id,t.id)=(o.tenant_id,o.task_id)
        JOIN model_call_send_bindings b ON (b.tenant_id,b.call_id,b.attempt_number)=
            (r.tenant_id,r.call_id,r.attempt_number)
        JOIN evidence input_evidence ON (input_evidence.tenant_id,input_evidence.id)=
            (b.tenant_id,b.input_evidence_id)
        JOIN evidence observed ON observed.tenant_id=r.tenant_id
            AND observed.id=(NEW.verification_details->>'observation_evidence_id')::uuid
        WHERE r.tenant_id=NEW.tenant_id
            AND r.id=(NEW.verification_details->>'receipt_id')::uuid
            AND r.call_id=(NEW.verification_details->>'call_id')::uuid
            AND r.checksum=(NEW.verification_details->>'receipt_checksum')
            AND t.id=(NEW.verification_details->>'task_id')::uuid
            AND t.organization_id IS NOT DISTINCT FROM NEW.organization_id
            AND t.workspace_id IS NOT DISTINCT FROM NEW.workspace_id
            AND (NEW.verification_details->>'request_hash')=c.request_hash
            AND (NEW.verification_details->'identity'->>'release_checksum')=
                (c.request_body->'context'->'release'->>'checksum')
            AND (NEW.verification_details->'identity'->>'input_revision')::integer=
                (c.request_body->'context'->>'input_revision')::integer
            AND (NEW.verification_details->'identity'->>'input_digest')=
                (c.request_body->'context'->>'input_digest')
            AND (NEW.verification_details->'identity'->>'run_generation')::integer=
                (c.request_body->'context'->>'run_generation')::integer
            AND input_evidence.id=(NEW.verification_details->>'input_evidence_id')::uuid
            AND input_evidence.checksum=(NEW.verification_details->>'input_evidence_checksum')
            AND input_evidence.checksum=b.input_evidence_checksum
            AND input_evidence.source_kind='model_input_envelope_v1'
            AND input_evidence.verification_status='verified'
            AND observed.source_kind='model_transport_observation_v1'
            AND observed.verification_status='verified'
            AND observed.checksum=(NEW.verification_details->>'observation_evidence_checksum')
            AND jsonb_array_length(r.body->'evidence_ids')=1
            AND (r.body->'evidence_ids'->>0)=observed.id::text
            AND (observed.verification_details->>'call_id')=c.id::text
            AND (observed.verification_details->>'attempt')::integer=r.attempt_number
            AND observed.organization_id IS NOT DISTINCT FROM t.organization_id
            AND observed.workspace_id IS NOT DISTINCT FROM t.workspace_id
            AND observed.data_time <= NEW.data_time
    ) THEN
        RAISE EXCEPTION 'Agent validation differs from model input/response graph'
            USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_agent_decision_evidence_graph BEFORE INSERT ON evidence
    FOR EACH ROW EXECUTE FUNCTION gridcrew_agent_decision_evidence_graph();

CREATE FUNCTION gridcrew_agent_decision_evidence_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.source_kind='agent_decision_validation_v1' THEN
        RAISE EXCEPTION 'Agent validation Evidence is append only' USING ERRCODE='23514';
    END IF;
    IF TG_OP='UPDATE' THEN
        IF NEW.source_kind='agent_decision_validation_v1' THEN
            RAISE EXCEPTION 'Agent validation Evidence is append only' USING ERRCODE='23514';
        END IF;
        RETURN NEW;
    END IF;
    RETURN OLD;
END $$;
CREATE TRIGGER trg_agent_decision_evidence_guard BEFORE UPDATE OR DELETE ON evidence
    FOR EACH ROW EXECUTE FUNCTION gridcrew_agent_decision_evidence_guard();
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
        IF EXISTS (SELECT 1 FROM evidence WHERE source_kind='agent_decision_validation_v1') THEN
            RAISE EXCEPTION 'Agent decision history prevents downgrade' USING ERRCODE='23514';
        END IF;
    END $$;
    DROP TRIGGER trg_agent_decision_evidence_graph ON evidence;
    DROP TRIGGER trg_agent_decision_evidence_guard ON evidence;
    DROP FUNCTION gridcrew_agent_decision_evidence_graph();
    DROP FUNCTION gridcrew_agent_decision_evidence_guard();
    """)
