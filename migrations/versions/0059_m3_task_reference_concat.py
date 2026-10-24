"""Parenthesize the source-array read in the original Task preparation graph."""

from typing import Any

from alembic import context, op

revision = "0059_m3_task_reference_concat"
down_revision = "0058_m3_evaluation_human_inputs"
branch_labels = None
depends_on = None

OLD_REFERENCE = "jsonb_build_array(t.input_manifest->'goal_input') || t.input_manifest->'sources'"
NEW_REFERENCE = "jsonb_build_array(t.input_manifest->'goal_input') || (t.input_manifest->'sources')"


def _execute(sql: str) -> None:
    if context.is_offline_mode():
        op.execute(sql)
    else:
        connection: Any = op.get_bind().connection
        connection.run_async(lambda conn: conn.execute(sql))


def replace_reference(before: str, after: str) -> str:
    # Only constants from this migration enter the DDL. An unexpected prior
    # function cannot silently lose any Task, scope, run, input or funding check.
    return f"""
    DO $migration$ DECLARE definition text;
    BEGIN
        SELECT pg_get_functiondef('gridcrew_task_agent_preparation_graph()'::regprocedure)
            INTO definition;
        IF (length(definition)-length(replace(definition,$before${before}$before$,'')))
            /length($before${before}$before$) <> 1 THEN
            RAISE EXCEPTION 'Task preparation reference graph has an unexpected source';
        END IF;
        EXECUTE replace(definition,$before${before}$before$,$after${after}$after$);
    END $migration$;
    """


def upgrade() -> None:
    _execute(replace_reference(OLD_REFERENCE, NEW_REFERENCE))


def downgrade() -> None:
    _execute("""
    DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM activity_operations WHERE operation_type='task_agent_prepare'
            OR external_receipt->>'profile'='gridcrew.task.agent.preparation.v1') THEN
            RAISE EXCEPTION 'Task preparation history prevents restoring the invalid reference read'
                USING ERRCODE='23514';
        END IF;
    END $$;
    """)
    _execute(replace_reference(NEW_REFERENCE, OLD_REFERENCE))
