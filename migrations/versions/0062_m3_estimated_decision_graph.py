"""Bind estimated inputs and preparations to the original decision and funds graphs."""

from importlib import import_module
from typing import Any

from alembic import context, op

revision = "0062_m3_estimated_decision_graph"
down_revision = "0061_m3_estimated_repair_input"
branch_labels = None
depends_on = None

OLD_INPUT = "AND input_evidence.source_kind='model_input_envelope_v1'"
NEW_INPUT = """AND (input_evidence.source_kind='model_input_envelope_v1' OR (
                input_evidence.source_kind='model_input_envelope_v2'
                AND input_evidence.source='gridcrew.model-gateway.input.v2'
                AND input_evidence.schema_version=2
                AND input_evidence.verification_details->>'profile'=
                    'gridcrew.model.input-envelope.v2'))"""

OLD_PROFILE = "OLD.external_receipt->>'profile'='gridcrew.model.preparation.v1'"
NEW_PROFILE = """OLD.external_receipt->>'profile' IN (
            'gridcrew.model.preparation.v1','gridcrew.model.preparation.v2')"""
OLD_SELECTION = (
    """IF d->>'profile' IS DISTINCT FROM 'gridcrew.model.preparation.v1' THEN RETURN NEW; END IF;"""
)
NEW_SELECTION = """IF d->>'profile' IS NULL OR d->>'profile' NOT IN (
        'gridcrew.model.preparation.v1','gridcrew.model.preparation.v2') THEN
        RETURN NEW;
    END IF;"""
OLD_MEASUREMENT = """OR jsonb_typeof(d->'counter_profiles') IS DISTINCT FROM 'array'
        OR jsonb_array_length(d->'counter_profiles') IS DISTINCT FROM 2
        OR jsonb_typeof(d->'count_checksums') IS DISTINCT FROM 'array'
        OR jsonb_array_length(d->'count_checksums') IS DISTINCT FROM 2"""
NEW_MEASUREMENT = """OR (CASE WHEN d->>'profile'='gridcrew.model.preparation.v1' THEN
            jsonb_typeof(d->'counter_profiles') IS DISTINCT FROM 'array'
            OR jsonb_array_length(d->'counter_profiles') IS DISTINCT FROM 2
            OR jsonb_typeof(d->'count_checksums') IS DISTINCT FROM 'array'
            OR jsonb_array_length(d->'count_checksums') IS DISTINCT FROM 2
        ELSE
            d->'estimate_profiles' IS DISTINCT FROM
                '["gridcrew.model.visible-utf8-estimate.v1",
                  "gridcrew.model.visible-utf8-estimate.v1"]'::jsonb
            OR jsonb_typeof(d->'estimate_checksums') IS DISTINCT FROM 'array'
            OR jsonb_array_length(d->'estimate_checksums') IS DISTINCT FROM 2
            OR jsonb_typeof(d->'estimate_checksums'->0) IS DISTINCT FROM 'string'
            OR jsonb_typeof(d->'estimate_checksums'->1) IS DISTINCT FROM 'string'
            OR COALESCE(d->'estimate_checksums'->>0,'') !~ '^[0-9a-f]{64}$'
            OR COALESCE(d->'estimate_checksums'->>1,'') !~ '^[0-9a-f]{64}$'
            OR d ?| ARRAY['counter_profiles','count_checksums']
        END)"""
OLD_PRICE = "AND p.source_kind='model_account_price_v1'"
NEW_PRICE = """AND (p.source_kind='model_account_price_v1' OR (
                    d->>'profile'='gridcrew.model.preparation.v2'
                    AND p.source_kind='model_public_reference_price_v1'
                    AND p.source='gridcrew.model.public-reference-price.v1'
                    AND p.schema_version=1
                    AND p.verification_details->>'profile'=
                        'gridcrew.model.public-reference-price.v1'
                    AND p.verification_details->>'status'='public_reference_only'
                    AND p.verification_details->'account_price_verified'='false'::jsonb
                    AND p.verification_details->'account_billing_verified'='false'::jsonb))"""

DOWNGRADE_GUARD = """
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM activity_operations
            WHERE external_receipt->>'profile'='gridcrew.model.preparation.v2')
        OR EXISTS (
            SELECT 1 FROM evidence v JOIN evidence i ON i.tenant_id=v.tenant_id
                AND i.id::text=v.verification_details->>'input_evidence_id'
            WHERE v.source_kind='agent_decision_validation_v1'
                AND i.source_kind='model_input_envelope_v2'
        ) THEN
        RAISE EXCEPTION 'estimated preparation or decision history prevents downgrade'
            USING ERRCODE='23514';
    END IF;
END $$;
"""


def original_bodies() -> dict[str, str]:
    result = {}
    for module, names in (
        ("0033_m3_agent_decision_evidence", ("gridcrew_agent_decision_evidence_graph",)),
        (
            "0034_m3_model_preparation",
            ("gridcrew_model_preparation_guard", "gridcrew_model_preparation_graph"),
        ),
    ):
        ddl = import_module("migrations.versions." + module).DDL
        for name in names:
            result[name] = (
                ddl.split("FUNCTION " + name + "()", 1)[1].split("AS $$", 1)[1].split("$$;", 1)[0]
            )
    return result


def updated_bodies() -> dict[str, str]:
    result = original_bodies()
    for name, replacements in (
        ("gridcrew_agent_decision_evidence_graph", ((OLD_INPUT, NEW_INPUT),)),
        ("gridcrew_model_preparation_guard", ((OLD_PROFILE, NEW_PROFILE),)),
        (
            "gridcrew_model_preparation_graph",
            (
                (OLD_SELECTION, NEW_SELECTION),
                (OLD_MEASUREMENT, NEW_MEASUREMENT),
                (OLD_PRICE, NEW_PRICE),
            ),
        ),
    ):
        for before, after in replacements:
            if result[name].count(before) != 1:
                raise ValueError("Unexpected original model graph migration source")
            result[name] = result[name].replace(before, after)
    return result


def replacement_sql(name: str, before: str, after: str) -> str:
    # Names and bodies come only from the fixed historical migration literals.
    # Compare the whole installed source before preserving its OID/owner/trigger.
    return f"""
    DO $migration$ DECLARE definition text; original text;
    BEGIN
        SELECT pg_get_functiondef(p.oid),p.prosrc INTO definition,original
            FROM pg_proc p WHERE p.oid='public.{name}()'::regprocedure;
        IF original IS DISTINCT FROM $before${before}$before$ THEN
            RAISE EXCEPTION 'Unexpected original model decision or preparation graph';
        END IF;
        EXECUTE replace(definition,$before${before}$before$,$after${after}$after$);
    END $migration$;
    """  # noqa: S608 -- fixed names and literal historical function bodies


def _execute(sql: str) -> None:
    if context.is_offline_mode():
        op.execute(sql)
    else:
        connection: Any = op.get_bind().connection
        connection.run_async(lambda conn: conn.execute(sql))


def upgrade() -> None:
    old, new = original_bodies(), updated_bodies()
    for name in old:
        _execute(replacement_sql(name, old[name], new[name]))


def downgrade() -> None:
    _execute(DOWNGRADE_GUARD)
    old, new = original_bodies(), updated_bodies()
    for name in old:
        _execute(replacement_sql(name, new[name], old[name]))
