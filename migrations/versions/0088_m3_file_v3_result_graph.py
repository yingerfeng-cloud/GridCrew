"""Admit independent File V3 dispatches and delivery V4; preserve all current graph fences."""

from importlib import import_module
from typing import cast

revision = "0088_m3_file_v3_result_graph"
down_revision = "0087_m3_preview_registration"
branch_labels = None
depends_on = None

DISPATCH = "gridcrew_file_tool_dispatch_graph"
RESULT = "gridcrew_file_tool_result_dispatch"
DELIVERY = "gridcrew_task_agent_delivery_graph"
BASE = import_module("migrations.versions.0075_m3_file_v2_result_graph")
OLD_DISPATCH = BASE.NEW_DISPATCH
NEW_DISPATCH = OLD_DISPATCH.replace(
    "CASE WHEN body->>'binding_id'='gridcrew.m3.artifact.inspect.tool.v2'",
    """CASE WHEN body->>'binding_id'='gridcrew.m3.artifact.inspect.tool.v3'
                AND (body->'schema_version')::text='3'
             THEN 'gridcrew.m3.artifact.inspect.tool.v3'
             WHEN body->>'binding_id'='gridcrew.m3.artifact.inspect.tool.v2'""",
)
OLD_RESULT = BASE.NEW_RESULT
NEW_RESULT = OLD_RESULT.replace(
    "'gridcrew.m3.artifact.inspect.tool.v2'",
    "'gridcrew.m3.artifact.inspect.tool.v2','gridcrew.m3.artifact.inspect.tool.v3'",
)
OLD_DELIVERY = BASE.NEW_DELIVERY
NEW_DELIVERY = OLD_DELIVERY.replace(
    "'gridcrew.task.agent.delivery.v3')",
    "'gridcrew.task.agent.delivery.v3','gridcrew.task.agent.delivery.v4')",
)
DOWNGRADE_GUARD = """
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM public.file_tool_dispatches
        WHERE body->>'binding_id'='gridcrew.m3.artifact.inspect.tool.v3')
       OR EXISTS (SELECT 1 FROM public.activity_operations
        WHERE operation_type='agent_delivery' AND
          external_receipt->'content_summary'->>'profile'='gridcrew.task.agent.delivery.v4') THEN
        RAISE EXCEPTION 'File V3 result or delivery V4 history prevents downgrade'
            USING ERRCODE='23514';
    END IF;
END $$;
"""


def original_bodies() -> dict[str, str]:
    # 0076--0087 do not replace these three functions. The exact current bodies
    # are checked by replacement_sql before any CREATE OR REPLACE executes.
    return cast(dict[str, str], BASE.updated_bodies())


def updated_bodies() -> dict[str, str]:
    bodies = original_bodies()
    for name, old, new in (
        (DISPATCH, OLD_DISPATCH, NEW_DISPATCH),
        (RESULT, OLD_RESULT, NEW_RESULT),
        (DELIVERY, OLD_DELIVERY, NEW_DELIVERY),
    ):
        if old == new or bodies[name].count(old) != 1:
            raise ValueError("Unexpected current File result or delivery graph")
        bodies[name] = bodies[name].replace(old, new)
    return bodies


def upgrade() -> None:
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    old, new = original_bodies(), updated_bodies()
    for name in old:
        helper._execute(helper.replacement_sql(name, old[name], new[name]))


def downgrade() -> None:
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    helper._execute(DOWNGRADE_GUARD)
    old, new = original_bodies(), updated_bodies()
    for name in old:
        helper._execute(helper.replacement_sql(name, new[name], old[name]))
