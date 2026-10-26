"""Admit exact File V2 dispatches and delivery V3 on the original result graph."""

from importlib import import_module

revision = "0075_m3_file_v2_result_graph"
down_revision = "0074_m3_typed_structure_suite"
branch_labels = None
depends_on = None

FILE_BINDING_V1 = "gridcrew.m3.artifact.inspect.tool.v1"
FILE_BINDING_V2 = "gridcrew.m3.artifact.inspect.tool.v2"
DISPATCH = "gridcrew_file_tool_dispatch_graph"
RESULT = "gridcrew_file_tool_result_dispatch"
DELIVERY = "gridcrew_task_agent_delivery_graph"
OLD_DISPATCH = "NEW.created_by::text,root.request_hash,'" + FILE_BINDING_V1 + "')"
NEW_DISPATCH = """NEW.created_by::text,root.request_hash,
           CASE WHEN body->>'binding_id'='gridcrew.m3.artifact.inspect.tool.v2'
                AND (body->'schema_version')::text='2'
             THEN 'gridcrew.m3.artifact.inspect.tool.v2'
             ELSE 'gridcrew.m3.artifact.inspect.tool.v1' END)"""
OLD_RESULT = "IF definition->>'binding_id'='" + FILE_BINDING_V1 + "' AND NOT EXISTS ("
NEW_RESULT = """IF definition->>'binding_id' IN (
        'gridcrew.m3.artifact.inspect.tool.v1','gridcrew.m3.artifact.inspect.tool.v2'
    ) AND NOT EXISTS ("""
OLD_RESULT_BINDING = "          AND d.body->'native_attempt'=NEW.body->'native_attempt'"
NEW_RESULT_BINDING = """          AND d.body->>'binding_id'=definition->>'binding_id'
          AND d.body->'native_attempt'=NEW.body->'native_attempt'"""
OLD_DELIVERY = """OR operation.external_receipt->'content_summary'->>'profile' IS DISTINCT FROM
          'gridcrew.task.agent.delivery.v1'"""
NEW_DELIVERY = """OR COALESCE(operation.external_receipt->'content_summary'->>'profile','') NOT IN (
          'gridcrew.task.agent.delivery.v1','gridcrew.task.agent.delivery.v2',
          'gridcrew.task.agent.delivery.v3')"""
DOWNGRADE_GUARD = """
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM public.file_tool_dispatches
        WHERE body->>'binding_id'='gridcrew.m3.artifact.inspect.tool.v2')
       OR EXISTS (SELECT 1 FROM public.activity_operations
        WHERE operation_type='agent_delivery' AND
          external_receipt->'content_summary'->>'profile' IN (
            'gridcrew.task.agent.delivery.v2','gridcrew.task.agent.delivery.v3')) THEN
        RAISE EXCEPTION 'File V2 result or versioned delivery history prevents downgrade'
            USING ERRCODE='23514';
    END IF;
END $$;
"""


def original_bodies() -> dict[str, str]:
    ddl = import_module("migrations.versions.0041_m3_file_tool_dispatches").DDL
    bodies = {
        name: ddl.split("FUNCTION " + name + "()", 1)[1].split("AS $$", 1)[1].split("$$;", 1)[0]
        for name in (DISPATCH, RESULT)
    }
    bodies[DELIVERY] = import_module(
        "migrations.versions.0065_m3_readable_artifact_graph"
    ).updated_bodies()[DELIVERY]
    return bodies


def updated_bodies() -> dict[str, str]:
    bodies = original_bodies()
    for name, replacements in (
        (DISPATCH, ((OLD_DISPATCH, NEW_DISPATCH),)),
        (RESULT, ((OLD_RESULT, NEW_RESULT), (OLD_RESULT_BINDING, NEW_RESULT_BINDING))),
        (DELIVERY, ((OLD_DELIVERY, NEW_DELIVERY),)),
    ):
        for old, new in replacements:
            if bodies[name].count(old) != 1:
                raise ValueError("Unexpected original File result or delivery graph")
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
