"""Atomic actual HTTP transport proof linked to the existing Tool result facts."""

from typing import Any

from alembic import context, op

revision = "0043_m3_document_transport"
down_revision = "0042_m3_document_dispatches"
branch_labels = None
depends_on = None
DDL = r"""

CREATE TABLE document_transport_observations (
	id UUID NOT NULL,
	tenant_id UUID NOT NULL,
	result_id UUID NOT NULL,
	dispatch_id UUID NOT NULL,
	registration_id UUID NOT NULL,
	attempt_id UUID NOT NULL,
	task_id UUID NOT NULL,
	evidence_id UUID NOT NULL,
	raw_artifact_id UUID NOT NULL,
	raw_artifact_version INTEGER NOT NULL,
	raw_checksum VARCHAR(64) NOT NULL,
	raw_link_id UUID NOT NULL,
	body JSONB NOT NULL,
	checksum VARCHAR(64) NOT NULL,
	created_by UUID NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_document_transport_tenant UNIQUE (tenant_id, id),
	CONSTRAINT uq_document_transport_attempt UNIQUE (tenant_id, attempt_id),
	CONSTRAINT uq_document_transport_result UNIQUE (tenant_id, result_id),
	CONSTRAINT fk_document_transport_result FOREIGN KEY(tenant_id, result_id)
        REFERENCES tool_call_results (tenant_id, id),
	CONSTRAINT fk_document_transport_dispatch FOREIGN KEY(tenant_id, dispatch_id)
        REFERENCES document_tool_dispatches (tenant_id, id),
	CONSTRAINT fk_document_transport_registration FOREIGN KEY(tenant_id, registration_id)
        REFERENCES tool_calls (tenant_id, id),
	CONSTRAINT fk_document_transport_attempt FOREIGN KEY(tenant_id, attempt_id)
        REFERENCES tool_call_attempts (tenant_id, id),
	CONSTRAINT fk_document_transport_task FOREIGN KEY(tenant_id, task_id)
        REFERENCES tasks (tenant_id, id),
	CONSTRAINT fk_document_transport_evidence FOREIGN KEY(tenant_id, evidence_id)
        REFERENCES evidence (tenant_id, id),
	CONSTRAINT fk_document_transport_raw_link FOREIGN KEY(tenant_id, raw_link_id)
        REFERENCES artifact_evidence_links (tenant_id, id),
	CONSTRAINT fk_document_transport_actor FOREIGN KEY(tenant_id, created_by)
        REFERENCES tenant_memberships (tenant_id, principal_id),
	CONSTRAINT fk_document_transport_raw
        FOREIGN KEY(tenant_id, raw_artifact_id, raw_artifact_version)
        REFERENCES artifact_versions (tenant_id, artifact_id, version),
	CONSTRAINT ck_document_transport_hash CHECK (raw_artifact_version>=1 AND
        raw_checksum ~ '^[0-9a-f]{64}$' AND
        checksum ~ '^[0-9a-f]{64}$'),
	CONSTRAINT ck_document_transport_body CHECK (jsonb_typeof(body)='object' AND
        octet_length(body::text)<=16384)
)
;

CREATE FUNCTION gridcrew_document_transport_graph() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    result tool_call_results%ROWTYPE;
    sent document_tool_dispatches%ROWTYPE;
    root tool_calls%ROWTYPE;
    body jsonb := NEW.body;
BEGIN
    SELECT * INTO result FROM tool_call_results
        WHERE (tenant_id,id)=(NEW.tenant_id,NEW.result_id);
    SELECT * INTO sent FROM document_tool_dispatches
        WHERE (tenant_id,id)=(NEW.tenant_id,NEW.dispatch_id);
    SELECT * INTO root FROM tool_calls
        WHERE (tenant_id,id)=(NEW.tenant_id,NEW.registration_id);
    IF result.id IS NULL OR sent.id IS NULL OR root.id IS NULL
       OR (result.registration_id,result.attempt_id,result.task_id,result.evidence_id,
           sent.registration_id,sent.attempt_id,sent.task_id,result.created_by,result.created_at)
          IS DISTINCT FROM (NEW.registration_id,NEW.attempt_id,NEW.task_id,NEW.evidence_id,
           NEW.registration_id,NEW.attempt_id,NEW.task_id,NEW.created_by,NEW.created_at)
       OR body->>'schema_version' IS DISTINCT FROM '1'
       OR jsonb_typeof(body->'schema_version') IS DISTINCT FROM 'number'
       OR (body->>'result_id',body->>'dispatch_id',body->>'registration_id',body->>'attempt_id',
           body->>'task_id',body->>'evidence_id',body->>'raw_link_id',body->>'collector_principal_id')
          IS DISTINCT FROM (NEW.result_id::text,NEW.dispatch_id::text,NEW.registration_id::text,
           NEW.attempt_id::text,NEW.task_id::text,NEW.evidence_id::text,NEW.raw_link_id::text,
           NEW.created_by::text)
       OR body->>'dispatch_checksum' IS DISTINCT FROM sent.checksum
       OR body->>'output_checksum' IS DISTINCT FROM result.output_checksum
       OR body->>'operation_key' IS DISTINCT FROM sent.body->>'operation_key'
       OR (body->>'observed_at')::timestamptz IS DISTINCT FROM NEW.created_at
       OR NEW.created_at<sent.created_at
       OR (body#>>'{raw,artifact_id}')::uuid IS DISTINCT FROM NEW.raw_artifact_id
       OR (body#>>'{raw,artifact_version}')::integer IS DISTINCT FROM NEW.raw_artifact_version
       OR body#>>'{raw,checksum}' IS DISTINCT FROM NEW.raw_checksum
       OR body->>'server_receipt_id' IS NULL
       OR (body->>'server_receipt_id')::uuid='00000000-0000-0000-0000-000000000000'::uuid
       OR NOT EXISTS (
           SELECT 1 FROM artifacts a JOIN workspaces w
             ON (w.tenant_id,w.id)=(a.tenant_id,a.workspace_id)
           JOIN artifact_versions v ON (v.tenant_id,v.artifact_id)=(a.tenant_id,a.id)
           JOIN artifact_evidence_links l ON (l.tenant_id,l.id)=(a.tenant_id,NEW.raw_link_id)
           WHERE (a.tenant_id,a.id,v.version,v.checksum)=
             (NEW.tenant_id,NEW.raw_artifact_id,NEW.raw_artifact_version,NEW.raw_checksum)
             AND (w.organization_id,w.id)=(root.organization_id,root.workspace_id)
             AND a.status='active' AND v.storage_status='available' AND v.scan_status='clean'
             AND v.media_type='application/json' AND v.size_bytes BETWEEN 1 AND 98304
             AND v.size_bytes=(body->>'raw_size_bytes')::integer
             AND v.created_by=NEW.created_by
             AND l.relation_type='supports'
             AND (l.artifact_id,l.artifact_version,l.evidence_id,l.status,l.created_by)=
               (a.id,v.version,NEW.evidence_id,'active',NEW.created_by)
       ) THEN
        RAISE EXCEPTION 'document HTTP proof differs from its actual result/dispatch/raw bytes'
            USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;

CREATE FUNCTION gridcrew_document_transport_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'document HTTP observation is immutable' USING ERRCODE='23514';
END $$;

CREATE FUNCTION gridcrew_document_transport_result() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    definition jsonb;
BEGIN
    SELECT v.snapshot->'definition' INTO definition FROM tool_calls r JOIN tool_versions v
      ON (v.tenant_id,v.object_id,v.version)=(r.tenant_id,r.capability_id,r.capability_version)
      WHERE (r.tenant_id,r.id)=(NEW.tenant_id,NEW.registration_id);
    IF definition->>'binding_id'='gridcrew.m3.document.read.tool.v1' AND NOT EXISTS (
        SELECT 1 FROM document_transport_observations h WHERE
          (h.tenant_id,h.result_id,h.attempt_id,h.registration_id,h.task_id,h.evidence_id)=
          (NEW.tenant_id,NEW.id,NEW.attempt_id,NEW.registration_id,NEW.task_id,NEW.evidence_id)
    ) THEN
        RAISE EXCEPTION 'document result and HTTP proof must commit together'
            USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER trg_document_transport_graph BEFORE INSERT ON document_transport_observations
    FOR EACH ROW EXECUTE FUNCTION gridcrew_document_transport_graph();
CREATE TRIGGER trg_document_transport_guard BEFORE UPDATE OR DELETE
    ON document_transport_observations
    FOR EACH ROW EXECUTE FUNCTION gridcrew_document_transport_guard();
CREATE CONSTRAINT TRIGGER trg_document_transport_result AFTER INSERT ON tool_call_results
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
    EXECUTE FUNCTION gridcrew_document_transport_result();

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
        IF EXISTS (SELECT 1 FROM document_transport_observations) THEN
            RAISE EXCEPTION 'document HTTP history prevents downgrade' USING ERRCODE='23514';
        END IF;
    END $$;
    DROP TRIGGER trg_document_transport_result ON tool_call_results;
    DROP TABLE document_transport_observations;
    DROP FUNCTION gridcrew_document_transport_result();
    DROP FUNCTION gridcrew_document_transport_guard();
    DROP FUNCTION gridcrew_document_transport_graph();
    """)
