"""Align the typed environment graph with its existing protected publication target."""

import ast
from importlib import import_module
from inspect import getsource
from typing import Any

from alembic import context, op

revision = "0068_m3_publication_environment"
down_revision = "0067_m3_runtime_input_bindings"
branch_labels = None
depends_on = None

FUNCTION = "gridcrew_check_environment_snapshot"
SIGNATURE = "public." + FUNCTION + "(uuid,uuid,integer,boolean)"
READ_BINDING = "gridcrew.m3.synthetic.documents.connector.v1"
READ_PROFILE = "gridcrew.synthetic.documents.http.v1"
PUBLICATION_BINDING = "gridcrew.m3.synthetic.document-publish.connector.v1"
PUBLICATION_PROFILE = "gridcrew.synthetic.document-publication.http.v1"

OLD_PAIR = """OR target->>'binding_id' IS DISTINCT FROM
                    'gridcrew.m3.synthetic.documents.connector.v1'
                OR target->>'binding_id' IS DISTINCT FROM dep->>'binding_id'
                OR target->>'protocol_profile' IS DISTINCT FROM
                    'gridcrew.synthetic.documents.http.v1'"""
NEW_PAIR = """OR NOT (
                    (target->>'binding_id' IS NOT DISTINCT FROM
                        'gridcrew.m3.synthetic.documents.connector.v1'
                     AND target->>'protocol_profile' IS NOT DISTINCT FROM
                        'gridcrew.synthetic.documents.http.v1')
                    OR (target->>'binding_id' IS NOT DISTINCT FROM
                        'gridcrew.m3.synthetic.document-publish.connector.v1'
                     AND target->>'protocol_profile' IS NOT DISTINCT FROM
                        'gridcrew.synthetic.document-publication.http.v1'))
                OR target->>'binding_id' IS DISTINCT FROM dep->>'binding_id'
                OR (CASE WHEN target->>'protocol_profile'=
                    'gridcrew.synthetic.document-publication.http.v1' THEN
                    target_org IS NULL OR target_org IS DISTINCT FROM parent_org
                    OR target->>'credential_ref' IS DISTINCT FROM
                        'env:GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN'
                    OR r.credential_ref IS DISTINCT FROM
                        'env:GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN'
                ELSE false END)"""

OLD_TIMEOUT = "OR NOT (target->>'request_timeout_seconds')::integer BETWEEN 1 AND 60"
NEW_TIMEOUT = """OR (CASE WHEN target->>'protocol_profile'=
                    'gridcrew.synthetic.document-publication.http.v1' THEN
                    CASE WHEN jsonb_typeof(target->'request_timeout_seconds')
                            IS DISTINCT FROM 'number' THEN true
                        WHEN target->>'request_timeout_seconds' ~ '^[0-9]+$' THEN
                            (target->>'request_timeout_seconds')::numeric NOT BETWEEN 1 AND 30
                        ELSE true
                    END
                ELSE NOT (target->>'request_timeout_seconds')::integer BETWEEN 1 AND 60 END)"""

# Inspect every historical environment version, including its nested target,
# connector, and dependency descriptors. Standalone connectors predate this fix.
# A publication marker on either half is enough to make the old read-only body unsafe.
DOWNGRADE_GUARD = """
DO $$ BEGIN
    IF EXISTS (
        SELECT 1 FROM public.connector_environment_bindings history
        WHERE jsonb_path_exists(history.snapshot,
            '$.**.protocol_profile ? (@ == "gridcrew.synthetic.document-publication.http.v1")')
            OR jsonb_path_exists(history.snapshot,
            '$.**.binding_id ? (@ == "gridcrew.m3.synthetic.document-publish.connector.v1")')
    ) THEN
        RAISE EXCEPTION 'publication environment snapshot history prevents downgrade'
            USING ERRCODE='23514';
    END IF;
END $$;
"""


def _historical_ddl() -> str:
    migration = import_module("migrations.versions.0021_m3_environment_snapshot")
    tree = ast.parse(getsource(migration.upgrade))
    function = tree.body[0]
    if not isinstance(function, ast.FunctionDef):
        raise ValueError("Unexpected original environment upgrade function")
    literals: list[str] = []
    for statement in function.body:
        if (
            isinstance(statement, ast.Expr)
            and isinstance(statement.value, ast.Call)
            and isinstance(statement.value.func, ast.Name)
            and statement.value.func.id == "_execute"
            and len(statement.value.args) == 1
            and isinstance(statement.value.args[0], ast.Constant)
            and isinstance(statement.value.args[0].value, str)
        ):
            literals.append(statement.value.args[0].value)
    if len(literals) != 1:
        raise ValueError("Unexpected original environment upgrade literal")
    return literals[0]


def original_body() -> str:
    ddl = _historical_ddl()
    marker = "CREATE FUNCTION " + FUNCTION + "("
    if ddl.count(marker) != 1:
        raise ValueError("Unexpected original typed environment function")
    body = ddl.split(marker, 1)[1].split("AS $$", 1)[1].split("$$;", 1)[0]
    if body.count(OLD_PAIR) != 1 or body.count(OLD_TIMEOUT) != 1:
        raise ValueError("Unexpected original environment protocol pair or timeout")
    return body


def updated_body() -> str:
    return original_body().replace(OLD_PAIR, NEW_PAIR).replace(OLD_TIMEOUT, NEW_TIMEOUT)


def replacement_sql(before: str, after: str) -> str:
    # Whole installed prosrc must match the fixed historical literal before the
    # existing definition is reused, preserving its identity and all attributes.
    return f"""
    DO $migration$ DECLARE definition text; original text;
    BEGIN
        SELECT pg_get_functiondef(p.oid),p.prosrc INTO definition,original
            FROM pg_proc p WHERE p.oid='{SIGNATURE}'::regprocedure;
        IF original IS DISTINCT FROM $before${before}$before$ THEN
            RAISE EXCEPTION 'Unexpected original typed environment graph';
        END IF;
        EXECUTE replace(definition,$before${before}$before$,$after${after}$after$);
    END $migration$;
    """  # noqa: S608 -- fixed signature and literal historical function bodies


def _execute(sql: str) -> None:
    if context.is_offline_mode():
        op.execute(sql)
    else:
        connection: Any = op.get_bind().connection
        connection.run_async(lambda conn: conn.execute(sql))


def upgrade() -> None:
    _execute(replacement_sql(original_body(), updated_body()))


def downgrade() -> None:
    _execute(DOWNGRADE_GUARD)
    _execute(replacement_sql(updated_body(), original_body()))
