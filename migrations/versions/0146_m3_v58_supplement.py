"""Authorize one V58 N03-first supplement with its independently verified source."""

# ruff: noqa: S608 -- only frozen deployment identities enter the SQL below.
from importlib import import_module

from alembic import op

revision = "0146_m3_v58_supplement"
down_revision = "0145_m3_segmented_results"
branch_labels = None
depends_on = None

PREVIOUS = import_module("migrations.versions.0145_m3_segmented_results")
FIRST = import_module("migrations.versions.0144_m3_release_final")
BASIS = import_module("migrations.versions.0137_m3_withdrawal_retest")
BASE = FIRST.BASE
STAGE = (
    "gridcrew.server.m3.adr017.file-release-supplement.v1",
    "file_release_supplement",
    "e5d43d5a-9625-59c0-a82b-2ed00c2331ba",
)
ORIGINAL = FIRST.STAGE[2]
RUN = STAGE[2]
ORIGINAL_CHECKSUM = "9aeb615bd58eb524debae3c70764a7b3adb08a86d24bb28a8b9dcc9ea75b71b9"
SOURCES = "189553bd30134c8565d016a6b7ac79060881fb9fa316563a2568986312540e4e"
PASSED = "bd25b377f27957a313b764e20a7741204f6caa07ffb8016c80183a3331775b90"
VERIFIER = "ff0cbd5b84aacf4ea1fdfde10ea759fcdabaaab75e334d00032b3fbcd2246b39"
IDS = ", ".join(f"'{identity}'" for identity in BASE.identities(STAGE[0]))
SLOTS = FIRST.SLOTS.replace("\n$$;", ", " + BASE.slot_values(*STAGE[:2]) + "\n$$;")
SCOPED = BASIS.SCOPED.replace(
    "AND ((w.run_id IS NOT NULL)",
    f"AND ((r.id='{RUN}')=(s.source='{STAGE[0]}'))\n          AND ((w.run_id IS NOT NULL)",
    1,
).replace(
    "c.case_id=CASE WHEN w.run_id IS NULL THEN",
    f"c.case_id=CASE WHEN r.id='{RUN}' THEN 'file_verify-N03' WHEN w.run_id IS NULL THEN",
    1,
)

EQUIVALENT = f"""
CREATE FUNCTION gridcrew_v58_supplement_source(src evaluation_runs, target evaluation_runs)
RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT COALESCE(src.id='{ORIGINAL}' AND src.checksum='{ORIGINAL_CHECKSUM}'
        AND target.id='{RUN}' AND target.tenant_id=src.tenant_id
        AND target.requested_by=src.requested_by
        AND (src.snapshot - ARRAY['run_id','journal_opening','privacy_opening',
                'supplement_sources_checksum','supplement','rules','suite_version',
                'suite_checksum','configuration_checksum'])
              = (target.snapshot - ARRAY['run_id','journal_opening','privacy_opening',
                'supplement_sources_checksum','supplement','rules','suite_version',
                'suite_checksum','configuration_checksum'])
        AND ((src.snapshot->'rules') - ARRAY['observer_code','privacy_witness_verifier_checksum'])
              = ((target.snapshot->'rules')
                    - ARRAY['observer_code','privacy_witness_verifier_checksum'])
        AND EXISTS (
            SELECT 1 FROM suite_versions a JOIN suite_versions b USING (tenant_id,suite_id)
            WHERE a.tenant_id=src.tenant_id AND a.suite_id=src.suite_id
                AND a.version=src.suite_version
                AND a.checksum=src.snapshot->>'suite_checksum'
                AND b.version=target.suite_version AND b.version>a.version
                AND b.checksum=target.snapshot->>'suite_checksum'
                AND a.snapshot->'rules'=src.snapshot->'rules'
                AND b.snapshot->'rules'=target.snapshot->'rules'
                AND (a.snapshot - ARRAY['version','rules'])=(b.snapshot - ARRAY['version','rules'])
        ), FALSE)
$$;

CREATE FUNCTION gridcrew_v58_supplement_registration() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.snapshot->>'supplement_sources_checksum' IS DISTINCT FROM '{SOURCES}'
        OR encode(sha256(convert_to(gridcrew_m3_canonical_json(
              NEW.snapshot#>'{{supplement,sources}}'),'UTF8')), 'hex') IS DISTINCT FROM '{SOURCES}'
        OR jsonb_array_length(NEW.snapshot#>'{{supplement,pending}}') IS DISTINCT FROM 164
        OR NOT COALESCE(NEW.snapshot#>'{{supplement,pending}}'
              @> jsonb_build_array(jsonb_build_object('round',1,'case_id','file_verify-N03')),
              FALSE)
        OR NOT EXISTS (SELECT 1 FROM evaluation_runs src
            WHERE (src.tenant_id,src.id)=(NEW.tenant_id,'{ORIGINAL}')
              AND gridcrew_v58_supplement_source(src, NEW))
    THEN RAISE EXCEPTION 'V58 supplement registration differs from the approved source and scope'
        USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER v58_supplement_registration BEFORE INSERT ON evaluation_runs FOR EACH ROW
    WHEN (NEW.id='{RUN}') EXECUTE FUNCTION gridcrew_v58_supplement_registration();
"""

OLD_CONFIGURATION = """OR (src.snapshot - ARRAY['run_id','journal_opening','privacy_opening',
                        'supplement_sources_checksum','supplement'])
                    IS DISTINCT FROM
                    (anchor.snapshot - ARRAY['run_id','journal_opening','privacy_opening',
                        'supplement_sources_checksum','supplement'])"""
SOURCE_CHECK = (
    PREVIOUS.SOURCE_CHECK.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)
    .replace(
        OLD_CONFIGURATION,
        f"OR (({OLD_CONFIGURATION[3:]}) AND NOT gridcrew_v58_supplement_source(src,anchor))",
        1,
    )
    .replace(
        "AND result.document->'correction' IS NULL",
        f"""AND (anchor.id<>'{RUN}' OR (
            anchor.snapshot->>'supplement_sources_checksum'='{SOURCES}'
            AND (SELECT encode(sha256(convert_to(gridcrew_m3_canonical_json(jsonb_agg(
                    encode(sha256(convert_to(gridcrew_m3_canonical_json(c.body),'UTF8')), 'hex')
                    ORDER BY c.round_number, c.case_id COLLATE "C")),'UTF8')), 'hex')
                FROM evaluation_case_results c
                WHERE (c.tenant_id,c.result_id,c.run_id)=(result.tenant_id,result.id,'{ORIGINAL}'))
                IS NOT DISTINCT FROM '{PASSED}'
        ))
        AND result.document->'correction' IS NULL""",
        1,
    )
)
GRAPH = PREVIOUS.GRAPH.replace(
    "c.body->>'verifier_checksum' IS DISTINCT FROM r.document->>'verifier_checksum'",
    f"""c.body->>'verifier_checksum' IS DISTINCT FROM CASE
              WHEN (r.run_id,c.run_id)=('{RUN}'::uuid,'{ORIGINAL}'::uuid) THEN '{VERIFIER}'
              ELSE r.document->>'verifier_checksum' END""",
    1,
)


def upgrade() -> None:
    assert OLD_CONFIGURATION in PREVIOUS.SOURCE_CHECK and VERIFIER in GRAPH
    assert SLOTS != FIRST.SLOTS and SCOPED != BASIS.SCOPED
    opening = import_module("migrations.versions.0130_m3_scope_retest").opening
    BASE.DDL._execute(f"""
        {SLOTS}
        {SCOPED}
        {opening(STAGE, FIRST.STAGE)}
        {EQUIVALENT}
        CREATE TRIGGER trg_m3_release_supplement_immutable BEFORE UPDATE OR DELETE ON evidence
        FOR EACH ROW WHEN (OLD.id IN ({IDS})) EXECUTE FUNCTION gridcrew_first_business_immutable();
    """)
    op.execute(SOURCE_CHECK)
    op.execute(GRAPH)


def downgrade() -> None:
    BASE.DDL._execute(f"""
        DO $$ BEGIN IF EXISTS (SELECT 1 FROM evidence WHERE id IN ({IDS}))
            OR EXISTS (SELECT 1 FROM evaluation_runs WHERE id='{RUN}') THEN
            RAISE EXCEPTION 'preserve the approved V58 supplement' USING ERRCODE='23514';
        END IF; END $$;
        DROP TRIGGER trg_m3_release_supplement_immutable ON evidence;
        DROP TRIGGER trg_m3_file_release_supplement ON evidence;
        {BASIS.SCOPED}
        {FIRST.SLOTS}
    """)
    op.execute(PREVIOUS.GRAPH)
    op.execute(PREVIOUS.SOURCE_CHECK.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1))
    op.execute("DROP TRIGGER v58_supplement_registration ON evaluation_runs")
    op.execute("DROP FUNCTION gridcrew_v58_supplement_registration()")
    op.execute("DROP FUNCTION gridcrew_v58_supplement_source(evaluation_runs, evaluation_runs)")
