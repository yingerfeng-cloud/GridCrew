"""Keep counted input guards and bind the approved estimated-input send profile."""

from importlib import import_module
from typing import Any

from alembic import context, op

revision = "0060_m3_estimated_input_graph"
down_revision = "0059_m3_task_reference_concat"
branch_labels = None
depends_on = None

UPGRADE = r"""
CREATE OR REPLACE FUNCTION gridcrew_model_input_binding_graph()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM model_call_send_bindings b
        JOIN model_call_attempts a ON (a.tenant_id,a.call_id,a.number)=
            (b.tenant_id,b.call_id,b.attempt_number)
        JOIN model_calls c ON (c.tenant_id,c.id)=(b.tenant_id,b.call_id)
        JOIN activity_operations o ON (o.tenant_id,o.operation_id)=(c.tenant_id,c.operation_id)
        JOIN tasks t ON (t.tenant_id,t.id)=(o.tenant_id,o.task_id)
        JOIN evidence e ON (e.tenant_id,e.id)=(b.tenant_id,b.input_evidence_id)
        JOIN model_policy_versions p ON (p.tenant_id,p.object_id,p.version)=
            (c.tenant_id,c.model_policy_id,c.model_policy_version)
        WHERE b.input_evidence_id IS NOT NULL AND COALESCE((
            e.organization_id IS DISTINCT FROM t.organization_id
            OR e.workspace_id IS DISTINCT FROM t.workspace_id
            OR e.verification_status IS DISTINCT FROM 'verified'
            OR e.checksum IS DISTINCT FROM b.input_evidence_checksum
            OR e.request_id IS DISTINCT FROM e.id::text
            OR (e.verification_details->>'tenant_id') IS DISTINCT FROM b.tenant_id::text
            OR (e.verification_details->>'call_id') IS DISTINCT FROM b.call_id::text
            OR (e.verification_details->>'attempt')::integer IS DISTINCT FROM a.number
            OR (e.verification_details->>'fence')::integer IS DISTINCT FROM a.fence
            OR (e.verification_details->>'request_hash') IS DISTINCT FROM c.request_hash
            OR (e.verification_details->>'payload_checksum')
                IS DISTINCT FROM b.input_payload_checksum
            OR (e.verification_details->>'captured_at')::timestamptz IS DISTINCT FROM e.data_time
            OR e.data_time IS NULL OR e.data_time > a.sent_at OR a.sent_at IS NULL
            OR e.data_time >= a.lease_until OR e.data_time >= c.deadline
            OR CASE e.source_kind
                WHEN 'model_input_envelope_v1' THEN (
                    e.source IS DISTINCT FROM 'gridcrew.model-gateway.input.v1'
                    OR e.schema_version IS DISTINCT FROM 1
                    OR (e.verification_details->>'profile')
                        IS DISTINCT FROM 'gridcrew.model.input-envelope.v1'
                    OR (e.verification_details->'token_count'->>'request_hash')
                        IS DISTINCT FROM c.request_hash
                    OR (e.verification_details->'token_count'->'target')
                        IS DISTINCT FROM (b.snapshot->'target')
                    OR (e.verification_details->'token_count'->'includes_chat_framing')
                        IS DISTINCT FROM 'true'::jsonb
                    OR (e.verification_details->'token_count'->>'input_token_upper_bound')::integer
                        < 1
                    OR (e.verification_details->'token_count'->>'input_token_upper_bound')::integer
                        > (c.request_body->>'max_input_tokens')::integer
                    OR (e.verification_details->'token_count'->>'input_token_upper_bound') IS NULL
                    OR (e.verification_details->'token_count'->'target'->>'model')
                        IS DISTINCT FROM e.service_or_model_version
                )
                WHEN 'model_input_envelope_v2' THEN (
                    e.source IS DISTINCT FROM 'gridcrew.model-gateway.input.v2'
                    OR e.schema_version IS DISTINCT FROM 2
                    OR (e.verification_details->>'profile')
                        IS DISTINCT FROM 'gridcrew.model.input-envelope.v2'
                    OR (p.snapshot->'definition'->>'input_verification')
                        IS DISTINCT FROM 'observed_usage_reference_v2'
                    OR (o.external_receipt->>'profile')
                        IS DISTINCT FROM 'gridcrew.model.preparation.v2'
                    OR (o.external_receipt->>'request_hash') IS DISTINCT FROM c.request_hash
                    OR e.verification_details ? 'token_count'
                    OR jsonb_typeof(e.verification_details->'input_estimate')
                        IS DISTINCT FROM 'object'
                    OR (e.verification_details->'input_estimate'->>'profile')
                        IS DISTINCT FROM 'gridcrew.model.visible-utf8-estimate.v1'
                    OR (e.verification_details->'input_estimate'->>'measurement')
                        IS DISTINCT FROM 'estimated'
                    OR (e.verification_details->'input_estimate'->>'chat_framing')
                        IS DISTINCT FROM 'unverified'
                    OR (e.verification_details->'input_estimate') ? 'includes_chat_framing'
                    OR (e.verification_details->'input_estimate') ? 'input_token_upper_bound'
                    OR (e.verification_details->'input_estimate'->>'request_hash')
                        IS DISTINCT FROM c.request_hash
                    OR (e.verification_details->'input_estimate'->'target')
                        IS DISTINCT FROM (b.snapshot->'target')
                    OR (e.verification_details->'input_estimate'->'target'->>'model')
                        IS DISTINCT FROM e.service_or_model_version
                    OR (e.verification_details->'input_estimate'->>'payload_checksum')
                        IS DISTINCT FROM b.input_payload_checksum
                    OR (e.verification_details->'input_estimate'->>'messages_checksum')
                        IS DISTINCT FROM (o.external_receipt->>'messages_checksum')
                    OR (e.verification_details->'input_estimate'->>'messages_checksum') IS NULL
                    OR (e.verification_details->'input_estimate'->>'messages_checksum')
                        !~ '^[0-9a-f]{64}$'
                    OR (e.verification_details->'input_estimate'->>'estimator_checksum')
                        IS NULL
                    OR (e.verification_details->'input_estimate'->>'estimator_checksum')
                        !~ '^[0-9a-f]{64}$'
                    OR jsonb_typeof(e.verification_details->'input_estimate'
                        ->'estimated_input_tokens') IS DISTINCT FROM 'number'
                    OR (e.verification_details->'input_estimate'->>'estimated_input_tokens')
                        !~ '^[1-9][0-9]*$'
                    OR (e.verification_details->'input_estimate'
                        ->>'estimated_input_tokens')::numeric
                        > (c.request_body->>'max_input_tokens')::integer
                    OR jsonb_typeof(e.verification_details->'input_estimate'
                        ->'visible_request_bytes') IS DISTINCT FROM 'number'
                    OR (e.verification_details->'input_estimate'->>'visible_request_bytes')
                        !~ '^[1-9][0-9]*$'
                    OR (e.verification_details->'input_estimate'->>'visible_request_bytes')::numeric
                        > 262144
                )
                ELSE true
            END
        ), true)
    ) THEN
        RAISE EXCEPTION 'model send differs from captured input' USING ERRCODE='23514';
    END IF;
    RETURN NULL;
END $$;

CREATE OR REPLACE FUNCTION gridcrew_model_input_evidence_guard()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.source_kind IN ('model_input_envelope_v1','model_input_envelope_v2') THEN
        RAISE EXCEPTION 'model input Evidence is append only' USING ERRCODE='23514';
    END IF;
    IF TG_OP='UPDATE' THEN
        IF NEW.source_kind IN ('model_input_envelope_v1','model_input_envelope_v2') THEN
            RAISE EXCEPTION 'model input Evidence is append only' USING ERRCODE='23514';
        END IF;
        RETURN NEW;
    END IF;
    RETURN OLD;
END $$;
"""

DOWNGRADE_GUARD = r"""
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM evidence WHERE source_kind='model_input_envelope_v2'
        OR verification_details->>'profile'='gridcrew.model.input-envelope.v2') THEN
        RAISE EXCEPTION 'estimated input history prevents downgrade' USING ERRCODE='23514';
    END IF;
END $$;
"""


def _execute(sql: str) -> None:
    if context.is_offline_mode():
        op.execute(sql)
    else:
        connection: Any = op.get_bind().connection
        connection.run_async(lambda conn: conn.execute(sql))


def legacy_functions() -> str:
    # Restore the exact immutable v1 bodies, without dropping any trigger or data.
    original = import_module("migrations.versions.0032_m3_model_input_evidence").DDL
    statements = []
    for name in ("gridcrew_model_input_binding_graph", "gridcrew_model_input_evidence_guard"):
        marker = f"CREATE FUNCTION {name}()"
        assert original.count(marker) == 1
        statement = marker + original.split(marker, 1)[1].split("END $$;", 1)[0] + "END $$;"
        statements.append(statement.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1))
    return "\n".join(statements)


def upgrade() -> None:
    _execute(UPGRADE)


def downgrade() -> None:
    _execute(DOWNGRADE_GUARD)
    _execute(legacy_functions())
