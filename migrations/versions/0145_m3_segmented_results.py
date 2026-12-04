"""Bind evaluation result cases to their actual source Run and frozen selection."""

from importlib import import_module

import sqlalchemy as sa
from alembic import op

revision = "0145_m3_segmented_results"
down_revision = "0144_m3_release_final"
branch_labels = None
depends_on = None

BASE = import_module("migrations.versions.0045_m3_evaluation_results")
LEGACY_GRAPH = BASE.GRAPH_DDL.split("CREATE CONSTRAINT TRIGGER", 1)[0].replace(
    "CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1
)

START_SELECTION = r"""
CREATE FUNCTION gridcrew_evaluation_case_start_selection() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    original jsonb;
    required boolean;
BEGIN
    SELECT snapshot INTO original FROM evaluation_runs
        WHERE (tenant_id,id)=(NEW.tenant_id,NEW.run_id);
    required := CASE WHEN original ? 'supplement' THEN
        COALESCE(original#>'{supplement,pending}' @>
            jsonb_build_array(jsonb_build_object('round',NEW.round_number,'case_id',NEW.case_id)),
            FALSE)
        ELSE TRUE
    END;
    IF original IS NULL OR NEW.start_required IS DISTINCT FROM required THEN
        RAISE EXCEPTION 'case start differs from its frozen evaluation selection'
            USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
"""

SOURCE_CHECK = r"""
CREATE FUNCTION gridcrew_evaluation_result_sources(
    result evaluation_results, anchor evaluation_runs
) RETURNS boolean LANGUAGE plpgsql STABLE AS $$
DECLARE
    windows jsonb := result.document->'source_windows';
    previous jsonb;
    manifest jsonb;
BEGIN
    IF windows IS NULL THEN
        RETURN anchor.snapshot->>'supplement_sources_checksum' IS NULL
            AND anchor.snapshot->'supplement' IS NULL
            AND result.summary->'source_runs' IS NULL
            AND NOT EXISTS (
                SELECT 1 FROM evaluation_case_results c
                WHERE (c.tenant_id,c.result_id)=(result.tenant_id,result.id)
                    AND c.run_id<>anchor.id
            );
    END IF;
    IF jsonb_typeof(windows) IS DISTINCT FROM 'array' THEN RETURN FALSE; END IF;
    SELECT jsonb_agg(w ORDER BY n) FILTER (WHERE w->>'run_id'<>anchor.id::text),
        jsonb_agg(jsonb_build_object(
            'run_id', w->'run_id', 'run_checksum', w->'run_checksum'
        ) ORDER BY n)
    INTO previous, manifest FROM jsonb_array_elements(windows) WITH ORDINALITY AS s(w,n);
    RETURN jsonb_array_length(windows)>=2 AND previous IS NOT NULL
        AND anchor.snapshot->>'supplement_sources_checksum' IS NOT DISTINCT FROM
            encode(sha256(convert_to(gridcrew_m3_canonical_json(previous),'UTF8')), 'hex')
        AND anchor.snapshot#>'{supplement,sources}' IS NOT DISTINCT FROM previous
        AND anchor.snapshot#>'{supplement,pending}' IS NOT DISTINCT FROM (
            SELECT jsonb_agg(jsonb_build_object('round', c.round_number, 'case_id', c.case_id)
                             ORDER BY c.round_number, c.case_id COLLATE "C")
            FROM evaluation_case_results c
            WHERE (c.tenant_id,c.result_id,c.run_id)=(result.tenant_id,result.id,anchor.id)
        )
        AND result.document->'correction' IS NULL AND result.document->'segments' IS NULL
        AND result.summary->'source_runs' IS NOT DISTINCT FROM manifest
        AND (SELECT count(DISTINCT w->>'run_id') FROM jsonb_array_elements(windows) AS s(w)) =
            jsonb_array_length(windows)
        AND (SELECT count(*) FROM jsonb_array_elements(windows) AS s(w)
            WHERE w->>'run_id'=anchor.id::text
            AND w->>'journal_collection_id'=result.journal_collection_id::text)=1
        AND NOT EXISTS (
            SELECT 1 FROM jsonb_array_elements(windows) AS s(w)
            LEFT JOIN evaluation_runs src ON (src.tenant_id,src.id)=
                (result.tenant_id,(w->>'run_id')::uuid)
            LEFT JOIN evidence closing ON closing.tenant_id=result.tenant_id
                AND closing.source_kind='evaluation_journal_closing_v1'
                AND closing.request_id=w->>'journal_collection_id'
            WHERE src.id IS NULL OR src.checksum IS DISTINCT FROM w->>'run_checksum'
                OR (src.snapshot - ARRAY['run_id','journal_opening','privacy_opening',
                        'supplement_sources_checksum','supplement'])
                    IS DISTINCT FROM
                    (anchor.snapshot - ARRAY['run_id','journal_opening','privacy_opening',
                        'supplement_sources_checksum','supplement'])
                OR closing.id IS NULL OR closing.verification_status<>'verified'
                OR (closing.organization_id,closing.workspace_id)
                    IS DISTINCT FROM (result.organization_id,result.workspace_id)
                OR closing.verification_details#>>'{receipt,run_id}' IS DISTINCT FROM src.id::text
                OR closing.verification_details#>>'{receipt,run_checksum}'
                    IS DISTINCT FROM src.checksum
                OR closing.verification_details#>>'{receipt,collection_id}'
                    IS DISTINCT FROM w->>'journal_collection_id'
                OR (src.id<>anchor.id AND closing.created_at>anchor.created_at)
                OR NOT EXISTS (SELECT 1 FROM evaluation_case_results c
                    WHERE (c.tenant_id,c.result_id,c.run_id)=(result.tenant_id,result.id,src.id))
        )
        AND NOT EXISTS (
            SELECT 1 FROM evaluation_case_results c
            JOIN evaluation_case_tasks src ON (src.tenant_id,src.run_id,src.task_id)=
                (c.tenant_id,c.run_id,c.task_id)
            LEFT JOIN evaluation_case_tasks target
                ON (target.tenant_id,target.run_id,target.round_number,target.case_id)=
                    (c.tenant_id,anchor.id,c.round_number,c.case_id)
            WHERE (c.tenant_id,c.result_id)=(result.tenant_id,result.id)
                AND (src.input_digest IS DISTINCT FROM target.input_digest
                    OR NOT EXISTS (SELECT 1 FROM jsonb_array_elements(windows) AS s(w)
                        WHERE w->>'run_id'=c.run_id::text))
        );
END $$;
"""

GRAPH = LEGACY_GRAPH.replace(
    "OR r.request_key IS DISTINCT FROM btrim(r.request_key)",
    "OR NOT gridcrew_evaluation_result_sources(r, original)\n"
    "       OR r.request_key IS DISTINCT FROM btrim(r.request_key)",
    1,
).replace(
    "c.body->>'run_id' IS DISTINCT FROM r.run_id::text OR c.body->>'run_checksum' IS DISTINCT\n"
    "              FROM r.run_checksum",
    "c.body->>'run_id' IS DISTINCT FROM c.run_id::text OR c.body->>'run_checksum' IS DISTINCT\n"
    "              FROM (SELECT checksum FROM evaluation_runs s\n"
    "                    WHERE (s.tenant_id,s.id)=(c.tenant_id,c.run_id))",
    1,
)


def upgrade() -> None:
    if "gridcrew_evaluation_result_sources(r, original)" not in GRAPH or (
        "c.body->>'run_id' IS DISTINCT FROM c.run_id::text" not in GRAPH
    ):
        raise ValueError("Unexpected original evaluation result graph")
    op.add_column(
        "evaluation_case_tasks",
        sa.Column("start_required", sa.Boolean(), server_default=sa.true(), nullable=False),
    )
    op.execute(START_SELECTION)
    op.execute("""
        CREATE TRIGGER evaluation_case_start_selection
            BEFORE INSERT ON evaluation_case_tasks FOR EACH ROW
            EXECUTE FUNCTION gridcrew_evaluation_case_start_selection();
    """)
    op.drop_constraint(
        "fk_evaluation_case_result_collection", "evaluation_case_results", type_="foreignkey"
    )
    op.create_foreign_key(
        "fk_evaluation_case_result_collection",
        "evaluation_case_results",
        "evaluation_results",
        ["tenant_id", "result_id"],
        ["tenant_id", "id"],
    )
    op.execute(SOURCE_CHECK)
    op.execute(GRAPH)


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM evaluation_runs WHERE snapshot ? 'supplement_sources_checksum')
                OR EXISTS (SELECT 1 FROM evaluation_results WHERE document ? 'source_windows')
            THEN RAISE EXCEPTION 'supplemental history exists; use a forward repair';
            END IF;
        END $$;
    """)
    op.execute(LEGACY_GRAPH)
    op.execute(
        "DROP FUNCTION gridcrew_evaluation_result_sources(evaluation_results, evaluation_runs)"
    )
    op.execute("DROP TRIGGER evaluation_case_start_selection ON evaluation_case_tasks")
    op.execute("DROP FUNCTION gridcrew_evaluation_case_start_selection()")
    op.drop_column("evaluation_case_tasks", "start_required")
    op.drop_constraint(
        "fk_evaluation_case_result_collection", "evaluation_case_results", type_="foreignkey"
    )
    op.create_foreign_key(
        "fk_evaluation_case_result_collection",
        "evaluation_case_results",
        "evaluation_results",
        ["tenant_id", "result_id", "run_id"],
        ["tenant_id", "id", "run_id"],
    )
