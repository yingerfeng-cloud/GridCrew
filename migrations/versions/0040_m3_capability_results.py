"""Immutable capability outputs tied to actual attempts, Artifacts and Evidence."""

from typing import Any

from alembic import context, op

revision = "0040_m3_capability_results"
down_revision = "0039_m3_nested_tools"
branch_labels = None
depends_on = None

DDL = r"""

CREATE TABLE skill_run_results (
	id UUID NOT NULL, 
	tenant_id UUID NOT NULL, 
	registration_id UUID NOT NULL, 
	attempt_id UUID NOT NULL, 
	task_id UUID NOT NULL, 
	output_artifact_id UUID NOT NULL, 
	output_artifact_version INTEGER NOT NULL, 
	output_checksum VARCHAR(64) NOT NULL, 
	evidence_id UUID NOT NULL, 
	link_id UUID NOT NULL, 
	body JSONB NOT NULL, 
	checksum VARCHAR(64) NOT NULL, 
	created_by UUID NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_skill_run_results_tenant UNIQUE (tenant_id, id), 
	CONSTRAINT uq_skill_run_results_attempt UNIQUE (tenant_id, attempt_id), 
	CONSTRAINT uq_skill_run_results_evidence UNIQUE (tenant_id, evidence_id), 
	CONSTRAINT fk_skill_run_results_registration FOREIGN KEY(tenant_id, registration_id)
        REFERENCES skill_runs (tenant_id, id), 
	CONSTRAINT fk_skill_run_results_attempt FOREIGN KEY(tenant_id, attempt_id) REFERENCES
        skill_attempts (tenant_id, id), 
	CONSTRAINT fk_skill_run_results_task FOREIGN KEY(tenant_id, task_id) REFERENCES tasks
        (tenant_id, id), 
	CONSTRAINT fk_skill_run_results_output FOREIGN KEY(tenant_id, output_artifact_id,
        output_artifact_version) REFERENCES artifact_versions (tenant_id, artifact_id,
        version), 
	CONSTRAINT fk_skill_run_results_evidence FOREIGN KEY(tenant_id, evidence_id) REFERENCES
        evidence (tenant_id, id), 
	CONSTRAINT fk_skill_run_results_link FOREIGN KEY(tenant_id, link_id) REFERENCES
        artifact_evidence_links (tenant_id, id), 
	CONSTRAINT fk_skill_run_results_actor FOREIGN KEY(tenant_id, created_by) REFERENCES
        tenant_memberships (tenant_id, principal_id), 
	CONSTRAINT ck_skill_run_results_hash CHECK (output_artifact_version>=1 AND output_checksum ~
        '^[0-9a-f]{64}$' AND checksum ~ '^[0-9a-f]{64}$'), 
	CONSTRAINT ck_skill_run_results_body CHECK (jsonb_typeof(body)='object' AND
        octet_length(body::text)<=16384)
)


;

CREATE TABLE tool_call_results (
	id UUID NOT NULL, 
	tenant_id UUID NOT NULL, 
	registration_id UUID NOT NULL, 
	attempt_id UUID NOT NULL, 
	task_id UUID NOT NULL, 
	output_artifact_id UUID NOT NULL, 
	output_artifact_version INTEGER NOT NULL, 
	output_checksum VARCHAR(64) NOT NULL, 
	evidence_id UUID NOT NULL, 
	link_id UUID NOT NULL, 
	body JSONB NOT NULL, 
	checksum VARCHAR(64) NOT NULL, 
	created_by UUID NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_tool_call_results_tenant UNIQUE (tenant_id, id), 
	CONSTRAINT uq_tool_call_results_attempt UNIQUE (tenant_id, attempt_id), 
	CONSTRAINT uq_tool_call_results_evidence UNIQUE (tenant_id, evidence_id), 
	CONSTRAINT fk_tool_call_results_registration FOREIGN KEY(tenant_id, registration_id)
        REFERENCES tool_calls (tenant_id, id), 
	CONSTRAINT fk_tool_call_results_attempt FOREIGN KEY(tenant_id, attempt_id) REFERENCES
        tool_call_attempts (tenant_id, id), 
	CONSTRAINT fk_tool_call_results_task FOREIGN KEY(tenant_id, task_id) REFERENCES tasks
        (tenant_id, id), 
	CONSTRAINT fk_tool_call_results_output FOREIGN KEY(tenant_id, output_artifact_id,
        output_artifact_version) REFERENCES artifact_versions (tenant_id, artifact_id,
        version), 
	CONSTRAINT fk_tool_call_results_evidence FOREIGN KEY(tenant_id, evidence_id) REFERENCES
        evidence (tenant_id, id), 
	CONSTRAINT fk_tool_call_results_link FOREIGN KEY(tenant_id, link_id) REFERENCES
        artifact_evidence_links (tenant_id, id), 
	CONSTRAINT fk_tool_call_results_actor FOREIGN KEY(tenant_id, created_by) REFERENCES
        tenant_memberships (tenant_id, principal_id), 
	CONSTRAINT ck_tool_call_results_hash CHECK (output_artifact_version>=1 AND output_checksum ~
        '^[0-9a-f]{64}$' AND checksum ~ '^[0-9a-f]{64}$'), 
	CONSTRAINT ck_tool_call_results_body CHECK (jsonb_typeof(body)='object' AND
        octet_length(body::text)<=16384)
)


;

CREATE FUNCTION gridcrew_capability_result_graph() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    root record;
    admitted record;
    capability jsonb;
    body jsonb := NEW.body;
    kind text;
    expected_native text;
    expected_tools integer;
    version_body jsonb;
    children jsonb := NEW.body->'child_result_ids';
BEGIN
    IF TG_TABLE_NAME='skill_run_results' THEN
        kind := 'skill_run';
        SELECT * INTO root FROM skill_runs WHERE
        (tenant_id,id)=(NEW.tenant_id,NEW.registration_id);
        SELECT * INTO admitted FROM skill_attempts WHERE
        (tenant_id,id)=(NEW.tenant_id,NEW.attempt_id);
        capability := root.snapshot->'step'->'capability';
        expected_native := root.request_hash;
        expected_tools := (root.snapshot->'step'->>'tool_operations')::integer;
        SELECT snapshot->'definition' INTO version_body FROM skill_versions WHERE
           
        (tenant_id,object_id,version)=(NEW.tenant_id,root.capability_id,root.capability_version);
    ELSE
        kind := 'tool_call';
        SELECT * INTO root FROM tool_calls WHERE
        (tenant_id,id)=(NEW.tenant_id,NEW.registration_id);
        SELECT * INTO admitted FROM tool_call_attempts WHERE
        (tenant_id,id)=(NEW.tenant_id,NEW.attempt_id);
        IF root.parent_skill_run_id IS NULL THEN
            capability := root.snapshot->'step'->'capability';
        ELSE
            capability := root.snapshot->'tool';
        END IF;
        expected_native := COALESCE(root.native_request_hash,root.request_hash);
        expected_tools := 1;
        SELECT snapshot->'definition' INTO version_body FROM tool_versions WHERE
           
        (tenant_id,object_id,version)=(NEW.tenant_id,root.capability_id,root.capability_version);
    END IF;
    IF root.id IS NULL OR admitted.id IS NULL
       OR (root.task_id,admitted.task_id,admitted.registration_id) IS DISTINCT FROM
          (NEW.task_id,NEW.task_id,NEW.registration_id)
       OR body->>'schema_version' IS DISTINCT FROM '1'
       OR body->>'kind' IS DISTINCT FROM kind
       OR body->>'task_id' IS DISTINCT FROM NEW.task_id::text
       OR body->>'registration_id' IS DISTINCT FROM NEW.registration_id::text
       OR body->>'attempt_id' IS DISTINCT FROM NEW.attempt_id::text
       OR body->>'request_checksum' IS DISTINCT FROM root.request_hash
       OR body->>'actor_principal_id' IS DISTINCT FROM root.created_by::text
       OR body->>'collector_principal_id' IS DISTINCT FROM NEW.created_by::text
       OR (body->>'recorded_at')::timestamptz IS DISTINCT FROM NEW.created_at
       OR body->'capability' IS DISTINCT FROM capability
       OR body->'native_attempt' IS DISTINCT FROM admitted.snapshot
       OR body->'native_attempt'->>'request_checksum' IS DISTINCT FROM expected_native
       OR body->>'implementation_digest' IS DISTINCT FROM version_body->>'implementation_digest'
       OR body->>'output_schema_checksum' IS DISTINCT FROM
        version_body->>'output_schema_checksum'
       OR (body->>'tool_operations')::integer IS DISTINCT FROM expected_tools
       OR body->'output'->>'artifact_id' IS DISTINCT FROM NEW.output_artifact_id::text
       OR (body->'output'->>'artifact_version')::integer IS DISTINCT FROM
        NEW.output_artifact_version
       OR body->'output'->>'checksum' IS DISTINCT FROM NEW.output_checksum
       OR (body->>'parameter_checksum') IS NULL
       OR (body->>'parameter_checksum') !~ '^[0-9a-f]{64}$'
       OR jsonb_typeof(children) IS DISTINCT FROM 'array'
       OR NOT EXISTS (
           SELECT 1 FROM artifacts a JOIN workspaces w ON
        (w.tenant_id,w.id)=(a.tenant_id,a.workspace_id)
           JOIN artifact_versions v ON (v.tenant_id,v.artifact_id)=(a.tenant_id,a.id)
           JOIN artifact_evidence_links l ON (l.tenant_id,l.id)=(a.tenant_id,NEW.link_id)
           JOIN evidence e ON (e.tenant_id,e.id)=(a.tenant_id,NEW.evidence_id)
           WHERE
        (a.tenant_id,a.id,v.version,v.checksum)=(NEW.tenant_id,NEW.output_artifact_id,NEW.output_artifact_version,NEW.output_checksum)
             AND (w.organization_id,w.id)=(root.organization_id,root.workspace_id)
             AND a.status='active' AND v.storage_status='available' AND v.scan_status='clean'
             AND v.media_type='application/json' AND v.size_bytes BETWEEN 1 AND 131072
             AND (l.artifact_id,l.artifact_version,l.evidence_id,l.status)=
                 (a.id,v.version,e.id,'active')
             AND (e.organization_id,e.workspace_id)=(root.organization_id,root.workspace_id)
             AND e.source_kind='capability_execution_result_v1'
             AND e.source='gridcrew.tool-gateway.capability-result.v1'
             AND e.request_id=NEW.id::text AND
        e.service_or_model_version=body->>'implementation_digest'
             AND e.verification_status='verified' AND e.schema_version=1
             AND e.checksum=NEW.checksum AND e.verification_details=body
             AND e.actor_id=NEW.created_by AND e.data_time=NEW.created_at
       ) THEN
        RAISE EXCEPTION 'capability result differs from actual admission/output/Evidence graph'
            USING ERRCODE='23514';
    END IF;
    IF kind='skill_run' THEN
        IF jsonb_array_length(children) IS DISTINCT FROM expected_tools OR EXISTS (
            SELECT 1 FROM jsonb_array_elements_text(children) x WHERE NOT EXISTS (
                SELECT 1 FROM tool_call_results r JOIN tool_calls t ON
                    (t.tenant_id,t.id)=(r.tenant_id,r.registration_id)
                WHERE (r.tenant_id,r.id,r.task_id,t.parent_skill_run_id)=
                    (NEW.tenant_id,x.value::uuid,NEW.task_id,NEW.registration_id)
                    AND t.snapshot->'parent'=root.snapshot
            )
        ) OR (SELECT count(DISTINCT value) FROM
        jsonb_array_elements_text(children))<>expected_tools THEN
            RAISE EXCEPTION 'Skill result requires its real nested Tool results' USING
        ERRCODE='23514';
        END IF;
    ELSIF jsonb_array_length(children)<>0 THEN
        RAISE EXCEPTION 'Tool result cannot contain Skill children' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;

CREATE FUNCTION gridcrew_capability_result_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_TABLE_NAME='evidence' THEN
        IF OLD.source_kind<>'capability_execution_result_v1' THEN
            IF TG_OP='UPDATE' AND NEW.source_kind='capability_execution_result_v1' THEN
                RAISE EXCEPTION 'cannot reclassify capability output Evidence' USING
        ERRCODE='23514';
            END IF;
            IF TG_OP='DELETE' THEN RETURN OLD; END IF;
            RETURN NEW;
        END IF;
    END IF;
    RAISE EXCEPTION 'capability result facts are immutable' USING ERRCODE='23514';
END $$;

CREATE FUNCTION gridcrew_capability_result_evidence_graph() RETURNS trigger LANGUAGE plpgsql
        AS $$
BEGIN
    IF NEW.source_kind='capability_execution_result_v1' AND NOT EXISTS (
        SELECT 1 FROM skill_run_results WHERE
        (tenant_id,evidence_id,checksum)=(NEW.tenant_id,NEW.id,NEW.checksum)
        UNION ALL
        SELECT 1 FROM tool_call_results WHERE
        (tenant_id,evidence_id,checksum)=(NEW.tenant_id,NEW.id,NEW.checksum)
    ) THEN
        RAISE EXCEPTION 'capability Evidence and result must commit together' USING
        ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_skill_run_results_graph BEFORE INSERT ON skill_run_results
    FOR EACH ROW EXECUTE FUNCTION gridcrew_capability_result_graph();
CREATE TRIGGER trg_tool_call_results_graph BEFORE INSERT ON tool_call_results
    FOR EACH ROW EXECUTE FUNCTION gridcrew_capability_result_graph();
CREATE TRIGGER trg_skill_run_results_guard BEFORE UPDATE OR DELETE ON skill_run_results
    FOR EACH ROW EXECUTE FUNCTION gridcrew_capability_result_guard();
CREATE TRIGGER trg_tool_call_results_guard BEFORE UPDATE OR DELETE ON tool_call_results
    FOR EACH ROW EXECUTE FUNCTION gridcrew_capability_result_guard();
CREATE TRIGGER trg_capability_result_evidence_guard BEFORE UPDATE OR DELETE ON evidence
    FOR EACH ROW EXECUTE FUNCTION gridcrew_capability_result_guard();
CREATE CONSTRAINT TRIGGER trg_capability_result_evidence_graph AFTER INSERT ON evidence
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION
        gridcrew_capability_result_evidence_graph();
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
        IF EXISTS (SELECT 1 FROM skill_run_results) OR EXISTS (SELECT 1 FROM tool_call_results)
           OR EXISTS (SELECT 1 FROM evidence
               WHERE source_kind='capability_execution_result_v1') THEN
            RAISE EXCEPTION 'capability results prevent downgrade' USING ERRCODE='23514';
        END IF;
    END $$;
    DROP TRIGGER trg_capability_result_evidence_graph ON evidence;
    DROP TRIGGER trg_capability_result_evidence_guard ON evidence;
    DROP TABLE skill_run_results,tool_call_results;
    DROP FUNCTION gridcrew_capability_result_evidence_graph();
    DROP FUNCTION gridcrew_capability_result_guard();
    DROP FUNCTION gridcrew_capability_result_graph();
    """)
