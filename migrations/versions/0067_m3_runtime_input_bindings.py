"""Freeze the optional S09 publication source mapping without changing the corpus."""

from importlib import import_module

revision = "0067_m3_runtime_input_bindings"
down_revision = "0066_m3_nested_tool_scope"
branch_labels = None
depends_on = None

FUNCTION = "gridcrew_evaluation_run_graph"
PROFILE_KEY = "gridcrew.m3.synthetic.runtime-bindings.s09-publication.v1"
PROFILE_CHECKSUM = "117eef7ae610e2add69f7f750a3d34a276cee06098a0820cbe6f387b2c8e7254"
SOURCE_CHECKSUM = "6591746bc85a30f4a520c1edd4dcfdc72017c64bdaec9ed58be516912ebfbfec"
PROFILE_PIN = '{"profile_key":"' + PROFILE_KEY + '","checksum":"' + PROFILE_CHECKSUM + '"}'
PUBLICATION_CASES = "'source_cite-S09','file_verify-S09','delivery_review-S09'"
FIXED_SOURCE = '[{"fixture_key":"file.records","version":1,"checksum":"' + SOURCE_CHECKSUM + '"}]'

OLD_CONFIG = "    IF r.id IS NULL OR sv.suite_id IS NULL OR dv.dataset_id IS NULL"
PROFILE_GUARD = (
    """    IF r.snapshot ? 'runtime_bindings' AND r.snapshot->'runtime_bindings'
        IS DISTINCT FROM '"""
    + PROFILE_PIN
    + """'::jsonb THEN
        RAISE EXCEPTION 'evaluation runtime input binding profile is not recognized'
            USING ERRCODE='23514';
    END IF;
"""
)
OLD_SOURCE = "frozen->(c->>'case_id')->'sources'"
NEW_SOURCE = (
    """CASE WHEN r.snapshot ? 'runtime_bindings' AND c->>'case_id' IN ("""
    + PUBLICATION_CASES
    + ") THEN '"
    + FIXED_SOURCE
    + "'::jsonb ELSE "
    + OLD_SOURCE
    + " END"
)
OLD_PIN_CHECK = "            IF pin IS NULL THEN"
NEW_PIN_CHECK = (
    """            IF pin IS NULL OR (r.snapshot ? 'runtime_bindings'
                AND c->>'case_id' IN ("""
    + PUBLICATION_CASES
    + ") AND pin->>'checksum' IS DISTINCT FROM wanted->>'checksum') THEN"
)
DOWNGRADE_HISTORY_QUERY = "SELECT 1 FROM public.evaluation_runs WHERE snapshot ? 'runtime_bindings'"
DOWNGRADE_GUARD = (
    """
DO $$ BEGIN
    IF EXISTS ("""
    + DOWNGRADE_HISTORY_QUERY
    + """) THEN
        RAISE EXCEPTION 'runtime input binding history prevents downgrade' USING ERRCODE='23514';
    END IF;
END $$;
"""
)


def original_body() -> str:
    base = import_module("migrations.versions.0036_m3_evaluation_case_tasks")
    human = import_module("migrations.versions.0058_m3_evaluation_human_inputs")
    ddl = base.GRAPH_DDL.replace("__CASES__", base.FROZEN_CASES.replace("'", "''"))
    body: str = (
        ddl.split("FUNCTION " + FUNCTION + "()", 1)[1].split("AS $$", 1)[1].split("$$;", 1)[0]
    )
    if body.count(human.OLD_MANIFEST) != 1:
        raise ValueError("Unexpected original evaluation human assignment graph")
    return body.replace(human.OLD_MANIFEST, human.NEW_MANIFEST)


def updated_body() -> str:
    body = original_body()
    for before, after in (
        (OLD_CONFIG, PROFILE_GUARD + OLD_CONFIG),
        (OLD_SOURCE, NEW_SOURCE),
        (OLD_PIN_CHECK, NEW_PIN_CHECK),
    ):
        if body.count(before) != 1:
            raise ValueError("Unexpected original evaluation runtime input graph")
        body = body.replace(before, after)
    return body


def upgrade() -> None:
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    helper._execute(helper.replacement_sql(FUNCTION, original_body(), updated_body()))


def downgrade() -> None:
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    helper._execute(DOWNGRADE_GUARD)
    helper._execute(helper.replacement_sql(FUNCTION, updated_body(), original_body()))
