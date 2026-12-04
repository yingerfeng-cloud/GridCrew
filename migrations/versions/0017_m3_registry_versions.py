"""Add independent M3 registries and policies without touching M2 release bodies.

Revision ID: 0017_m3_registry_versions
Revises: 0016_m2_worker_build_scope
Create Date: 2026-10-12
"""

from collections.abc import Sequence
from typing import Any

from alembic import context, op

revision: str = "0017_m3_registry_versions"
down_revision: str | None = "0016_m2_worker_build_scope"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen migration constants; never import current application definitions here.
OBJECTS = (
    ("skill", "skills", "skill_versions"),
    ("workflow", "workflow_definitions", "workflow_definition_versions"),
    ("tool", "tools", "tool_versions"),
    ("connector", "connectors", "connector_versions"),
    ("model_policy", "model_policies", "model_policy_versions"),
    ("autonomy_policy", "autonomy_policies", "autonomy_policy_versions"),
    ("memory_policy", "memory_policies", "memory_policy_versions"),
    ("data_scope_policy", "data_scope_policies", "data_scope_policy_versions"),
    ("prompt", "prompt_templates", "prompt_template_versions"),
    ("connector_environment", "connector_environments", "connector_environment_bindings"),
    ("knowledge_snapshot", "knowledge_snapshots", "knowledge_snapshot_versions"),
)


def _execute_script(script: str) -> None:
    if context.is_offline_mode():
        op.execute(script)
        return
    adapted_connection: Any = op.get_bind().connection
    adapted_connection.run_async(lambda connection: connection.execute(script))


def upgrade() -> None:
    _execute_script("""
        ALTER TABLE workspaces ADD CONSTRAINT uq_workspaces_tenant_org_id
            UNIQUE (tenant_id, organization_id, id);
        CREATE FUNCTION gridcrew_protect_m3_registry_object() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'versioned object cannot be deleted' USING ERRCODE = '55000';
            END IF;
            IF (OLD.id, OLD.tenant_id, OLD.organization_id, OLD.workspace_id,
                OLD.business_key, OLD.created_by, OLD.created_at)
               IS DISTINCT FROM
               (NEW.id, NEW.tenant_id, NEW.organization_id, NEW.workspace_id,
                NEW.business_key, NEW.created_by, NEW.created_at) THEN
                RAISE EXCEPTION 'versioned object identity and scope are immutable'
                    USING ERRCODE = '55000';
            END IF;
            RETURN NEW;
        END $$;
    """)
    _execute_script("""
        CREATE FUNCTION gridcrew_validate_registry_version() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE expected_kind text; stable_table text; parent_org uuid; parent_workspace uuid;
            dep jsonb; ref jsonb; child_kind text; child_stable text; child_versions text;
            child_id_column text; child_org uuid; child_workspace uuid; child_sha text;
        BEGIN
            expected_kind := TG_ARGV[0]; stable_table := TG_ARGV[1];
            EXECUTE format('SELECT organization_id, workspace_id FROM %I '
                'WHERE tenant_id = $1 AND id = $2', stable_table)
                INTO parent_org, parent_workspace USING NEW.tenant_id, NEW.object_id;
            IF NEW.snapshot->>'kind' IS DISTINCT FROM expected_kind
                OR (NEW.snapshot->>'object_id')::uuid IS DISTINCT FROM NEW.object_id
                OR (NEW.snapshot->>'version')::integer IS DISTINCT FROM NEW.version
                OR (NEW.snapshot->'scope'->>'tenant_id')::uuid IS DISTINCT FROM NEW.tenant_id
                OR (NEW.snapshot->'scope'->>'organization_id')::uuid IS DISTINCT FROM parent_org
                OR (NEW.snapshot->'scope'->>'workspace_id')::uuid IS DISTINCT FROM parent_workspace
                OR NEW.snapshot->'definition'->'input_schema'->>'type' IS DISTINCT FROM 'object'
                OR NEW.snapshot->'definition'->'output_schema'->>'type' IS DISTINCT FROM 'object'
                OR NOT COALESCE(NEW.snapshot->'definition'->>'binding_id'
                    ~ '^[a-z][a-z0-9_.-]{0,127}$', FALSE)
                OR NOT COALESCE(NEW.snapshot->'definition'->>'implementation_digest'
                    ~ '^[0-9a-f]{64}$', FALSE)
                OR jsonb_typeof(NEW.snapshot->'definition'->'dependencies')
                    IS DISTINCT FROM 'array'
            THEN
                RAISE EXCEPTION 'invalid registry snapshot identity, scope or binding'
                    USING ERRCODE = '23514';
            END IF;
            IF jsonb_array_length(NEW.snapshot->'definition'->'dependencies') > 64 THEN
                RAISE EXCEPTION 'excessive registry dependencies' USING ERRCODE = '23514';
            END IF;
            FOR dep IN SELECT value FROM jsonb_array_elements(
                NEW.snapshot->'definition'->'dependencies') LOOP
                ref := dep->'reference'; child_kind := ref->>'kind';
                child_id_column := 'object_id';
                CASE child_kind
                    WHEN 'skill' THEN child_stable := 'skills';
                        child_versions := 'skill_versions';
                    WHEN 'workflow' THEN child_stable := 'workflow_definitions';
                        child_versions := 'workflow_definition_versions';
                    WHEN 'tool' THEN child_stable := 'tools'; child_versions := 'tool_versions';
                    WHEN 'connector' THEN child_stable := 'connectors';
                        child_versions := 'connector_versions';
                    WHEN 'model_policy' THEN child_stable := 'model_policies';
                        child_versions := 'model_policy_versions';
                    WHEN 'autonomy_policy' THEN child_stable := 'autonomy_policies';
                        child_versions := 'autonomy_policy_versions';
                    WHEN 'memory_policy' THEN child_stable := 'memory_policies';
                        child_versions := 'memory_policy_versions';
                    WHEN 'data_scope_policy' THEN child_stable := 'data_scope_policies';
                        child_versions := 'data_scope_policy_versions';
                    WHEN 'prompt' THEN child_stable := 'prompt_templates';
                        child_versions := 'prompt_template_versions';
                    WHEN 'connector_environment' THEN child_stable := 'connector_environments';
                        child_versions := 'connector_environment_bindings';
                    WHEN 'knowledge_snapshot' THEN child_stable := 'knowledge_snapshots';
                        child_versions := 'knowledge_snapshot_versions';
                    ELSE RAISE EXCEPTION 'unsupported registry dependency kind'
                        USING ERRCODE = '23514';
                END CASE;
                EXECUTE format('SELECT s.organization_id, s.workspace_id, v.checksum '
                    'FROM %I v JOIN %I s ON s.tenant_id = v.tenant_id AND s.id = v.%I '
                    'WHERE v.tenant_id = $1 AND v.%I = $2 AND v.version = $3',
                    child_versions, child_stable, child_id_column, child_id_column)
                    INTO child_org, child_workspace, child_sha
                    USING NEW.tenant_id, (ref->>'object_id')::uuid, (ref->>'version')::integer;
                IF child_sha IS NULL OR child_sha IS DISTINCT FROM ref->>'checksum'
                    OR (ref->'scope'->>'tenant_id')::uuid IS DISTINCT FROM NEW.tenant_id
                    OR (ref->'scope'->>'organization_id')::uuid IS DISTINCT FROM child_org
                    OR (ref->'scope'->>'workspace_id')::uuid IS DISTINCT FROM child_workspace
                    OR (child_org IS NOT NULL AND child_org IS DISTINCT FROM parent_org)
                    OR (child_workspace IS NOT NULL
                        AND child_workspace IS DISTINCT FROM parent_workspace)
                THEN
                    RAISE EXCEPTION 'registry dependency missing, damaged or outside scope'
                        USING ERRCODE = '23514';
                END IF;
            END LOOP;
            RETURN NEW;
        END $$;
    """)
    for _kind, stable, versions in OBJECTS:
        # Identifiers come only from the frozen OBJECTS tuple, never external input.
        _execute_script(f"""
            CREATE TABLE {stable} (
                id uuid PRIMARY KEY,
                tenant_id uuid NOT NULL REFERENCES tenants(id),
                organization_id uuid,
                workspace_id uuid,
                owner_principal_id uuid NOT NULL,
                business_key varchar(128) NOT NULL,
                name varchar(256) NOT NULL,
                status varchar(32) NOT NULL DEFAULT 'active',
                revision integer NOT NULL DEFAULT 1,
                current_version integer,
                created_by uuid NOT NULL REFERENCES principals(id),
                updated_by uuid NOT NULL REFERENCES principals(id),
                created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
                CONSTRAINT uq_{stable}_tenant_id UNIQUE (tenant_id, id),
                CONSTRAINT uq_{stable}_key UNIQUE (tenant_id, business_key),
                CONSTRAINT fk_{stable}_organization FOREIGN KEY (tenant_id, organization_id)
                    REFERENCES organizations(tenant_id, id),
                CONSTRAINT fk_{stable}_workspace FOREIGN KEY
                    (tenant_id, organization_id, workspace_id)
                    REFERENCES workspaces(tenant_id, organization_id, id),
                CONSTRAINT fk_{stable}_owner FOREIGN KEY (tenant_id, owner_principal_id)
                    REFERENCES tenant_memberships(tenant_id, principal_id),
                CONSTRAINT ck_{stable}_scope CHECK
                    (workspace_id IS NULL OR organization_id IS NOT NULL),
                CONSTRAINT ck_{stable}_status CHECK (status IN ('active', 'disabled')),
                CONSTRAINT ck_{stable}_revision CHECK (revision >= 1)
            );
            CREATE TABLE {versions} (
                tenant_id uuid NOT NULL REFERENCES tenants(id),
                object_id uuid NOT NULL,
                version integer NOT NULL,
                schema_version integer NOT NULL DEFAULT 1,
                snapshot jsonb NOT NULL,
                checksum varchar(64) NOT NULL,
                created_by uuid NOT NULL REFERENCES principals(id),
                created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (tenant_id, object_id, version),
                CONSTRAINT fk_{versions}_object FOREIGN KEY (tenant_id, object_id)
                    REFERENCES {stable}(tenant_id, id),
                CONSTRAINT ck_{versions}_version CHECK (version >= 1 AND schema_version = 1),
                CONSTRAINT ck_{versions}_checksum CHECK (checksum ~ '^[0-9a-f]{{64}}$'),
                CONSTRAINT ck_{versions}_snapshot CHECK (jsonb_typeof(snapshot) = 'object'
                    AND octet_length(snapshot::text) <= 131072)
            );
            ALTER TABLE {stable} ADD CONSTRAINT fk_{stable}_current_version
                FOREIGN KEY (tenant_id, id, current_version)
                REFERENCES {versions}(tenant_id, object_id, version);
            CREATE TRIGGER trg_{stable}_protect BEFORE UPDATE OR DELETE ON {stable}
                FOR EACH ROW EXECUTE FUNCTION gridcrew_protect_m3_registry_object();
            CREATE TRIGGER trg_{versions}_immutable BEFORE UPDATE OR DELETE ON {versions}
                FOR EACH ROW EXECUTE FUNCTION gridcrew_reject_immutable_row();
            DO $$ BEGIN
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'gridcrew') THEN
                    REVOKE UPDATE, DELETE ON {versions} FROM gridcrew;
                    REVOKE DELETE ON {stable} FROM gridcrew;
                END IF;
            END $$;
        """)  # noqa: S608 -- identifiers are frozen migration constants
        if _kind in {"skill", "workflow", "tool", "connector"}:
            _execute_script(f"""
                CREATE TRIGGER trg_{versions}_validate BEFORE INSERT ON {versions}
                    FOR EACH ROW EXECUTE FUNCTION gridcrew_validate_registry_version(
                        '{_kind}', '{stable}');
            """)

    _execute_script("""
        ALTER TABLE connector_environment_bindings
            ADD COLUMN connector_id uuid NOT NULL,
            ADD COLUMN connector_version integer NOT NULL,
            ADD COLUMN endpoint_allowlist jsonb NOT NULL,
            ADD COLUMN endpoint_allowlist_checksum varchar(64) NOT NULL,
            ADD COLUMN credential_ref varchar(512),
            ADD CONSTRAINT fk_connector_environment_connector
                FOREIGN KEY (tenant_id, connector_id, connector_version)
                REFERENCES connector_versions(tenant_id, object_id, version),
            ADD CONSTRAINT ck_connector_environment_allowlist CHECK (
                jsonb_typeof(endpoint_allowlist) = 'array'
                AND jsonb_array_length(endpoint_allowlist) BETWEEN 1 AND 16
                AND endpoint_allowlist_checksum ~ '^[0-9a-f]{64}$'),
            ADD CONSTRAINT ck_connector_environment_credential_ref CHECK (
                credential_ref IS NULL OR credential_ref ~ '^(env|secret):[a-zA-Z0-9_./-]+$');

        CREATE TABLE knowledge_snapshot_items (
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            snapshot_id uuid NOT NULL,
            snapshot_version integer NOT NULL,
            item_key varchar(128) NOT NULL,
            artifact_id uuid,
            artifact_version integer,
            evidence_id uuid,
            checksum varchar(64) NOT NULL,
            data_time timestamptz NOT NULL,
            read_purpose varchar(64) NOT NULL,
            PRIMARY KEY (tenant_id, snapshot_id, snapshot_version, item_key),
            CONSTRAINT fk_knowledge_items_snapshot FOREIGN KEY
                (tenant_id, snapshot_id, snapshot_version)
                REFERENCES knowledge_snapshot_versions(tenant_id, object_id, version),
            CONSTRAINT fk_knowledge_items_artifact FOREIGN KEY
                (tenant_id, artifact_id, artifact_version)
                REFERENCES artifact_versions(tenant_id, artifact_id, version),
            CONSTRAINT fk_knowledge_items_evidence FOREIGN KEY (tenant_id, evidence_id)
                REFERENCES evidence(tenant_id, id),
            CONSTRAINT ck_knowledge_items_source CHECK (
                (artifact_id IS NOT NULL AND artifact_version IS NOT NULL
                    AND artifact_version >= 1 AND evidence_id IS NULL)
                OR (artifact_id IS NULL AND artifact_version IS NULL AND evidence_id IS NOT NULL)),
            CONSTRAINT ck_knowledge_items_checksum CHECK (checksum ~ '^[0-9a-f]{64}$'),
            CONSTRAINT ck_knowledge_items_purpose CHECK (read_purpose IN
                ('task_context', 'evaluation_context', 'assembly_reference'))
        );
        CREATE TRIGGER trg_knowledge_items_immutable
            BEFORE UPDATE OR DELETE ON knowledge_snapshot_items
            FOR EACH ROW EXECUTE FUNCTION gridcrew_reject_immutable_row();

        CREATE FUNCTION gridcrew_validate_knowledge_source() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE target_org uuid; target_workspace uuid; source_org uuid;
            source_workspace uuid; source_sha text; source_ready boolean;
        BEGIN
            SELECT organization_id, workspace_id INTO target_org, target_workspace
                FROM knowledge_snapshots WHERE tenant_id = NEW.tenant_id AND id = NEW.snapshot_id;
            IF NEW.artifact_id IS NOT NULL THEN
                SELECT w.organization_id, a.workspace_id, v.checksum,
                    v.storage_status = 'available' AND v.scan_status = 'clean'
                    INTO source_org, source_workspace, source_sha, source_ready
                    FROM artifact_versions v JOIN artifacts a
                        ON a.tenant_id = v.tenant_id AND a.id = v.artifact_id
                    LEFT JOIN workspaces w
                        ON w.tenant_id = a.tenant_id AND w.id = a.workspace_id
                    WHERE v.tenant_id = NEW.tenant_id AND v.artifact_id = NEW.artifact_id
                        AND v.version = NEW.artifact_version;
            ELSE
                SELECT organization_id, workspace_id, checksum, verification_status = 'verified'
                    INTO source_org, source_workspace, source_sha, source_ready FROM evidence
                    WHERE tenant_id = NEW.tenant_id AND id = NEW.evidence_id;
            END IF;
            IF source_sha IS DISTINCT FROM NEW.checksum OR source_ready IS DISTINCT FROM TRUE
                OR (source_org IS NOT NULL AND source_org IS DISTINCT FROM target_org)
                OR (source_workspace IS NOT NULL
                    AND source_workspace IS DISTINCT FROM target_workspace)
            THEN
                RAISE EXCEPTION 'knowledge source unavailable, damaged or outside scope'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END $$;
        CREATE TRIGGER trg_knowledge_items_source BEFORE INSERT ON knowledge_snapshot_items
            FOR EACH ROW EXECUTE FUNCTION gridcrew_validate_knowledge_source();
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'gridcrew') THEN
                REVOKE UPDATE, DELETE ON knowledge_snapshot_items FROM gridcrew;
            END IF;
        END $$;
    """)


def downgrade() -> None:
    for _, stable, _versions in OBJECTS:
        _execute_script(f"""
            DO $$ BEGIN
                IF EXISTS (SELECT 1 FROM {stable}) THEN
                    RAISE EXCEPTION 'cannot discard M3 versioned history';
                END IF;
            END $$;
        """)  # noqa: S608 -- identifiers are frozen migration constants
    _execute_script("""
        DROP TABLE knowledge_snapshot_items;
        DROP FUNCTION gridcrew_validate_knowledge_source();
    """)
    for _, stable, versions in reversed(OBJECTS):
        _execute_script(f"""
            ALTER TABLE {stable} DROP CONSTRAINT fk_{stable}_current_version;
            DROP TABLE {versions};
            DROP TABLE {stable};
        """)
    _execute_script("""
        DROP FUNCTION gridcrew_protect_m3_registry_object();
        DROP FUNCTION gridcrew_validate_registry_version();
        ALTER TABLE workspaces DROP CONSTRAINT uq_workspaces_tenant_org_id;
    """)
