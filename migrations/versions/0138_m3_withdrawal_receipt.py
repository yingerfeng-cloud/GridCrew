"""Verify a withdrawn predecessor's consumed primary send at its original binding."""

from importlib import import_module

from alembic import op

revision = "0138_m3_withdrawal_receipt"
down_revision = "0137_m3_withdrawal_retest"
branch_labels = None
depends_on = None

PREVIOUS = import_module("migrations.versions.0137_m3_withdrawal_retest")

# A withdrawn S09 acquires no reusable account credential. These are the original
# Gateway, collector and preparation facts for the single send already made.
RECEIPT = """
CREATE FUNCTION gridcrew_m3_withdrawal_receipt(
    p_tenant uuid, p_task uuid, p_primary uuid, p_use uuid
) RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT count(*)=1 FROM evidence basis
    JOIN evidence used ON (used.tenant_id,used.id)=(basis.tenant_id,p_use)
    JOIN activity_operations op ON (op.tenant_id,op.task_id)=(basis.tenant_id,p_task)
    JOIN model_calls call ON (call.tenant_id,call.operation_id)=(op.tenant_id,op.operation_id)
    JOIN model_call_send_bindings send ON (send.tenant_id,send.call_id)=(call.tenant_id,call.id)
    JOIN model_call_receipts receipt ON (receipt.tenant_id,receipt.call_id,receipt.attempt_number)
        =(send.tenant_id,send.call_id,send.attempt_number)
    JOIN evidence observed ON observed.tenant_id=call.tenant_id
        AND observed.id=(receipt.body->'evidence_ids'->>0)::uuid
    JOIN evidence usage ON usage.tenant_id=call.tenant_id
        AND usage.verification_details->>'call_id'=call.id::text
        AND usage.source_kind='model_usage_estimate_v1'
    WHERE (basis.tenant_id,basis.id)=(p_tenant,p_primary)
        AND basis.source_kind='model_first_business_authorization_v1'
        AND basis.verification_status='verified' AND used.verification_status='verified'
        AND (used.organization_id,used.workspace_id)=(basis.organization_id,basis.workspace_id)
        AND (used.source_kind,used.source)=('model_first_business_send_v1',basis.source)
        AND used.actor_id::text=basis.verification_details->'approval'->>'executor_id'
        AND used.request_id=call.id::text AND used.verification_details @> jsonb_build_object(
            'call_id',call.id,'task_id',p_task,'approval_id',basis.id,'approval_checksum',basis.checksum,
            'request_hash',call.request_hash,'reservation_id',call.budget_reservation_id,'send_checksum',send.checksum)
        AND call.state='received' AND call.attempt_count=1 AND send.attempt_number=1
        AND send.snapshot->'target'=basis.verification_details->'target'
        AND send.snapshot->'target'->>'target_key'='openai.global.terra61.none.v1'
        AND send.snapshot->'native_window'->>'task_id'=p_task::text
        AND receipt.body @> jsonb_build_object(
            'attempt',1,'request_hash',call.request_hash,'evidence_ids',jsonb_build_array(observed.id),
            'actual_model',basis.service_or_model_version,'requested_target',send.snapshot->'target'->>'target_key',
            'provider_key','openai_global_chat_v1','error',jsonb_build_object('reason_code','model.semantic_validation_required'))
        AND jsonb_array_length(receipt.body->'evidence_ids')=1
        AND length(receipt.body->>'provider_request_id')>0
        AND (receipt.body->>'received_at')::timestamptz<=call.deadline
        AND (observed.organization_id,observed.workspace_id)
            =(basis.organization_id,basis.workspace_id)
        AND (observed.source_kind,observed.source,observed.verification_status)=
            ('model_transport_observation_v1','gridcrew.model-gateway.transport.v1','verified')
        AND observed.verification_details @> jsonb_build_object('http_status',200,'attempt',1,
            'tenant_id',p_tenant,'call_id',call.id,'request_hash',call.request_hash,'send_checksum',send.checksum)
        AND (observed.verification_details->>'body_bytes')::int>0
        AND observed.verification_details->>'provider_request_id_checksum'=
            encode(sha256(convert_to(receipt.body->>'provider_request_id','UTF8')),'hex')
        AND (usage.organization_id,usage.workspace_id,usage.actor_id)=
            (observed.organization_id,observed.workspace_id,observed.actor_id)
        AND usage.actor_id!=used.actor_id
        AND usage.source='gridcrew.model.usage-estimate.v1' AND usage.verification_status='verified'
        AND usage.verification_details @> jsonb_build_object('status','estimated','attempt',1,
            'task_id',p_task,'request_hash',call.request_hash,'send_checksum',send.checksum,
            'target',send.snapshot->'target','actual_model',basis.service_or_model_version,
            'observation_evidence_id',observed.id,'observation_checksum',observed.checksum,
            'receipt_checksum',observed.verification_details->>'receipt_checksum',
            'quote_pin',jsonb_build_object('access_evidence_id',basis.id,'access_evidence_checksum',basis.checksum))
        AND usage.verification_details->'usage'=receipt.body->'usage'
        AND (receipt.body->'usage'->>'input_tokens')::int
            BETWEEN 1 AND (call.request_body->>'max_input_tokens')::int
        AND (receipt.body->'usage'->>'output_tokens')::int
            BETWEEN 1 AND (call.request_body->>'max_output_tokens')::int
        AND NOT EXISTS (SELECT 1 FROM model_call_receipts other
            WHERE (other.tenant_id,other.call_id)=(call.tenant_id,call.id) AND other.id!=receipt.id)
        AND NOT EXISTS (SELECT 1 FROM activity_operations other_op JOIN model_calls other_call
            USING (tenant_id,operation_id)
            WHERE (other_op.tenant_id,other_op.task_id)=(p_tenant,p_task)
            AND other_call.id!=call.id)
$$
"""


def opening_sql() -> str:
    """Retain the scope, suite and closing checks for a separately authorized withdrawal."""
    join = "JOIN evidence receipt ON receipt.id=s.access_id AND receipt.tenant_id=p.tenant_id"
    account = (
        "AND receipt.source_kind='model_account_access_v1' "
        "AND receipt.verification_status='verified'"
        "\n            AND (receipt.organization_id,receipt.workspace_id)="
        "(p.organization_id,p.workspace_id)"
        "\n            AND receipt.verification_details->'target'="
        "primary_basis.verification_details->'target'"
    )
    original: str = PREVIOUS.GUARD
    assert original.count(join) == original.count(account) == 1
    return (
        original.replace(PREVIOUS.WITHDRAWAL, "gridcrew_m3_withdrawal_opening", 1)
        .replace(join, "")
        .replace(
            account,
            "AND gridcrew_m3_withdrawal_receipt(p.tenant_id,c.task_id,primary_basis.id,s.use_id)",
        )
    )


def upgrade() -> None:
    op.execute(RECEIPT)
    op.execute(opening_sql())
    # Its registration POST was rejected and its one-attempt decision is closed.
    # No existing trigger is bound to the corrected admission function above.
    op.execute("""
        CREATE OR REPLACE FUNCTION gridcrew_m3_withdrawal_retest_opening() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
            RAISE EXCEPTION 'single withdrawal registration attempt has ended'
                USING ERRCODE='23514';
        END $$;
    """)


def downgrade() -> None:
    op.execute(PREVIOUS.GUARD.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1))
    op.execute("DROP FUNCTION gridcrew_m3_withdrawal_opening()")
    op.execute("DROP FUNCTION gridcrew_m3_withdrawal_receipt(uuid,uuid,uuid,uuid)")
