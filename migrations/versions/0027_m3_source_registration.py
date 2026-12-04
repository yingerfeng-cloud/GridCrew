"""Source observation to actual Artifact/Evidence facts; no workflow or evaluation state."""

from typing import Any

from alembic import context, op

revision = "0027_m3_source_registration"
down_revision = "0026_m3_source_read_receipts"
branch_labels = None
depends_on = None

DDL = """
ALTER TABLE connector_source_reads ADD CONSTRAINT uq_source_read_tenant_id UNIQUE (tenant_id, id);
CREATE TABLE connector_source_registrations (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL,
    actor_id UUID NOT NULL,
    source_read_id UUID NOT NULL,
    artifact_id UUID NOT NULL,
    artifact_version INTEGER NOT NULL,
    checksum VARCHAR(64) NOT NULL,
    evidence_id UUID NOT NULL,
    link_id UUID NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT uq_source_registration_target UNIQUE
        (tenant_id, actor_id, source_read_id, artifact_id, artifact_version),
    CONSTRAINT fk_source_registration_read FOREIGN KEY (tenant_id, source_read_id)
        REFERENCES connector_source_reads (tenant_id, id),
    CONSTRAINT fk_source_registration_actor FOREIGN KEY (tenant_id, actor_id)
        REFERENCES tenant_memberships (tenant_id, principal_id),
    CONSTRAINT fk_source_registration_artifact FOREIGN KEY
        (tenant_id, artifact_id, artifact_version)
        REFERENCES artifact_versions (tenant_id, artifact_id, version),
    CONSTRAINT fk_source_registration_evidence FOREIGN KEY (tenant_id, evidence_id)
        REFERENCES evidence (tenant_id, id),
    CONSTRAINT fk_source_registration_link FOREIGN KEY (tenant_id, link_id)
        REFERENCES artifact_evidence_links (tenant_id, id),
    CONSTRAINT ck_source_registration_checksum CHECK (checksum ~ '^[0-9a-f]{64}$')
);
CREATE FUNCTION gridcrew_source_registration_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'source registration is immutable' USING ERRCODE = '23514';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM connector_source_reads r
        JOIN artifact_versions v ON v.tenant_id=r.tenant_id
            AND v.artifact_id=NEW.artifact_id AND v.version=NEW.artifact_version
        JOIN artifacts a ON a.tenant_id=v.tenant_id AND a.id=v.artifact_id
        JOIN workspaces w ON w.tenant_id=a.tenant_id AND w.id=a.workspace_id
        JOIN evidence e ON e.tenant_id=r.tenant_id AND e.id=NEW.evidence_id
        JOIN artifact_evidence_links l ON l.tenant_id=r.tenant_id AND l.id=NEW.link_id
        WHERE r.tenant_id=NEW.tenant_id AND r.id=NEW.source_read_id AND r.actor_id=NEW.actor_id
            AND v.checksum=NEW.checksum AND r.snapshot->'input'->>'expected_checksum'=v.checksum
            AND (r.snapshot->>'size_bytes')::bigint=v.size_bytes
            AND r.snapshot->>'media_type'=v.media_type
            AND v.storage_status='available' AND v.scan_status NOT IN ('blocked','failed')
            AND a.status='active' AND w.status='active'
            AND (r.snapshot->'environment'->'scope'->>'organization_id' IS NULL
                OR r.snapshot->'environment'->'scope'->>'organization_id'=w.organization_id::text)
            AND (r.snapshot->'environment'->'scope'->>'workspace_id' IS NULL
                OR r.snapshot->'environment'->'scope'->>'workspace_id'=a.workspace_id::text)
            AND e.organization_id=w.organization_id AND e.workspace_id=a.workspace_id
            AND e.actor_id=NEW.actor_id AND e.checksum=v.checksum
            AND e.source_kind='connector_diagnostic_read' AND e.verification_status='verified'
            AND e.source='connector-source-read:' || r.id::text
            AND e.request_id=r.snapshot->>'receipt_id'
            AND e.service_or_model_version=r.snapshot->>'service_version'
            AND e.data_time=(r.snapshot->>'data_time')::timestamptz
            AND e.verification_details->>'source_read_id'=r.id::text
            AND e.verification_details->>'request_checksum'=r.request_checksum
            AND e.verification_details->>'response_checksum'=r.response_checksum
            AND l.artifact_id=v.artifact_id AND l.artifact_version=v.version
            AND l.evidence_id=e.id AND l.relation_type='source' AND l.status='active'
            AND l.created_by=NEW.actor_id
    ) THEN
        RAISE EXCEPTION 'source registration requires exact observed source and verified endpoints'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_source_registration_guard BEFORE INSERT OR UPDATE OR DELETE
    ON connector_source_registrations FOR EACH ROW
    EXECUTE FUNCTION gridcrew_source_registration_guard();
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
        IF EXISTS (SELECT 1 FROM connector_source_registrations) THEN
            RAISE EXCEPTION 'source registration history prevents downgrade' USING ERRCODE='23514';
        END IF;
    END $$;
    DROP TABLE connector_source_registrations;
    DROP FUNCTION gridcrew_source_registration_guard();
    ALTER TABLE connector_source_reads DROP CONSTRAINT uq_source_read_tenant_id;
    """)
