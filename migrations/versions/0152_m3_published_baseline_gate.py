"""Recognize the approved retained V58 proof in the V59 publication transaction."""

from importlib import import_module

revision = "0152_m3_published_baseline_gate"
down_revision = "0151_m3_v59_requalification"
branch_labels = None
depends_on = None

PRIOR = import_module("migrations.versions.0134_m3_usage_publication")
FUNCTION = PRIOR.FUNCTION

ORIGINAL = """OR source#>>'{comparison,baseline_freshness}' IS DISTINCT FROM
    'same_as_current_sources'"""
RETAINED_BASELINE = """(
    source#>>'{comparison,baseline_freshness}' = 'changed_since_collection'
    AND NEW.tenant_id = 'ad104a6e-62b5-5382-b8d9-68acd5bf958c'
    AND NEW.employee_id = '2460bf05-f93c-4ba1-b085-4d7cdd010c6e'
    AND NEW.release_id = 'f24ee6d6-b3da-4c29-9265-639b8334769a'
    AND r.id = '89b0805b-44bb-5aef-ad22-5f7bd60a66a0'
    AND b.id = 'c8699242-f098-5bf1-b1d4-88dfd83c763e'
    AND previous = '987f8c38-3fbe-50fd-b3ee-5a186d17cd7d'
    AND source#>'{comparison,baseline_publication}' = jsonb_build_object(
        'publication_id', previous::text,
        'operation_id', 'b45aef0c-b772-5ec7-8aac-5a001e2807de',
        'proof_checksum', '676566b79f6531cb5a7b9623fbe0feba4c03f76ec801e249d378915d5f24ac6b'
    )
    AND EXISTS (
        SELECT 1 FROM employee_release_publications p
        JOIN evaluation_gate_decisions g
          ON g.tenant_id=p.tenant_id AND g.id=p.evaluation_gate_id
        WHERE p.tenant_id=NEW.tenant_id AND p.employee_id=NEW.employee_id
          AND p.id=previous AND p.release_id='a96303c5-cacd-452e-9c25-f09c4ce4c3fa'
          AND p.operation_id='b45aef0c-b772-5ec7-8aac-5a001e2807de'
          AND g.publication_operation_id=p.operation_id AND g.decision='passed'
          AND g.source_checksum=NEW.source#>>'{comparison,baseline_publication,proof_checksum}'
          AND g.source->'evaluation'=NEW.source#>'{comparison,baseline}'
    )
)"""


def updated_body() -> str:
    body = str(PRIOR.updated_body())
    if body.count(ORIGINAL) != 1:
        raise ValueError("Unexpected source of the publication comparison gate")
    return body.replace(
        ORIGINAL,
        f"OR ({ORIGINAL.removeprefix('OR ')} AND NOT COALESCE({RETAINED_BASELINE}, false))",
    )


def upgrade() -> None:
    PRIOR.GUARD._execute(
        PRIOR.GUARD.replacement_sql(FUNCTION, PRIOR.updated_body(), updated_body())
    )


def downgrade() -> None:
    PRIOR.GUARD._execute(
        """
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM evaluation_gate_decisions WHERE decision='passed'
                AND source#>'{comparison,baseline_publication}' IS NOT NULL) THEN
                RAISE EXCEPTION 'retained baseline publication history prevents downgrade';
            END IF;
        END $$;
        """
    )
    PRIOR.GUARD._execute(
        PRIOR.GUARD.replacement_sql(FUNCTION, updated_body(), PRIOR.updated_body())
    )
