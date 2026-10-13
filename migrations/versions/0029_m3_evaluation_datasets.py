"""Independent evaluation datasets with immutable source-bound versions, without run state."""

from typing import Any

from alembic import context, op

revision = "0029_m3_evaluation_datasets"
down_revision = "0028_m3_source_intent"
branch_labels = None
depends_on = None

DDL = """
ALTER TABLE connector_source_registrations ADD CONSTRAINT uq_source_registration_tenant
    UNIQUE (tenant_id,id);
CREATE TABLE evaluation_datasets (
    id UUID PRIMARY KEY, tenant_id UUID NOT NULL, organization_id UUID NOT NULL,
    workspace_id UUID NOT NULL, owner_principal_id UUID NOT NULL,
    business_key VARCHAR(128) NOT NULL, name VARCHAR(256) NOT NULL,
    status VARCHAR(16) NOT NULL, current_version INTEGER NOT NULL,
    CONSTRAINT uq_evaluation_dataset_tenant UNIQUE (tenant_id,id),
    CONSTRAINT uq_evaluation_dataset_key UNIQUE (tenant_id,business_key),
    CONSTRAINT fk_evaluation_dataset_workspace FOREIGN KEY (tenant_id,organization_id,workspace_id)
        REFERENCES workspaces (tenant_id,organization_id,id),
    CONSTRAINT fk_evaluation_dataset_owner FOREIGN KEY (tenant_id,owner_principal_id)
        REFERENCES tenant_memberships (tenant_id,principal_id),
    CONSTRAINT ck_evaluation_dataset_state CHECK (status IN ('active','disabled')
        AND current_version>=1)
);
CREATE TABLE dataset_versions (
    tenant_id UUID NOT NULL, dataset_id UUID NOT NULL, version INTEGER NOT NULL,
    snapshot JSONB NOT NULL, checksum VARCHAR(64) NOT NULL,
    created_by UUID NOT NULL, created_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (tenant_id,dataset_id,version),
    CONSTRAINT fk_dataset_version_object FOREIGN KEY (tenant_id,dataset_id)
        REFERENCES evaluation_datasets (tenant_id,id),
    CONSTRAINT fk_dataset_version_creator FOREIGN KEY (tenant_id,created_by)
        REFERENCES tenant_memberships (tenant_id,principal_id),
    CONSTRAINT ck_dataset_version_snapshot CHECK (version>=1 AND checksum ~ '^[0-9a-f]{64}$'
        AND jsonb_typeof(snapshot)='object' AND octet_length(snapshot::text)<=32768)
);
ALTER TABLE evaluation_datasets ADD CONSTRAINT fk_evaluation_dataset_current
    FOREIGN KEY (tenant_id,id,current_version) REFERENCES dataset_versions
    (tenant_id,dataset_id,version) DEFERRABLE INITIALLY DEFERRED;
CREATE TABLE dataset_fixtures (
    tenant_id UUID NOT NULL, dataset_id UUID NOT NULL, dataset_version INTEGER NOT NULL,
    fixture_key VARCHAR(128) NOT NULL, source_version INTEGER NOT NULL,
    source_registration_id UUID NOT NULL, artifact_id UUID NOT NULL,
    artifact_version INTEGER NOT NULL, evidence_id UUID NOT NULL,
    PRIMARY KEY (tenant_id,dataset_id,dataset_version,fixture_key,source_version),
    CONSTRAINT fk_dataset_fixture_version FOREIGN KEY (tenant_id,dataset_id,dataset_version)
        REFERENCES dataset_versions (tenant_id,dataset_id,version),
    CONSTRAINT fk_dataset_fixture_provenance FOREIGN KEY (tenant_id,source_registration_id)
        REFERENCES connector_source_registrations (tenant_id,id),
    CONSTRAINT fk_dataset_fixture_artifact FOREIGN KEY (tenant_id,artifact_id,artifact_version)
        REFERENCES artifact_versions (tenant_id,artifact_id,version),
    CONSTRAINT fk_dataset_fixture_evidence FOREIGN KEY (tenant_id,evidence_id)
        REFERENCES evidence (tenant_id,id)
);
CREATE FUNCTION gridcrew_dataset_version_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'dataset versions are immutable' USING ERRCODE='23514';
    END IF;
    IF NEW.snapshot->>'dataset_id' IS DISTINCT FROM NEW.dataset_id::text
        OR NEW.snapshot->>'tenant_id' IS DISTINCT FROM NEW.tenant_id::text
        OR NEW.snapshot->>'version' IS DISTINCT FROM NEW.version::text
        OR NEW.snapshot->>'preset_checksum' IS DISTINCT FROM
            '3e9535e9ba90c441078b6b7a6d62dc49b28e09640938f3e624887b0cd832e54e'
        OR NEW.snapshot->>'case_count' IS DISTINCT FROM '60'
        OR NEW.snapshot->>'qualification' IS DISTINCT FROM
            'registered_sources_runtime_validation_pending'
        OR jsonb_array_length(NEW.snapshot->'fixtures') IS DISTINCT FROM 20
        OR NOT EXISTS (SELECT 1 FROM evaluation_datasets d WHERE d.tenant_id=NEW.tenant_id
            AND d.id=NEW.dataset_id AND NEW.snapshot->>'organization_id'=d.organization_id::text
            AND NEW.snapshot->>'workspace_id'=d.workspace_id::text) THEN
        RAISE EXCEPTION 'dataset version identity or corpus mismatch' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_dataset_version_guard BEFORE INSERT OR UPDATE OR DELETE ON dataset_versions
    FOR EACH ROW EXECUTE FUNCTION gridcrew_dataset_version_guard();
CREATE FUNCTION gridcrew_dataset_fixture_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'dataset fixture references are immutable' USING ERRCODE='23514';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM dataset_versions v JOIN evaluation_datasets d
            ON d.tenant_id=v.tenant_id AND d.id=v.dataset_id
        JOIN connector_source_registrations r ON r.tenant_id=v.tenant_id
            AND r.id=NEW.source_registration_id
        JOIN artifact_versions a ON a.tenant_id=r.tenant_id AND a.artifact_id=r.artifact_id
            AND a.version=r.artifact_version
        JOIN artifacts parent ON parent.tenant_id=a.tenant_id AND parent.id=a.artifact_id
        JOIN artifact_evidence_links l ON l.tenant_id=r.tenant_id AND l.id=r.link_id
        JOIN evidence e ON e.tenant_id=r.tenant_id AND e.id=r.evidence_id
        JOIN connector_source_reads src ON src.tenant_id=r.tenant_id AND src.id=r.source_read_id
        CROSS JOIN LATERAL jsonb_array_elements(v.snapshot->'fixtures') f
        WHERE v.tenant_id=NEW.tenant_id AND v.dataset_id=NEW.dataset_id
            AND v.version=NEW.dataset_version AND f->>'fixture_key'=NEW.fixture_key
            AND f->>'source_version'=NEW.source_version::text
            AND f->>'source_registration_id'=r.id::text AND f->>'source_read_id'=src.id::text
            AND f->'artifact'->>'artifact_id'=a.artifact_id::text
            AND f->'artifact'->>'artifact_version'=a.version::text
            AND f->'artifact'->>'checksum'=a.checksum AND f->>'checksum'=a.checksum
            AND f->>'size_bytes'=a.size_bytes::text AND f->>'media_type'=a.media_type
            AND f->>'evidence_id'=e.id::text AND f->>'data_time'=src.snapshot->>'data_time'
            AND r.artifact_id=NEW.artifact_id AND r.artifact_version=NEW.artifact_version
            AND r.evidence_id=NEW.evidence_id AND l.status='active'
            AND a.storage_status='available' AND a.scan_status NOT IN ('blocked','failed')
            AND e.verification_status='verified' AND parent.workspace_id=d.workspace_id
            AND src.snapshot->'input'->>'document_key'=NEW.fixture_key
            AND src.snapshot->'input'->>'document_version'=NEW.source_version::text
    ) THEN
        RAISE EXCEPTION 'dataset fixture requires exact active source lineage'
            USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_dataset_fixture_guard BEFORE INSERT OR UPDATE OR DELETE ON dataset_fixtures
    FOR EACH ROW EXECUTE FUNCTION gridcrew_dataset_fixture_guard();
CREATE FUNCTION gridcrew_dataset_count_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (SELECT count(*) FROM dataset_fixtures f WHERE f.tenant_id=NEW.tenant_id
        AND f.dataset_id=NEW.dataset_id AND f.dataset_version=NEW.version) <> 20 THEN
        RAISE EXCEPTION 'dataset requires all twenty fixture references' USING ERRCODE='23514';
    END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER trg_dataset_count_guard AFTER INSERT ON dataset_versions
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION gridcrew_dataset_count_guard();
CREATE FUNCTION gridcrew_dataset_object_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP='DELETE' THEN
        RAISE EXCEPTION 'dataset history cannot be deleted' USING ERRCODE='23514';
    END IF;
    IF (OLD.id,OLD.tenant_id,OLD.organization_id,OLD.workspace_id,OLD.owner_principal_id,
        OLD.business_key,OLD.name) IS DISTINCT FROM
        (NEW.id,NEW.tenant_id,NEW.organization_id,NEW.workspace_id,NEW.owner_principal_id,
        NEW.business_key,NEW.name)
        OR NEW.current_version NOT IN (OLD.current_version,OLD.current_version+1) THEN
        RAISE EXCEPTION 'dataset identity or version progression cannot change'
            USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_dataset_object_guard BEFORE UPDATE OR DELETE ON evaluation_datasets
    FOR EACH ROW EXECUTE FUNCTION gridcrew_dataset_object_guard();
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
        IF EXISTS (SELECT 1 FROM evaluation_datasets) THEN
            RAISE EXCEPTION 'dataset history prevents downgrade' USING ERRCODE='23514';
        END IF;
    END $$;
    ALTER TABLE evaluation_datasets DROP CONSTRAINT fk_evaluation_dataset_current;
    DROP TABLE dataset_fixtures; DROP TABLE dataset_versions; DROP TABLE evaluation_datasets;
    DROP FUNCTION gridcrew_dataset_count_guard(); DROP FUNCTION gridcrew_dataset_fixture_guard();
    DROP FUNCTION gridcrew_dataset_version_guard();
    DROP FUNCTION gridcrew_dataset_object_guard();
    ALTER TABLE connector_source_registrations DROP CONSTRAINT uq_source_registration_tenant;
    """)
