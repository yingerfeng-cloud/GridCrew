"""Match the frozen Run's human assignments when checking each evaluation Task."""

from typing import Any

from alembic import context, op

revision = "0058_m3_evaluation_human_inputs"
down_revision = "0057_m3_qualified_task_purpose"
branch_labels = None
depends_on = None

OLD_MANIFEST = """manifest:=jsonb_build_object('schema_version',2,'purpose','evaluation',
            'employee_id',r.employee_id::text,
            'execution_principal_id',r.snapshot->>'execution_principal_id',
            'evaluation_context_id',r.evaluation_context_id::text,
            'goal_input',c->'goal_input','sources',expected_refs,
            'require_approval',frozen->(c->>'case_id')->'approval');"""
NEW_MANIFEST = """manifest:=gridcrew_evaluation_task_manifest(r.snapshot,c,expected_refs,
            (frozen->(c->>'case_id')->>'approval')::boolean);"""

HELPER = r"""
CREATE FUNCTION gridcrew_evaluation_task_manifest(
    snapshot jsonb, case_input jsonb, source_refs jsonb, approval boolean
) RETURNS jsonb LANGUAGE sql IMMUTABLE AS $$
    SELECT jsonb_build_object('schema_version',2,'purpose','evaluation',
        'employee_id',snapshot->>'employee_id',
        'execution_principal_id',snapshot->>'execution_principal_id',
        'evaluation_context_id',snapshot->>'evaluation_context_id',
        'goal_input',case_input->'goal_input','sources',source_refs,
        'require_approval',approval)
    || jsonb_strip_nulls(jsonb_build_object(
        'approver_principal_id',snapshot#>'{human_approval,approver_principal_id}',
        'escalation_principal_id',snapshot#>'{human_approval,escalation_principal_id}'));
$$;
"""


def _execute(sql: str) -> None:
    if context.is_offline_mode():
        op.execute(sql)
    else:
        connection: Any = op.get_bind().connection
        connection.run_async(lambda conn: conn.execute(sql))


def replace_manifest(before: str, after: str) -> str:
    # These are source constants, never caller input. Require the exact original
    # block once; all 60-case/180-Task/source/budget/dispatch checks stay intact.
    return f"""
    DO $migration$ DECLARE definition text;
    BEGIN
        SELECT pg_get_functiondef('gridcrew_evaluation_run_graph()'::regprocedure)
            INTO definition;
        IF (length(definition)-length(replace(definition,$before${before}$before$,'')))
            /length($before${before}$before$) <> 1 THEN
            RAISE EXCEPTION 'evaluation Task manifest guard has an unexpected source';
        END IF;
        EXECUTE replace(definition,$before${before}$before$,$after${after}$after$);
    END $migration$;
    """


def upgrade() -> None:
    _execute(HELPER)
    _execute(replace_manifest(OLD_MANIFEST, NEW_MANIFEST))


def downgrade() -> None:
    _execute("""
    DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM evaluation_runs WHERE snapshot->'human_approval' IS NOT NULL
            AND snapshot->'human_approval'<>'null'::jsonb) THEN
            RAISE EXCEPTION 'evaluation human-assignment history prevents downgrade'
                USING ERRCODE='23514';
        END IF;
    END $$;
    """)
    _execute(replace_manifest(NEW_MANIFEST, OLD_MANIFEST))
    _execute("DROP FUNCTION gridcrew_evaluation_task_manifest(jsonb,jsonb,jsonb,boolean);")
