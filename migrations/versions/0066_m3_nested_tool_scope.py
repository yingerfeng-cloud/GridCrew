"""Read a nested Tool tenant from its existing typed reference scope."""

from importlib import import_module

revision = "0066_m3_nested_tool_scope"
down_revision = "0065_m3_readable_artifact_graph"
branch_labels = None
depends_on = None

FUNCTION = "gridcrew_capability_registration_graph"
OLD_TENANT = "NEW.snapshot->'tool'->>'tenant_id'"
NEW_TENANT = "NEW.snapshot->'tool'->'scope'->>'tenant_id'"
DOWNGRADE_GUARD = """
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM public.tool_calls WHERE parent_skill_run_id IS NOT NULL) THEN
        RAISE EXCEPTION 'typed nested Tool history prevents downgrade' USING ERRCODE='23514';
    END IF;
END $$;
"""


def original_bodies() -> dict[str, str]:
    ddl = import_module("migrations.versions.0039_m3_nested_tools").DDL
    body: str = (
        ddl.split("FUNCTION " + FUNCTION + "()", 1)[1].split("AS $$", 1)[1].split("$$;", 1)[0]
    )
    if body.count(OLD_TENANT) != 1:
        raise ValueError("Unexpected original nested Tool graph")
    return {FUNCTION: body}


def updated_bodies() -> dict[str, str]:
    return {name: body.replace(OLD_TENANT, NEW_TENANT) for name, body in original_bodies().items()}


def upgrade() -> None:
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    old, new = original_bodies(), updated_bodies()
    helper._execute(helper.replacement_sql(FUNCTION, old[FUNCTION], new[FUNCTION]))


def downgrade() -> None:
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    helper._execute(DOWNGRADE_GUARD)
    old, new = original_bodies(), updated_bodies()
    helper._execute(helper.replacement_sql(FUNCTION, new[FUNCTION], old[FUNCTION]))
