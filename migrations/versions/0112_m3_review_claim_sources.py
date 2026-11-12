"""Add the existing review work product to two exact normal-case source lists."""

from importlib import import_module

revision = "0112_m3_review_claim_sources"
down_revision = "0111_m3_delivery_review"
branch_labels = None
depends_on = None

PREVIOUS = import_module("migrations.versions.0067_m3_runtime_input_bindings")
FUNCTION = PREVIOUS.FUNCTION
PROFILE_PIN = (
    '{"profile_key":"gridcrew.m3.synthetic.runtime-bindings.review-claims.v2",'
    '"checksum":"cea394bff04f3a5d63dd09184ccdcb64f6dc845d8f1268560226f5fda4b3a4ab"}'
)
CLAIM_CASES = "'delivery_review-N02','delivery_review-N05'"
CLAIM_SOURCE = (
    '[{"fixture_key":"delivery.claim","version":1,'
    '"checksum":"1b03a10482ba82fa4afef8b85004de5638bcaba9515b3cea3690574cf0ed426b"}]'
)
PROFILE_GUARD = (
    """    IF r.snapshot ? 'runtime_bindings' AND r.snapshot->'runtime_bindings'
        NOT IN ('"""
    + PREVIOUS.PROFILE_PIN
    + "'::jsonb,'"
    + PROFILE_PIN
    + """'::jsonb) THEN
        RAISE EXCEPTION 'evaluation runtime input binding profile is not recognized'
            USING ERRCODE='23514';
    END IF;
"""
)
CLAIM_CONDITION = (
    "r.snapshot->'runtime_bindings'='"
    + PROFILE_PIN
    + "'::jsonb AND c->>'case_id' IN ("
    + CLAIM_CASES
    + ")"
)
SOURCE = (
    "CASE WHEN "
    + CLAIM_CONDITION
    + " THEN ("
    + PREVIOUS.OLD_SOURCE
    + ")||'"
    + CLAIM_SOURCE
    + "'::jsonb ELSE "
    + PREVIOUS.NEW_SOURCE
    + " END"
)
PIN_CHECK = PREVIOUS.NEW_PIN_CHECK.replace(
    "c->>'case_id' IN (" + PREVIOUS.PUBLICATION_CASES + ")",
    "(c->>'case_id' IN (" + PREVIOUS.PUBLICATION_CASES + ") OR (" + CLAIM_CONDITION + "))",
)
DOWNGRADE_GUARD = """
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM public.evaluation_runs
        WHERE snapshot->'runtime_bindings'->>'profile_key'=
            'gridcrew.m3.synthetic.runtime-bindings.review-claims.v2') THEN
        RAISE EXCEPTION 'review claim input history prevents downgrade' USING ERRCODE='23514';
    END IF;
END $$;
"""


def original_body() -> str:
    return str(PREVIOUS.updated_body())


def updated_body() -> str:
    body = original_body()
    for before, after in (
        (PREVIOUS.PROFILE_GUARD, PROFILE_GUARD),
        (PREVIOUS.NEW_SOURCE, SOURCE),
        (PREVIOUS.NEW_PIN_CHECK, PIN_CHECK),
    ):
        if body.count(before) != 1:
            raise ValueError("Unexpected current evaluation source graph")
        body = body.replace(before, after, 1)
    return body


def upgrade() -> None:
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    helper._execute(helper.replacement_sql(FUNCTION, original_body(), updated_body()))


def downgrade() -> None:
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    helper._execute(DOWNGRADE_GUARD)
    helper._execute(helper.replacement_sql(FUNCTION, updated_body(), original_body()))
