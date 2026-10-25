"""Align bounded, non-executable M3 data reads with M1's explicit unscanned state."""

from importlib import import_module

revision = "0065_m3_readable_artifact_graph"
down_revision = "0064_m3_qwen38_primary"
branch_labels = None
depends_on = None

OLD_SCAN = "v.scan_status='clean'"
NEW_SCAN = "v.scan_status IN ('not_scanned','clean')"
SOURCES = (
    ("0040_m3_capability_results", "gridcrew_capability_result_graph", 1),
    ("0043_m3_document_transport", "gridcrew_document_transport_graph", 1),
    ("0044_m3_task_agent_delivery", "gridcrew_task_agent_delivery_graph", 2),
)

DOWNGRADE_HISTORY_QUERY = """
        SELECT 1 FROM public.skill_run_results r JOIN public.artifact_versions v
          ON (v.tenant_id,v.artifact_id,v.version)=
             (r.tenant_id,r.output_artifact_id,r.output_artifact_version)
          WHERE v.scan_status='not_scanned'
        UNION ALL
        SELECT 1 FROM public.tool_call_results r JOIN public.artifact_versions v
          ON (v.tenant_id,v.artifact_id,v.version)=
             (r.tenant_id,r.output_artifact_id,r.output_artifact_version)
          WHERE v.scan_status='not_scanned'
        UNION ALL
        SELECT 1 FROM public.document_transport_observations r JOIN public.artifact_versions v
          ON (v.tenant_id,v.artifact_id,v.version)=
             (r.tenant_id,r.raw_artifact_id,r.raw_artifact_version)
          WHERE v.scan_status='not_scanned'
        UNION ALL
        SELECT 1 FROM public.evidence e JOIN public.artifact_versions v
          ON v.tenant_id=e.tenant_id
          WHERE e.source_kind='task_agent_delivery_v1' AND v.scan_status='not_scanned' AND (
            (v.artifact_id::text,v.version::text)=(
                e.verification_details#>>'{source,artifact_id}',
                e.verification_details#>>'{source,artifact_version}')
            OR (v.artifact_id::text,v.version::text)=(
                e.verification_details#>>'{output,artifact_id}',
                e.verification_details#>>'{output,artifact_version}')
          )
"""
DOWNGRADE_GUARD = (
    """
DO $$ BEGIN
    IF EXISTS (
"""
    + DOWNGRADE_HISTORY_QUERY
    + """
    ) THEN
        RAISE EXCEPTION 'unscanned M3 data-read history prevents downgrade' USING ERRCODE='23514';
    END IF;
END $$;
"""
)


def original_bodies() -> dict[str, str]:
    bodies: dict[str, str] = {}
    for module, name, count in SOURCES:
        ddl = import_module("migrations.versions." + module).DDL
        body: str = (
            ddl.split("FUNCTION " + name + "()", 1)[1].split("AS $$", 1)[1].split("$$;", 1)[0]
        )
        if body.count(OLD_SCAN) != count:
            raise ValueError("Unexpected original M3 data-read graph")
        bodies[name] = body
    return bodies


def updated_bodies() -> dict[str, str]:
    return {name: body.replace(OLD_SCAN, NEW_SCAN) for name, body in original_bodies().items()}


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
