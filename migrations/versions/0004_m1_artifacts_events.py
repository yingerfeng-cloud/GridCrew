"""Create M1 artifact, evidence, audit, and delivery facts.

Revision ID: 0004_m1_artifacts_events
Revises: 0003_m1_access_governance
Create Date: 2026-09-20
"""

from collections.abc import Sequence
from typing import Any

from alembic import context, op

revision: str = "0004_m1_artifacts_events"
down_revision: str | None = "0003_m1_access_governance"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _execute_script(script: str) -> None:
    if context.is_offline_mode():
        op.execute(script)
        return
    adapted_connection: Any = op.get_bind().connection
    adapted_connection.run_async(lambda connection: connection.execute(script))


def upgrade() -> None:
    _execute_script(
        """
        CREATE TABLE artifacts (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            workspace_id uuid NOT NULL,
            business_key varchar(128) NOT NULL,
            title varchar(512) NOT NULL,
            status varchar(32) NOT NULL DEFAULT 'active',
            current_version integer,
            version integer NOT NULL DEFAULT 1,
            created_by uuid NOT NULL REFERENCES principals(id),
            updated_by uuid NOT NULL REFERENCES principals(id),
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_artifacts_tenant_id_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_artifacts_tenant_business_key UNIQUE (tenant_id, business_key),
            CONSTRAINT fk_artifacts_workspace FOREIGN KEY (
                tenant_id, workspace_id
            ) REFERENCES workspaces(tenant_id, id),
            CONSTRAINT ck_artifacts_status CHECK (status IN ('active', 'disabled')),
            CONSTRAINT ck_artifacts_version CHECK (version >= 1)
        );

        CREATE TABLE artifact_uploads (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            actor_id uuid NOT NULL REFERENCES principals(id),
            operation_id uuid NOT NULL,
            artifact_id uuid NOT NULL,
            requested_metadata jsonb NOT NULL,
            schema_version integer NOT NULL DEFAULT 1,
            staging_key varchar(1024),
            state varchar(32) NOT NULL,
            checksum varchar(64),
            size_bytes bigint NOT NULL DEFAULT 0,
            error_code varchar(128),
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_artifact_uploads_tenant_id_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_artifact_uploads_operation UNIQUE (
                tenant_id, actor_id, operation_id
            ),
            CONSTRAINT fk_artifact_uploads_artifact FOREIGN KEY (
                tenant_id, artifact_id
            ) REFERENCES artifacts(tenant_id, id),
            CONSTRAINT ck_artifact_uploads_state CHECK (
                state IN (
                    'received', 'validated', 'staged', 'pending_storage',
                    'committed', 'failed', 'aborted'
                )
            ),
            CONSTRAINT ck_artifact_uploads_schema CHECK (schema_version >= 1),
            CONSTRAINT ck_artifact_uploads_size CHECK (size_bytes >= 0)
        );

        CREATE TABLE artifact_versions (
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            artifact_id uuid NOT NULL,
            version integer NOT NULL,
            object_key varchar(1024) NOT NULL,
            checksum varchar(64) NOT NULL,
            size_bytes bigint NOT NULL,
            media_type varchar(128) NOT NULL,
            storage_status varchar(32) NOT NULL,
            created_by uuid NOT NULL REFERENCES principals(id),
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (tenant_id, artifact_id, version),
            CONSTRAINT uq_artifact_versions_object_key UNIQUE (object_key),
            CONSTRAINT fk_artifact_versions_artifact FOREIGN KEY (
                tenant_id, artifact_id
            ) REFERENCES artifacts(tenant_id, id),
            CONSTRAINT ck_artifact_versions_version CHECK (version >= 1),
            CONSTRAINT ck_artifact_versions_size CHECK (size_bytes > 0),
            CONSTRAINT ck_artifact_versions_storage_status CHECK (
                storage_status IN ('pending_storage', 'available', 'failed')
            )
        );

        ALTER TABLE artifacts
        ADD CONSTRAINT fk_artifacts_current_version FOREIGN KEY (
            tenant_id, id, current_version
        ) REFERENCES artifact_versions(tenant_id, artifact_id, version);

        CREATE FUNCTION gridcrew_protect_artifact_version() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'artifact version cannot be deleted'
                    USING ERRCODE = '55000';
            END IF;
            IF (OLD.tenant_id, OLD.artifact_id, OLD.version, OLD.object_key, OLD.checksum,
                OLD.size_bytes, OLD.media_type, OLD.created_by, OLD.created_at)
               IS DISTINCT FROM
               (NEW.tenant_id, NEW.artifact_id, NEW.version, NEW.object_key, NEW.checksum,
                NEW.size_bytes, NEW.media_type, NEW.created_by, NEW.created_at) THEN
                RAISE EXCEPTION 'artifact version content is immutable'
                    USING ERRCODE = '55000';
            END IF;
            RETURN NEW;
        END;
        $$;

        CREATE TRIGGER trg_artifact_versions_protect
        BEFORE UPDATE OR DELETE ON artifact_versions
        FOR EACH ROW EXECUTE FUNCTION gridcrew_protect_artifact_version();

        CREATE TABLE evidence (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            source_kind varchar(64) NOT NULL,
            source varchar(1024) NOT NULL,
            request_id varchar(256),
            service_or_model_version varchar(256),
            data_time timestamptz,
            checksum varchar(64) NOT NULL,
            verification_status varchar(32) NOT NULL,
            verification_details jsonb NOT NULL,
            schema_version integer NOT NULL DEFAULT 1,
            actor_id uuid NOT NULL REFERENCES principals(id),
            correlation_id varchar(256) NOT NULL,
            trace_id varchar(64) NOT NULL,
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_evidence_tenant_id_id UNIQUE (tenant_id, id),
            CONSTRAINT ck_evidence_schema CHECK (schema_version >= 1),
            CONSTRAINT ck_evidence_verification_status CHECK (
                verification_status IN ('unverified', 'verified', 'failed')
            )
        );

        CREATE TRIGGER trg_evidence_immutable
        BEFORE UPDATE OR DELETE ON evidence
        FOR EACH ROW EXECUTE FUNCTION gridcrew_reject_immutable_row();

        CREATE TABLE artifact_evidence_links (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            artifact_id uuid NOT NULL,
            artifact_version integer NOT NULL,
            evidence_id uuid NOT NULL,
            relation_type varchar(64) NOT NULL,
            status varchar(32) NOT NULL DEFAULT 'active',
            created_by uuid NOT NULL REFERENCES principals(id),
            revoked_by uuid REFERENCES principals(id),
            revoked_at timestamptz,
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_artifact_evidence_links_tenant_id_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_artifact_evidence_links_relation UNIQUE (
                tenant_id, artifact_id, artifact_version, evidence_id, relation_type
            ),
            CONSTRAINT fk_artifact_evidence_links_artifact_version FOREIGN KEY (
                tenant_id, artifact_id, artifact_version
            ) REFERENCES artifact_versions(tenant_id, artifact_id, version),
            CONSTRAINT fk_artifact_evidence_links_evidence FOREIGN KEY (
                tenant_id, evidence_id
            ) REFERENCES evidence(tenant_id, id),
            CONSTRAINT ck_artifact_evidence_links_revocation CHECK (
                (status = 'active' AND revoked_by IS NULL AND revoked_at IS NULL)
                OR (status = 'revoked' AND revoked_by IS NOT NULL AND revoked_at IS NOT NULL)
            )
        );

        CREATE FUNCTION gridcrew_protect_artifact_evidence_link() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'artifact evidence link cannot be deleted'
                    USING ERRCODE = '55000';
            END IF;
            IF OLD.status = 'revoked' OR
               (OLD.id, OLD.tenant_id, OLD.artifact_id, OLD.artifact_version,
                OLD.evidence_id, OLD.relation_type, OLD.created_by, OLD.created_at)
               IS DISTINCT FROM
               (NEW.id, NEW.tenant_id, NEW.artifact_id, NEW.artifact_version,
                NEW.evidence_id, NEW.relation_type, NEW.created_by, NEW.created_at) THEN
                RAISE EXCEPTION 'artifact evidence link facts are immutable'
                    USING ERRCODE = '55000';
            END IF;
            RETURN NEW;
        END;
        $$;

        CREATE TRIGGER trg_artifact_evidence_links_protect
        BEFORE UPDATE OR DELETE ON artifact_evidence_links
        FOR EACH ROW EXECUTE FUNCTION gridcrew_protect_artifact_evidence_link();

        CREATE TABLE audit_events (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            actor_id uuid NOT NULL REFERENCES principals(id),
            actor_type varchar(32) NOT NULL,
            action varchar(256) NOT NULL,
            object_type varchar(128) NOT NULL,
            object_id uuid NOT NULL,
            before_summary jsonb,
            after_summary jsonb,
            reason text,
            result varchar(32) NOT NULL,
            policy_versions jsonb NOT NULL,
            schema_version integer NOT NULL DEFAULT 1,
            correlation_id varchar(256) NOT NULL,
            trace_id varchar(64) NOT NULL,
            occurred_at timestamptz NOT NULL,
            CONSTRAINT ck_audit_events_schema CHECK (schema_version >= 1)
        );

        CREATE TRIGGER trg_audit_events_immutable
        BEFORE UPDATE OR DELETE ON audit_events
        FOR EACH ROW EXECUTE FUNCTION gridcrew_reject_immutable_row();

        CREATE TABLE security_audit_events (
            id uuid PRIMARY KEY,
            tenant_id uuid REFERENCES tenants(id),
            principal_id uuid REFERENCES principals(id),
            category varchar(128) NOT NULL,
            result varchar(32) NOT NULL,
            source_fingerprint varchar(128) NOT NULL,
            correlation_id varchar(256) NOT NULL,
            trace_id varchar(64) NOT NULL,
            occurred_at timestamptz NOT NULL
        );

        CREATE TRIGGER trg_security_audit_events_immutable
        BEFORE UPDATE OR DELETE ON security_audit_events
        FOR EACH ROW EXECUTE FUNCTION gridcrew_reject_immutable_row();

        CREATE TABLE outbox_events (
            event_id uuid PRIMARY KEY,
            event_type varchar(256) NOT NULL,
            schema_version integer NOT NULL,
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            organization_id uuid,
            workspace_id uuid,
            actor_id uuid NOT NULL REFERENCES principals(id),
            actor_type varchar(32) NOT NULL,
            occurred_at timestamptz NOT NULL,
            producer varchar(128) NOT NULL,
            correlation_id varchar(256) NOT NULL,
            causation_id varchar(256),
            trace_id varchar(64) NOT NULL,
            idempotency_key varchar(256) NOT NULL,
            aggregate_type varchar(128) NOT NULL,
            aggregate_id uuid NOT NULL,
            aggregate_version integer NOT NULL,
            payload jsonb NOT NULL,
            status varchar(32) NOT NULL DEFAULT 'pending',
            attempt_count integer NOT NULL DEFAULT 0,
            available_at timestamptz NOT NULL,
            lease_owner varchar(256),
            lease_expires_at timestamptz,
            last_error_code varchar(128),
            CONSTRAINT uq_outbox_events_idempotency UNIQUE (tenant_id, idempotency_key),
            CONSTRAINT fk_outbox_events_organization FOREIGN KEY (
                tenant_id, organization_id
            ) REFERENCES organizations(tenant_id, id),
            CONSTRAINT fk_outbox_events_workspace FOREIGN KEY (
                tenant_id, workspace_id
            ) REFERENCES workspaces(tenant_id, id),
            CONSTRAINT ck_outbox_events_schema CHECK (schema_version >= 1),
            CONSTRAINT ck_outbox_events_aggregate_version CHECK (aggregate_version >= 1),
            CONSTRAINT ck_outbox_events_attempt_count CHECK (attempt_count >= 0),
            CONSTRAINT ck_outbox_events_status CHECK (
                status IN ('pending', 'leased', 'delivered', 'quarantined')
            )
        );

        CREATE FUNCTION gridcrew_protect_outbox_envelope() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF (OLD.event_id, OLD.event_type, OLD.schema_version, OLD.tenant_id,
                OLD.organization_id, OLD.workspace_id, OLD.actor_id, OLD.actor_type,
                OLD.occurred_at, OLD.producer, OLD.correlation_id, OLD.causation_id,
                OLD.trace_id, OLD.idempotency_key, OLD.aggregate_type, OLD.aggregate_id,
                OLD.aggregate_version, OLD.payload)
               IS DISTINCT FROM
               (NEW.event_id, NEW.event_type, NEW.schema_version, NEW.tenant_id,
                NEW.organization_id, NEW.workspace_id, NEW.actor_id, NEW.actor_type,
                NEW.occurred_at, NEW.producer, NEW.correlation_id, NEW.causation_id,
                NEW.trace_id, NEW.idempotency_key, NEW.aggregate_type, NEW.aggregate_id,
                NEW.aggregate_version, NEW.payload) THEN
                RAISE EXCEPTION 'outbox event envelope is immutable'
                    USING ERRCODE = '55000';
            END IF;
            RETURN NEW;
        END;
        $$;

        CREATE TRIGGER trg_outbox_events_protect_envelope
        BEFORE UPDATE ON outbox_events
        FOR EACH ROW EXECUTE FUNCTION gridcrew_protect_outbox_envelope();

        CREATE TABLE inbox_receipts (
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            consumer_name varchar(256) NOT NULL,
            event_id uuid NOT NULL,
            processed_at timestamptz NOT NULL,
            result varchar(32) NOT NULL,
            PRIMARY KEY (tenant_id, consumer_name, event_id)
        );

        CREATE TRIGGER trg_inbox_receipts_immutable
        BEFORE UPDATE OR DELETE ON inbox_receipts
        FOR EACH ROW EXECUTE FUNCTION gridcrew_reject_immutable_row();

        CREATE TABLE projection_checkpoints (
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            projector_name varchar(256) NOT NULL,
            aggregate_id uuid NOT NULL,
            applied_version integer NOT NULL,
            updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (tenant_id, projector_name, aggregate_id),
            CONSTRAINT ck_projection_version CHECK (applied_version >= 1)
        );

        CREATE INDEX ix_artifacts_workspace ON artifacts (tenant_id, workspace_id);
        CREATE INDEX ix_artifact_uploads_state ON artifact_uploads (tenant_id, state);
        CREATE INDEX ix_evidence_tenant_created ON evidence (tenant_id, created_at);
        CREATE INDEX ix_audit_events_tenant_occurred
            ON audit_events (tenant_id, occurred_at);
        CREATE INDEX ix_security_audit_events_occurred
            ON security_audit_events (occurred_at);
        CREATE INDEX ix_outbox_events_claim
            ON outbox_events (status, available_at, lease_expires_at);

        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'gridcrew') THEN
                REVOKE ALL PRIVILEGES ON alembic_version FROM gridcrew;
                REVOKE INSERT, UPDATE ON gridcrew_platform_metadata FROM gridcrew;
                REVOKE DELETE ON artifact_versions FROM gridcrew;
                REVOKE UPDATE, DELETE ON evidence FROM gridcrew;
                REVOKE UPDATE, DELETE ON audit_events FROM gridcrew;
                REVOKE UPDATE, DELETE ON security_audit_events FROM gridcrew;
                REVOKE UPDATE, DELETE ON inbox_receipts FROM gridcrew;
                REVOKE DELETE ON outbox_events FROM gridcrew;
            END IF;
        END;
        $$;
        """
    )


def downgrade() -> None:
    _execute_script(
        """
        DROP TABLE projection_checkpoints;
        DROP TABLE inbox_receipts;
        DROP TRIGGER trg_outbox_events_protect_envelope ON outbox_events;
        DROP FUNCTION gridcrew_protect_outbox_envelope();
        DROP TABLE outbox_events;
        DROP TABLE security_audit_events;
        DROP TABLE audit_events;
        DROP TABLE artifact_evidence_links;
        DROP FUNCTION gridcrew_protect_artifact_evidence_link();
        DROP TABLE evidence;
        ALTER TABLE artifacts DROP CONSTRAINT fk_artifacts_current_version;
        DROP TRIGGER trg_artifact_versions_protect ON artifact_versions;
        DROP FUNCTION gridcrew_protect_artifact_version();
        DROP TABLE artifact_versions;
        DROP TABLE artifact_uploads;
        DROP TABLE artifacts;
        """
    )
