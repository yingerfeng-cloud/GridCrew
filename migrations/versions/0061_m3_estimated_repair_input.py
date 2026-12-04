"""Permit changed estimated messages only with the original bounded repair evidence."""

from typing import Any

from alembic import context, op

revision = "0061_m3_estimated_repair_input"
down_revision = "0060_m3_estimated_input_graph"
branch_labels = None
depends_on = None

OLD_MESSAGE_CHECK = """OR (e.verification_details->'input_estimate'->>'messages_checksum')
                        IS DISTINCT FROM (o.external_receipt->>'messages_checksum')"""

NEW_MESSAGE_CHECK = """OR ((e.verification_details->'input_estimate'->>'messages_checksum')
                        IS DISTINCT FROM (o.external_receipt->>'messages_checksum')
                        AND NOT EXISTS (
                            SELECT 1 FROM evidence r
                            JOIN evidence v ON v.tenant_id=r.tenant_id
                                AND v.id::text=r.verification_details->'source'->>'evidence_id'
                            JOIN model_call_receipts pr ON pr.tenant_id=r.tenant_id
                                AND pr.id::text=r.verification_details->'source'->>'receipt_id'
                                AND pr.call_id=b.call_id
                                AND pr.attempt_number=
                                    (r.verification_details->>'source_attempt')::integer
                            WHERE r.tenant_id=b.tenant_id
                                AND (p.snapshot->'definition'->>'max_repairs')::integer=1
                                AND r.organization_id=t.organization_id
                                AND r.workspace_id=t.workspace_id
                                AND v.organization_id=t.organization_id
                                AND v.workspace_id=t.workspace_id
                                AND r.source_kind='model_structured_repair_v1'
                                AND r.source='gridcrew.model.structured-repair.v1'
                                AND r.schema_version=1 AND r.verification_status='verified'
                                AND r.request_id=r.id::text
                                AND r.verification_details->>'profile'=
                                    'gridcrew.model.structured-repair.v1'
                                AND r.verification_details->>'tenant_id'=b.tenant_id::text
                                AND r.verification_details->>'task_id'=t.id::text
                                AND r.verification_details->>'call_id'=b.call_id::text
                                AND (r.verification_details->>'attempt')::integer=a.number
                                AND (r.verification_details->>'fence')::integer=a.fence
                                AND r.verification_details->>'request_hash'=c.request_hash
                                AND r.verification_details->>'target_key'=a.target_key
                                AND r.verification_details->>'collector_id'=r.actor_id::text
                                AND r.actor_id::text IS DISTINCT FROM
                                    c.request_body->'context'->>'actor_principal_id'
                                AND r.service_or_model_version=
                                    r.verification_details->>'checker_checksum'
                                AND (r.verification_details->>'bound_at')::timestamptz=r.data_time
                                AND r.data_time<=e.data_time
                                AND (r.verification_details->>'source_attempt')::integer>=1
                                AND (r.verification_details->>'source_attempt')::integer<a.number
                                AND r.verification_details->'source'->>'call_id'=b.call_id::text
                                AND r.verification_details->'source'->>'result'='invalid'
                                AND r.verification_details->'source'->>'reason_code' IN (
                                    'agent.structure.invalid_json','agent.structure.duplicate_key',
                                    'agent.structure.nonfinite_number',
                                    'agent.structure.invalid_unicode',
                                    'agent.structure.object_required',
                                    'agent.structure.schema_validation')
                                AND v.source_kind='agent_decision_validation_v1'
                                AND v.source='gridcrew.agent-runtime.decision-validation.v1'
                                AND v.schema_version=1 AND v.verification_status='verified'
                                AND v.request_id=v.id::text
                                AND v.checksum=r.verification_details->'source'
                                    ->>'evidence_checksum'
                                AND v.verification_details->>'profile'=
                                    'gridcrew.agent.decision-validation.v1'
                                AND v.verification_details->>'tenant_id'=b.tenant_id::text
                                AND v.verification_details->>'task_id'=t.id::text
                                AND v.verification_details->>'call_id'=b.call_id::text
                                AND v.verification_details->>'request_hash'=c.request_hash
                                AND v.verification_details->>'result'='invalid'
                                AND v.verification_details->>'reason_code'=
                                    r.verification_details->'source'->>'reason_code'
                                AND v.verification_details->'identity'=
                                    r.verification_details->'source'->'identity'
                                AND v.verification_details->>'candidate_checksum'=
                                    r.verification_details->>'candidate_checksum'
                                AND v.verification_details->>'checker_checksum'=
                                    r.verification_details->>'checker_checksum'
                                AND v.verification_details->>'receipt_id'=pr.id::text
                                AND v.verification_details->>'receipt_checksum'=pr.checksum
                                AND pr.body->>'request_hash'=c.request_hash
                                AND pr.body->'error'->>'reason_code'=
                                    'model.semantic_validation_required'
                                AND (v.verification_details->>'checked_at')::timestamptz=
                                    v.data_time
                                AND v.data_time<=r.data_time
                        ))"""

DOWNGRADE_GUARD = r"""
DO $$ BEGIN
    IF EXISTS (
        SELECT 1 FROM evidence i JOIN evidence r ON r.tenant_id=i.tenant_id
            AND r.verification_details->>'call_id'=i.verification_details->>'call_id'
            AND r.verification_details->>'attempt'=i.verification_details->>'attempt'
        WHERE i.source_kind='model_input_envelope_v2'
            AND r.source_kind='model_structured_repair_v1'
    ) THEN
        RAISE EXCEPTION 'estimated repair history prevents downgrade' USING ERRCODE='23514';
    END IF;
END $$;
"""


def replace_message_check(before: str, after: str) -> str:
    # Both fragments are fixed migration literals. An unexpected prior body
    # cannot silently lose its v1, identity, payload, estimate or deadline checks.
    return f"""
    DO $migration$ DECLARE definition text;
    BEGIN
        SELECT pg_get_functiondef('gridcrew_model_input_binding_graph()'::regprocedure)
            INTO definition;
        IF (length(definition)-length(replace(definition,$before${before}$before$,'')))
            /length($before${before}$before$) <> 1 THEN
            RAISE EXCEPTION 'Model input graph has an unexpected message binding source';
        END IF;
        EXECUTE replace(definition,$before${before}$before$,$after${after}$after$);
    END $migration$;
    """


def _execute(sql: str) -> None:
    if context.is_offline_mode():
        op.execute(sql)
    else:
        connection: Any = op.get_bind().connection
        connection.run_async(lambda conn: conn.execute(sql))


def upgrade() -> None:
    _execute(replace_message_check(OLD_MESSAGE_CHECK, NEW_MESSAGE_CHECK))


def downgrade() -> None:
    _execute(DOWNGRADE_GUARD)
    _execute(replace_message_check(NEW_MESSAGE_CHECK, OLD_MESSAGE_CHECK))
