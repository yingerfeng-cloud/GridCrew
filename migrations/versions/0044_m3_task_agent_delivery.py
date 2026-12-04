"""Bind final Agent delivery Evidence, original operation and TaskDeliverable atomically."""

from typing import Any

from alembic import context, op

revision = "0044_m3_task_agent_delivery"
down_revision = "0043_m3_document_transport"
branch_labels = None
depends_on = None

DDL = r"""
CREATE UNIQUE INDEX uq_agent_delivery_task ON activity_operations (tenant_id,task_id)
    WHERE operation_type='agent_delivery';
CREATE UNIQUE INDEX uq_task_agent_delivery ON task_deliverables (tenant_id,task_id)
    WHERE relation_type='agent_result';

CREATE FUNCTION gridcrew_task_agent_delivery_graph() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    operation activity_operations%ROWTYPE;
    task tasks%ROWTYPE;
    body jsonb := NEW.verification_details;
BEGIN
    IF NEW.source_kind <> 'task_agent_delivery_v1' THEN RETURN NEW; END IF;
    SELECT * INTO operation FROM activity_operations WHERE
        (tenant_id,operation_id)=(NEW.tenant_id,(body->>'operation_id')::uuid);
    SELECT * INTO task FROM tasks WHERE
        (tenant_id,id)=(NEW.tenant_id,(body->>'task_id')::uuid);
    IF operation.operation_id IS NULL OR task.id IS NULL
       OR NEW.source IS DISTINCT FROM 'gridcrew.task.agent.delivery.v1'
       OR NEW.schema_version IS DISTINCT FROM 1
       OR NEW.verification_status IS DISTINCT FROM 'verified'
       OR NEW.request_id IS DISTINCT FROM operation.operation_id::text
       OR NEW.checksum !~ '^[0-9a-f]{64}$'
       OR jsonb_typeof(body) IS DISTINCT FROM 'object'
       OR octet_length(body::text)>16384
       OR body->>'profile' IS DISTINCT FROM 'gridcrew.task.agent.delivery.v1'
       OR body->'scope'->>'tenant_id' IS DISTINCT FROM NEW.tenant_id::text
       OR body->'scope'->>'organization_id' IS DISTINCT FROM task.organization_id::text
       OR body->'scope'->>'workspace_id' IS DISTINCT FROM task.workspace_id::text
       OR (NEW.organization_id,NEW.workspace_id) IS DISTINCT FROM
          (task.organization_id,task.workspace_id)
       OR body->>'collector_principal_id' IS DISTINCT FROM NEW.actor_id::text
       OR body->>'actor_principal_id' IS NULL
       OR body->>'actor_principal_id' IS NOT DISTINCT FROM NEW.actor_id::text
       OR body->>'request_checksum' IS NULL
       OR body->>'request_checksum' !~ '^[0-9a-f]{64}$'
       OR (body->>'delivered_at')::timestamptz IS DISTINCT FROM NEW.data_time
       OR NEW.created_at IS DISTINCT FROM NEW.data_time
       OR (operation.task_id,operation.operation_type,operation.target_type,operation.target_id,
           operation.state) IS DISTINCT FROM
          (task.id,'agent_delivery','task',task.id,'applied')
       OR operation.request_hash !~ '^[0-9a-f]{64}$'
       OR operation.result_digest IS NULL OR operation.result_digest !~ '^[0-9a-f]{64}$'
       OR operation.first_run_id IS DISTINCT FROM body->'binding'->>'run_id'
       OR operation.completed_run_id IS DISTINCT FROM body->'binding'->>'run_id'
       OR operation.outcome_verified_at IS DISTINCT FROM NEW.data_time
       OR NEW.service_or_model_version IS DISTINCT FROM body->'binding'->>'workflow_build_id'
       OR operation.external_receipt->>'task_id' IS DISTINCT FROM task.id::text
       OR operation.external_receipt->>'operation_id' IS DISTINCT FROM operation.operation_id::text
       OR operation.external_receipt->>'evidence_id' IS DISTINCT FROM NEW.id::text
       OR operation.external_receipt->>'output_artifact_id' IS DISTINCT FROM
          body->'output'->>'artifact_id'
       OR operation.external_receipt->>'output_artifact_version' IS DISTINCT FROM
          body->'output'->>'artifact_version'
       OR operation.external_receipt->>'output_checksum' IS DISTINCT FROM
          body->'output'->>'checksum'
       OR operation.external_receipt->>'source_artifact_id' IS DISTINCT FROM
          body->'source'->>'artifact_id'
       OR operation.external_receipt->>'source_artifact_version' IS DISTINCT FROM
          body->'source'->>'artifact_version'
       OR operation.external_receipt->>'source_checksum' IS DISTINCT FROM
          body->'source'->>'checksum'
       OR operation.external_receipt->>'byte_count' IS DISTINCT FROM body->>'source_bytes'
       OR operation.external_receipt->'content_summary'->>'profile' IS DISTINCT FROM
          'gridcrew.task.agent.delivery.v1'
       OR operation.external_receipt->'content_summary'->>'manifest_checksum' IS DISTINCT FROM
          body->'output'->>'checksum'
       OR NOT EXISTS (
           SELECT 1 FROM workflow_execution_chains c JOIN workflow_execution_runs r ON
             (r.tenant_id,r.task_id,r.run_id)=(c.tenant_id,c.task_id,c.current_run_id)
           JOIN employee_releases er ON
             (er.tenant_id,er.id)=(c.tenant_id,task.employee_release_id)
           WHERE (c.tenant_id,c.task_id)=(NEW.tenant_id,task.id)
             AND c.namespace=body->'binding'->>'namespace'
             AND c.workflow_id=body->'binding'->>'workflow_id'
             AND c.current_run_id=body->'binding'->>'run_id'
             AND c.current_generation=(body->'binding'->>'run_generation')::integer
             AND r.run_generation=c.current_generation AND r.close_status IS NULL
             AND er.source_kind='assembly' AND er.status='executable'
       )
       OR NOT EXISTS (
           SELECT 1 FROM task_input_artifacts i JOIN artifact_versions v ON
             (v.tenant_id,v.artifact_id,v.version)=(i.tenant_id,i.artifact_id,i.artifact_version)
           JOIN artifacts a ON (a.tenant_id,a.id)=(v.tenant_id,v.artifact_id)
           WHERE (i.tenant_id,i.task_id,i.input_role)=(NEW.tenant_id,task.id,'primary')
             AND i.artifact_id=(body->'source'->>'artifact_id')::uuid
             AND i.artifact_version=(body->'source'->>'artifact_version')::integer
             AND v.checksum=body->'source'->>'checksum'
             AND v.size_bytes=(body->>'source_bytes')::integer
             AND v.storage_status='available' AND v.scan_status='clean' AND a.status='active'
       )
       OR NOT EXISTS (
           SELECT 1 FROM evidence d JOIN model_calls m ON
             (m.tenant_id,m.id)=(d.tenant_id,(d.verification_details->>'call_id')::uuid)
           WHERE d.tenant_id=NEW.tenant_id
             AND d.id=(body->'decision'->>'evidence_id')::uuid
             AND d.source_kind='agent_decision_validation_v1'
             AND d.verification_status='verified'
             AND d.checksum=body->'decision'->>'evidence_checksum'
             AND d.verification_details->>'task_id'=task.id::text
             AND d.verification_details->>'call_id'=body->'decision'->>'call_id'
             AND d.verification_details->>'receipt_id'=body->'decision'->>'receipt_id'
             AND d.verification_details->'identity'=body->'decision'->'identity'
             AND d.verification_details->>'result'='checked_candidate'
             AND m.request_body->'input_references'->0=body->'source'
       )
       OR NOT EXISTS (
           SELECT 1 FROM task_deliverables td JOIN artifact_versions v ON
             (v.tenant_id,v.artifact_id,v.version)=(td.tenant_id,td.artifact_id,td.artifact_version)
           JOIN artifacts a ON (a.tenant_id,a.id)=(v.tenant_id,v.artifact_id)
           JOIN workspaces w ON (w.tenant_id,w.id)=(a.tenant_id,a.workspace_id)
           JOIN artifact_evidence_links l ON (l.tenant_id,l.artifact_id,l.artifact_version)=
             (td.tenant_id,td.artifact_id,td.artifact_version)
           WHERE (td.tenant_id,td.task_id,td.relation_type)=(NEW.tenant_id,task.id,'agent_result')
             AND td.artifact_id=(body->'output'->>'artifact_id')::uuid
             AND td.artifact_version=(body->'output'->>'artifact_version')::integer
             AND td.created_at=NEW.data_time
             AND v.checksum=body->'output'->>'checksum'
             AND v.size_bytes=(body->>'output_bytes')::integer
             AND v.size_bytes BETWEEN 1 AND 131072 AND v.media_type='application/json'
             AND v.created_by=NEW.actor_id AND v.scan_status='clean'
             AND v.storage_status='available' AND a.status='active'
             AND (w.organization_id,w.id)=(task.organization_id,task.workspace_id)
             AND l.evidence_id=NEW.id AND l.status='active' AND l.relation_type='supports'
             AND l.created_by=NEW.actor_id AND l.created_at=NEW.data_time
       ) THEN
        RAISE EXCEPTION 'Task Agent delivery facts must commit as their exact original graph'
            USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;

CREATE FUNCTION gridcrew_task_agent_delivery_member() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_TABLE_NAME='task_deliverables' THEN
        IF NEW.relation_type <> 'agent_result' THEN RETURN NEW; END IF;
        IF NOT EXISTS (SELECT 1 FROM evidence e WHERE e.tenant_id=NEW.tenant_id
            AND e.source_kind='task_agent_delivery_v1'
            AND e.verification_details->>'task_id'=NEW.task_id::text
            AND e.verification_details->'output'->>'artifact_id'=NEW.artifact_id::text
            AND e.verification_details->'output'->>'artifact_version'=NEW.artifact_version::text
        ) THEN
            RAISE EXCEPTION 'Task deliverable requires its protected Agent delivery Evidence'
                USING ERRCODE='23514';
        END IF;
    ELSIF NEW.operation_type='agent_delivery' AND NEW.state='applied' AND NOT EXISTS (
        SELECT 1 FROM evidence e WHERE e.tenant_id=NEW.tenant_id
          AND e.source_kind='task_agent_delivery_v1'
          AND e.verification_details->>'operation_id'=NEW.operation_id::text
    ) THEN
        RAISE EXCEPTION 'Applied Agent delivery requires its exact Evidence'
            USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;

CREATE FUNCTION gridcrew_task_agent_delivery_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_TABLE_NAME='evidence' THEN
        IF OLD.source_kind='task_agent_delivery_v1' OR
           (TG_OP='UPDATE' AND NEW.source_kind='task_agent_delivery_v1') THEN
            RAISE EXCEPTION 'Task Agent delivery Evidence is immutable' USING ERRCODE='23514';
        END IF;
    ELSIF TG_TABLE_NAME='task_deliverables' THEN
        IF OLD.relation_type='agent_result' OR
           (TG_OP='UPDATE' AND NEW.relation_type='agent_result') THEN
            RAISE EXCEPTION 'Task Agent deliverable identity is immutable' USING ERRCODE='23514';
        END IF;
    ELSIF OLD.operation_type='agent_delivery' THEN
        IF TG_OP='DELETE' OR
           (NEW.tenant_id,NEW.operation_id,NEW.task_id,NEW.operation_type,NEW.target_type,
            NEW.target_id,NEW.request_hash,NEW.first_run_id) IS DISTINCT FROM
           (OLD.tenant_id,OLD.operation_id,OLD.task_id,OLD.operation_type,OLD.target_type,
            OLD.target_id,OLD.request_hash,OLD.first_run_id)
           OR (OLD.external_receipt IS NOT NULL AND
               (NEW.external_receipt,NEW.result_digest,NEW.completed_run_id) IS DISTINCT FROM
               (OLD.external_receipt,OLD.result_digest,OLD.completed_run_id)) THEN
            RAISE EXCEPTION 'Task Agent delivery operation identity is immutable'
                USING ERRCODE='23514';
        END IF;
    ELSIF TG_OP='UPDATE' AND NEW.operation_type='agent_delivery' THEN
        RAISE EXCEPTION 'An ordinary operation cannot become an Agent delivery'
            USING ERRCODE='23514';
    END IF;
    IF TG_OP='DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END $$;

CREATE CONSTRAINT TRIGGER trg_task_agent_delivery_graph AFTER INSERT ON evidence
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION
    gridcrew_task_agent_delivery_graph();
CREATE CONSTRAINT TRIGGER trg_task_agent_delivery_member AFTER INSERT ON task_deliverables
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION
    gridcrew_task_agent_delivery_member();
CREATE CONSTRAINT TRIGGER trg_task_agent_delivery_operation
    AFTER INSERT OR UPDATE ON activity_operations
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION
    gridcrew_task_agent_delivery_member();
CREATE TRIGGER trg_task_agent_delivery_evidence_guard BEFORE UPDATE OR DELETE ON evidence
    FOR EACH ROW EXECUTE FUNCTION gridcrew_task_agent_delivery_guard();
CREATE TRIGGER trg_task_agent_delivery_result_guard BEFORE UPDATE OR DELETE ON task_deliverables
    FOR EACH ROW EXECUTE FUNCTION gridcrew_task_agent_delivery_guard();
CREATE TRIGGER trg_task_agent_delivery_operation_guard
    BEFORE UPDATE OR DELETE ON activity_operations
    FOR EACH ROW EXECUTE FUNCTION gridcrew_task_agent_delivery_guard();
"""


def _execute(sql: str) -> None:
    if context.is_offline_mode():
        op.execute(sql)
    else:
        connection: Any = op.get_bind().connection
        connection.run_async(lambda conn: conn.execute(sql))


def upgrade() -> None:
    _execute(DDL)


def downgrade() -> None:
    _execute("""
    DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM evidence WHERE source_kind='task_agent_delivery_v1')
           OR EXISTS (SELECT 1 FROM activity_operations WHERE operation_type='agent_delivery')
           OR EXISTS (SELECT 1 FROM task_deliverables WHERE relation_type='agent_result') THEN
            RAISE EXCEPTION 'Task Agent delivery facts prevent downgrade' USING ERRCODE='23514';
        END IF;
    END $$;
    DROP TRIGGER trg_task_agent_delivery_graph ON evidence;
    DROP TRIGGER trg_task_agent_delivery_member ON task_deliverables;
    DROP TRIGGER trg_task_agent_delivery_operation ON activity_operations;
    DROP TRIGGER trg_task_agent_delivery_evidence_guard ON evidence;
    DROP TRIGGER trg_task_agent_delivery_result_guard ON task_deliverables;
    DROP TRIGGER trg_task_agent_delivery_operation_guard ON activity_operations;
    DROP FUNCTION gridcrew_task_agent_delivery_graph();
    DROP FUNCTION gridcrew_task_agent_delivery_member();
    DROP FUNCTION gridcrew_task_agent_delivery_guard();
    DROP INDEX uq_agent_delivery_task;
    DROP INDEX uq_task_agent_delivery;
    """)
