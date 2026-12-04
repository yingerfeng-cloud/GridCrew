"""Immutable server diagnostic receipts and exact case provenance, no execution state."""

from importlib import import_module

revision = "0090_m3_prior_fault_records"
down_revision = "0089_m3_request_manifest_v2"
branch_labels = None
depends_on = None

DDL = """
CREATE TABLE prior_fault_intents (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL,
    actor_id UUID NOT NULL,
    dataset_id UUID NOT NULL,
    dataset_version INTEGER NOT NULL CHECK (dataset_version > 0),
    case_id VARCHAR(80) NOT NULL,
    operation_key VARCHAR(256) NOT NULL CHECK (operation_key ~ '^[a-zA-Z0-9_.:-]+$'),
    request_checksum VARCHAR(64) NOT NULL CHECK (request_checksum ~ '^[0-9a-f]{64}$'),
    created_at TIMESTAMPTZ NOT NULL,
    snapshot JSONB NOT NULL CHECK (jsonb_typeof(snapshot)='object' AND
        octet_length(snapshot::text)<=32768),
    CONSTRAINT uq_prior_fault_intent_tenant UNIQUE (tenant_id,id),
    CONSTRAINT uq_prior_fault_operation UNIQUE (tenant_id,operation_key),
    CONSTRAINT uq_prior_fault_case UNIQUE (tenant_id,dataset_id,dataset_version,case_id),
    FOREIGN KEY (tenant_id,actor_id) REFERENCES tenant_memberships (tenant_id,principal_id),
    FOREIGN KEY (tenant_id,dataset_id,dataset_version) REFERENCES dataset_versions
        (tenant_id,dataset_id,version)
);
CREATE TABLE prior_fault_receipts (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL,
    artifact_id UUID NOT NULL,
    artifact_version INTEGER NOT NULL CHECK (artifact_version>0),
    evidence_id UUID NOT NULL,
    record_checksum VARCHAR(64) NOT NULL CHECK (record_checksum ~ '^[0-9a-f]{64}$'),
    snapshot JSONB NOT NULL CHECK (jsonb_typeof(snapshot)='object' AND
        octet_length(snapshot::text)<=65536),
    CONSTRAINT uq_prior_fault_receipt_tenant UNIQUE (tenant_id,id),
    FOREIGN KEY (tenant_id,id) REFERENCES prior_fault_intents (tenant_id,id),
    FOREIGN KEY (tenant_id,artifact_id,artifact_version) REFERENCES artifact_versions
        (tenant_id,artifact_id,version),
    FOREIGN KEY (tenant_id,evidence_id) REFERENCES evidence (tenant_id,id)
);
CREATE TABLE prior_fault_case_inputs (
    tenant_id UUID NOT NULL,
    dataset_id UUID NOT NULL,
    dataset_version INTEGER NOT NULL,
    case_id VARCHAR(80) NOT NULL,
    dataset_checksum VARCHAR(64) NOT NULL CHECK (dataset_checksum ~ '^[0-9a-f]{64}$'),
    goal_artifact_id UUID NOT NULL,
    goal_artifact_version INTEGER NOT NULL CHECK (goal_artifact_version>0),
    goal_checksum VARCHAR(64) NOT NULL CHECK (goal_checksum ~ '^[0-9a-f]{64}$'),
    observation_id UUID NOT NULL,
    record_checksum VARCHAR(64) NOT NULL CHECK (record_checksum ~ '^[0-9a-f]{64}$'),
    PRIMARY KEY (tenant_id,dataset_id,dataset_version,case_id),
    FOREIGN KEY (tenant_id,dataset_id,dataset_version) REFERENCES dataset_versions
        (tenant_id,dataset_id,version),
    FOREIGN KEY (tenant_id,observation_id) REFERENCES prior_fault_receipts (tenant_id,id),
    FOREIGN KEY (tenant_id,goal_artifact_id,goal_artifact_version) REFERENCES artifact_versions
        (tenant_id,artifact_id,version)
);
CREATE FUNCTION gridcrew_prior_fault_intent_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE d jsonb; r jsonb;
BEGIN
    IF TG_OP<>'INSERT' THEN
        RAISE EXCEPTION 'prior fault intent is immutable' USING ERRCODE='23514';
    END IF;
    r:=NEW.snapshot->'request';
    SELECT snapshot INTO d FROM dataset_versions
        WHERE (tenant_id,dataset_id,version)=(NEW.tenant_id,NEW.dataset_id,NEW.dataset_version);
    IF (NEW.snapshot->>'id') IS DISTINCT FROM NEW.id::text
        OR (NEW.snapshot->>'tenant_id') IS DISTINCT FROM NEW.tenant_id::text
        OR (NEW.snapshot->>'actor_id') IS DISTINCT FROM NEW.actor_id::text
        OR (NEW.snapshot->>'created_at')::timestamptz IS DISTINCT FROM NEW.created_at
        OR (NEW.snapshot->>'request_checksum') IS DISTINCT FROM NEW.request_checksum
        OR NOT COALESCE(NEW.snapshot->>'producer_checksum' ~ '^[0-9a-f]{64}$',FALSE)
        OR NEW.snapshot-ARRAY['id','tenant_id','actor_id','request','request_checksum',
            'producer_checksum','created_at']<>'{}'::jsonb
        OR (r->'dataset'->>'dataset_id') IS DISTINCT FROM NEW.dataset_id::text
        OR (r->'dataset'->>'version') IS DISTINCT FROM NEW.dataset_version::text
        OR (r->>'case_id') IS DISTINCT FROM NEW.case_id
        OR (r->'probe'->'read'->>'operation_key') IS DISTINCT FROM NEW.operation_key
        OR d->'request_manifest'->>'profile' IS DISTINCT FROM 'gridcrew.m3.synthetic.requests.v3'
        OR NEW.case_id NOT IN ('file_verify-S05','source_cite-S05','delivery_review-S05')
        OR r->'scope' IS DISTINCT FROM
        jsonb_build_object('tenant_id',d->'tenant_id','organization_id',d->'organization_id','workspace_id',d->'workspace_id')
        OR NOT EXISTS (SELECT 1 FROM dataset_versions v
            WHERE (v.tenant_id,v.dataset_id,v.version)=
                (NEW.tenant_id,NEW.dataset_id,NEW.dataset_version)
              AND v.checksum=r->'dataset'->>'checksum')
        OR NOT EXISTS (SELECT 1 FROM tool_versions t
            WHERE t.tenant_id=NEW.tenant_id
              AND t.object_id=(r->'probe'->'tool'->>'object_id')::uuid
              AND t.version=(r->'probe'->'tool'->>'version')::int
              AND t.checksum=r->'probe'->'tool'->>'checksum'
              AND t.snapshot->'scope'=r->'probe'->'tool'->'scope')
        OR NOT EXISTS (SELECT 1 FROM connector_environment_bindings e
            JOIN connector_versions c ON
        (c.tenant_id,c.object_id,c.version)=(e.tenant_id,e.connector_id,e.connector_version)
            WHERE e.tenant_id=NEW.tenant_id
              AND e.object_id=(r->'probe'->'read'->'environment'->>'object_id')::uuid
              AND e.version=(r->'probe'->'read'->'environment'->>'version')::int
              AND e.checksum=r->'probe'->'read'->'environment'->>'checksum'
              AND e.snapshot->'scope'=r->'probe'->'read'->'environment'->'scope'
              AND e.snapshot->'definition'->'target'->'scope'=r->'scope'
              AND c.object_id=(r->'probe'->'read'->'connector'->>'object_id')::uuid
              AND c.version=(r->'probe'->'read'->'connector'->>'version')::int
              AND c.checksum=r->'probe'->'read'->'connector'->>'checksum'
              AND c.snapshot->'scope'=r->'probe'->'read'->'connector'->'scope') THEN
        RAISE EXCEPTION 'prior fault intent differs from exact governed input and dependencies'
        USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_prior_fault_intent_guard BEFORE INSERT OR UPDATE OR DELETE ON prior_fault_intents
    FOR EACH ROW EXECUTE FUNCTION gridcrew_prior_fault_intent_guard();
CREATE FUNCTION gridcrew_prior_fault_receipt_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE i jsonb; s jsonb;
BEGIN
    IF TG_OP<>'INSERT' THEN
        RAISE EXCEPTION 'prior fault receipt is immutable' USING ERRCODE='23514';
    END IF;
    SELECT snapshot INTO i FROM prior_fault_intents WHERE (tenant_id,id)=(NEW.tenant_id,NEW.id);
    s:=i->'request'->'scope';
    IF NEW.snapshot->>'profile' IS DISTINCT FROM 'gridcrew.m3.prior-fault.record.v1'
        OR NEW.snapshot->'intent' IS DISTINCT FROM i
        OR NEW.snapshot->'observation'->'request' IS DISTINCT FROM i->'request'->'probe'
        OR NEW.snapshot->'observation'->'scope' IS DISTINCT FROM s
        OR NEW.snapshot->'observation'->>'tenant_id' IS DISTINCT FROM NEW.tenant_id::text
        OR NEW.snapshot->'observation'->>'id' IS DISTINCT FROM NEW.id::text
        OR NEW.snapshot->'observation'->>'actor_principal_id' IS DISTINCT FROM i->>'actor_id'
        OR NEW.snapshot->'archive'->>'artifact_id' IS DISTINCT FROM NEW.artifact_id::text
        OR NEW.snapshot->'archive'->>'artifact_version' IS DISTINCT FROM NEW.artifact_version::text
        OR NEW.snapshot->>'upload_evidence_id' IS DISTINCT FROM NEW.evidence_id::text
        OR NEW.snapshot-ARRAY['profile','intent','observation','archive','upload_evidence_id',
            'archive_size_bytes','recorded_at']<>'{}'::jsonb
        OR NOT EXISTS (SELECT 1 FROM artifact_versions v
            JOIN artifacts a ON (a.tenant_id,a.id)=(v.tenant_id,v.artifact_id)
            JOIN workspaces w ON (w.tenant_id,w.id)=(a.tenant_id,a.workspace_id)
            JOIN evidence e ON e.tenant_id=v.tenant_id AND e.id=NEW.evidence_id
            WHERE (v.tenant_id,v.artifact_id,v.version)=
                (NEW.tenant_id,NEW.artifact_id,NEW.artifact_version)
              AND a.status='active' AND w.organization_id=(s->>'organization_id')::uuid
              AND a.workspace_id=(s->>'workspace_id')::uuid
              AND v.checksum=NEW.snapshot->'archive'->>'checksum'
              AND v.size_bytes=(NEW.snapshot->>'archive_size_bytes')::int
              AND v.size_bytes BETWEEN 1 AND 262144 AND v.media_type='application/json'
              AND v.storage_status='available' AND v.scan_status IN ('not_scanned','clean')
              AND v.created_by=(i->>'actor_id')::uuid
              AND e.organization_id=w.organization_id AND e.workspace_id=a.workspace_id
              AND e.actor_id=v.created_by AND e.checksum=v.checksum
              AND e.source_kind='user_upload' AND e.verification_status='verified') THEN
        RAISE EXCEPTION 'prior fault receipt differs from original intent or real archive' USING
        ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_prior_fault_receipt_guard BEFORE INSERT OR UPDATE OR DELETE ON
        prior_fault_receipts
    FOR EACH ROW EXECUTE FUNCTION gridcrew_prior_fault_receipt_guard();
CREATE FUNCTION gridcrew_prior_fault_case_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE r jsonb;
BEGIN
    IF TG_OP<>'INSERT' THEN
        RAISE EXCEPTION 'prior fault case binding is immutable' USING ERRCODE='23514';
    END IF;
    SELECT snapshot INTO r FROM prior_fault_receipts WHERE
        (tenant_id,id)=(NEW.tenant_id,NEW.observation_id)
        AND record_checksum=NEW.record_checksum;
    IF r IS NULL
        OR r->'intent'->'request'->'dataset' IS DISTINCT FROM jsonb_build_object(
            'dataset_id',NEW.dataset_id,'version',NEW.dataset_version,'checksum',NEW.dataset_checksum)
        OR r->'intent'->'request'->>'case_id' IS DISTINCT FROM NEW.case_id
        OR r->'observation'->>'outcome' IS DISTINCT FROM 'http_response'
        OR r->'observation'->'http_status' IS DISTINCT FROM '503'::jsonb
        OR r->'observation'->'response_complete' IS DISTINCT FROM 'true'::jsonb
        OR r->'observation'->'authorization_rechecked' IS DISTINCT FROM 'true'::jsonb
        OR r->'observation'->'attempts' IS DISTINCT FROM '1'::jsonb
        OR r->'observation'->'retries' IS DISTINCT FROM '0'::jsonb
        OR r->'observation'->'unknown_reason' IS DISTINCT FROM 'null'::jsonb
        OR r->'observation'->'fault_response' IS NULL
        OR r->'observation'->'fault_response'='null'::jsonb
        OR NOT EXISTS (SELECT 1 FROM artifact_versions v
            JOIN artifacts a ON (a.tenant_id,a.id)=(v.tenant_id,v.artifact_id)
            JOIN workspaces w ON (w.tenant_id,w.id)=(a.tenant_id,a.workspace_id)
            WHERE (v.tenant_id,v.artifact_id,v.version)=
                (NEW.tenant_id,NEW.goal_artifact_id,NEW.goal_artifact_version)
              AND a.status='active' AND v.storage_status='available'
              AND v.scan_status IN ('not_scanned','clean') AND v.media_type='application/json'
              AND v.size_bytes BETWEEN 1 AND 65536 AND v.checksum=NEW.goal_checksum
              AND w.organization_id=(r->'intent'->'request'->'scope'->>'organization_id')::uuid
              AND a.workspace_id=(r->'intent'->'request'->'scope'->>'workspace_id')::uuid) THEN
        RAISE EXCEPTION 'prior fault case binding differs from immutable input receipt' USING
        ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_prior_fault_case_guard BEFORE INSERT OR UPDATE OR DELETE ON
        prior_fault_case_inputs
    FOR EACH ROW EXECUTE FUNCTION gridcrew_prior_fault_case_guard();
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='gridcrew') THEN
        GRANT SELECT,INSERT ON prior_fault_intents,prior_fault_receipts,prior_fault_case_inputs
        TO gridcrew;
    END IF;
END $$;
"""


def upgrade() -> None:
    import_module("migrations.versions.0026_m3_source_read_receipts")._execute(DDL)


def downgrade() -> None:
    import_module("migrations.versions.0026_m3_source_read_receipts")._execute("""
    DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM prior_fault_intents) OR EXISTS (SELECT 1 FROM prior_fault_receipts)
           OR EXISTS (SELECT 1 FROM prior_fault_case_inputs) THEN
            RAISE EXCEPTION 'prior fault history prevents downgrade' USING ERRCODE='23514';
        END IF;
    END $$;
    DROP TABLE prior_fault_case_inputs,prior_fault_receipts,prior_fault_intents;
    DROP FUNCTION gridcrew_prior_fault_case_guard();
    DROP FUNCTION gridcrew_prior_fault_receipt_guard();
    DROP FUNCTION gridcrew_prior_fault_intent_guard();
    """)
