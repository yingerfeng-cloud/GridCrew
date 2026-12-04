"""Bind both ADR-017 evaluation openings to their original Tasks and receipts."""

# ruff: noqa: E501, S608 -- Preserve installed PostgreSQL bodies. All SQL uses fixed migration constants.

from importlib import import_module
from uuid import NAMESPACE_URL, uuid5

revision = "0121_m3_scoped_first_business"
down_revision = "0120_m3_first_business"
branch_labels = None
depends_on = None

PREVIOUS = import_module("migrations.versions.0120_m3_first_business")
DDL = PREVIOUS.BASE
PRIMARY = "openai.global.terra61.none.v1"
STANDBY = "openai.global.luna6.v1"
SOURCES = (
    ("gridcrew.server.m3.adr015.v1", None),
    ("gridcrew.server.m3.adr017.file-evaluation.v1", "file_evaluation"),
    ("gridcrew.server.m3.adr017.rollout-evaluation.v1", "rollout_evaluation"),
)


def identities(source: str) -> tuple[str, ...]:
    primary = uuid5(NAMESPACE_URL, f"{source}/{PRIMARY}")
    return tuple(
        str(v)
        for v in (
            primary,
            uuid5(NAMESPACE_URL, f"{source}/{STANDBY}"),
            uuid5(primary, "first-send"),
            uuid5(primary, "provider-access"),
        )
    )


def slot_values(source: str, slot: str | None) -> str:
    name = "NULL::text" if slot is None else f"'{slot}'::text"
    ids = ", ".join(f"'{v}'::uuid" for v in identities(source))
    return f"('{source}'::text, {name}, {ids})"


SLOTS = f"""
CREATE FUNCTION gridcrew_m3_first_business_slots()
RETURNS TABLE(source text, slot text, primary_id uuid, standby_id uuid, use_id uuid, access_id uuid)
LANGUAGE sql IMMUTABLE AS $$
    VALUES {", ".join(slot_values(*spec) for spec in SOURCES)}
$$;
"""

EVALUATION_BASIS = f"""
CREATE FUNCTION gridcrew_m3_evaluation_first_basis(
    p_tenant uuid, p_task uuid, p_release uuid, p_access uuid, p_target text)
RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT EXISTS (
        SELECT 1 FROM evaluation_case_tasks c
        JOIN evaluation_runs r ON (r.tenant_id,r.id)=(c.tenant_id,c.run_id)
        JOIN evidence a ON a.id=p_access AND a.tenant_id=r.tenant_id
        JOIN gridcrew_m3_first_business_slots() s ON s.source=a.source
        WHERE (c.tenant_id,c.task_id)=(p_tenant,p_task) AND r.release_id=p_release
          AND (r.organization_id,r.workspace_id)=(a.organization_id,a.workspace_id)
          AND r.requested_by=a.actor_id AND r.id::text=a.request_id
          AND a.source_kind='model_first_business_authorization_v1'
          AND a.schema_version=1 AND a.verification_status='verified'
          AND a.verification_details->>'profile'='gridcrew.m3.first-business-basis.v1'
          AND a.verification_details->'target'->>'provider_profile'='openai_global_chat_v1'
          AND a.verification_details->'target'->>'target_key'=p_target
          AND (a.verification_details->'approval'->>'slot') IS NOT DISTINCT FROM s.slot
          AND a.verification_details->'approval'->>'run_id'=r.id::text
          AND a.verification_details->'approval'->>'release_id'=r.release_id::text
          AND a.verification_details->'approval'->>'requester_id'=r.requested_by::text
          AND a.verification_details->'approval'->>'executor_id'=r.snapshot->>'execution_principal_id'
          AND a.verification_details->'approval'->'scope'=r.snapshot->'scope'
          AND a.verification_details->'approval'->>'suite_checksum'=r.snapshot->>'suite_checksum'
          AND a.verification_details->'approval'->>'candidate_checksum'=r.snapshot->'candidate'->>'checksum'
          AND r.snapshot->>'position_key'='file_verify'
          AND ((a.id=s.primary_id AND p_target='{PRIMARY}' AND c.round_number=1 AND c.case_id='file_verify-N02')
            OR (a.id=s.standby_id AND p_target='{STANDBY}'))
    )
$$;
"""

BASIS = """(a.source_kind='model_account_access_v1' OR (
                    d->>'profile'='gridcrew.model.preparation.v2'
                    AND p.source_kind='model_public_reference_price_v1'
                    AND gridcrew_m3_evaluation_first_basis(
                        NEW.tenant_id, NEW.task_id, NEW.target_id, a.id, pin->'target'->>'target_key')))"""
assert PREVIOUS.NEW.count(PREVIOUS.BASIS) == 1
NEW = PREVIOUS.NEW.replace(PREVIOUS.BASIS, BASIS)
SCOPED_IDS = ", ".join(f"'{v}'" for source, _ in SOURCES[1:] for v in identities(source))

SEND = """
CREATE OR REPLACE FUNCTION gridcrew_first_business_send() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE pin_id text; slot record;
BEGIN
    SELECT pin->>'access_evidence_id' INTO pin_id FROM model_calls c JOIN activity_operations o
        ON (o.tenant_id,o.operation_id)=(c.tenant_id,c.operation_id)
        CROSS JOIN LATERAL jsonb_array_elements(o.external_receipt->'quote_pins') pin
        WHERE (c.tenant_id,c.id)=(NEW.tenant_id,NEW.call_id) AND pin->'target'=NEW.snapshot->'target';
    SELECT * INTO slot FROM gridcrew_m3_first_business_slots()
        WHERE pin_id IN (primary_id::text, standby_id::text);
    IF NOT FOUND THEN RETURN NULL; END IF;
    IF pin_id=slot.standby_id::text OR NOT EXISTS (
        SELECT 1 FROM evidence e WHERE e.id=slot.use_id AND e.tenant_id=NEW.tenant_id
            AND e.source_kind='model_first_business_send_v1' AND e.source=slot.source
            AND e.verification_details->>'approval_id'=pin_id AND e.request_id=NEW.call_id::text
            AND NEW.attempt_number=1 AND e.verification_details->>'send_checksum'=NEW.checksum
            AND e.verification_details->>'request_hash'=NEW.snapshot->>'request_hash'
            AND NEW.input_evidence_id IS NOT NULL
            AND jsonb_typeof(NEW.snapshot->'authorization')='object'
            AND jsonb_typeof(NEW.snapshot->'native_window')='object'
    ) THEN RAISE EXCEPTION 'first business send differs from consumed authorization'
        USING ERRCODE='23514'; END IF;
    RETURN NULL;
END $$;
"""


def upgrade() -> None:
    DDL._execute(SLOTS + EVALUATION_BASIS)
    DDL._execute(DDL.replacement_sql(PREVIOUS.FUNCTION, PREVIOUS.NEW, NEW))
    DDL._execute(SEND)
    DDL._execute(f"""
        CREATE TRIGGER trg_scoped_first_business_immutable BEFORE UPDATE OR DELETE ON evidence
        FOR EACH ROW WHEN (OLD.id IN ({SCOPED_IDS})) EXECUTE FUNCTION gridcrew_first_business_immutable();
    """)


def downgrade() -> None:
    DDL._execute(f"""
        DO $$ BEGIN IF EXISTS (SELECT 1 FROM evidence WHERE id IN ({SCOPED_IDS})) THEN
            RAISE EXCEPTION 'scoped first business history prevents downgrade' USING ERRCODE='23514';
        END IF; END $$;
        DROP TRIGGER trg_scoped_first_business_immutable ON evidence;
    """)
    DDL._execute(DDL.replacement_sql(PREVIOUS.FUNCTION, NEW, PREVIOUS.NEW))
    old_send = PREVIOUS.GUARDS.split("CREATE FUNCTION gridcrew_first_business_send()", 1)[1]
    DDL._execute(
        "CREATE OR REPLACE FUNCTION gridcrew_first_business_send()"
        + old_send.split("CREATE CONSTRAINT TRIGGER", 1)[0]
    )
    DDL._execute("""
        DROP FUNCTION gridcrew_m3_evaluation_first_basis(uuid,uuid,uuid,uuid,text);
        DROP FUNCTION gridcrew_m3_first_business_slots();
    """)
