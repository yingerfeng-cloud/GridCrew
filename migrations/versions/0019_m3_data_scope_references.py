"""Concrete immutable foreign keys for typed DataScopePolicy dependencies.

Revision ID: 0019_m3_data_scope_references
Revises: 0018_m3_assembly_release
"""

from collections.abc import Sequence
from typing import Any

from alembic import context, op

revision = "0019_m3_data_scope_references"
down_revision = "0018_m3_assembly_release"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _execute(script: str) -> None:
    if context.is_offline_mode():
        op.execute(script)
    else:
        connection: Any = op.get_bind().connection
        connection.run_async(lambda conn: conn.execute(script))


def upgrade() -> None:
    _execute("""
    CREATE TABLE data_scope_permission_references (
        tenant_id uuid NOT NULL REFERENCES tenants(id),
        object_id uuid NOT NULL,
        version integer NOT NULL,
        permission_policy_id uuid NOT NULL,
        permission_version integer NOT NULL,
        PRIMARY KEY (tenant_id, object_id, version, permission_policy_id, permission_version),
        CONSTRAINT fk_data_scope_permission_parent FOREIGN KEY (tenant_id, object_id, version)
            REFERENCES data_scope_policy_versions(tenant_id, object_id, version),
        CONSTRAINT fk_data_scope_permission_target FOREIGN KEY
            (tenant_id, permission_policy_id, permission_version)
            REFERENCES permission_policy_versions(tenant_id, policy_id, version)
    );
    CREATE TABLE data_scope_workspace_references (
        tenant_id uuid NOT NULL REFERENCES tenants(id),
        object_id uuid NOT NULL,
        version integer NOT NULL,
        organization_id uuid NOT NULL,
        workspace_id uuid NOT NULL,
        PRIMARY KEY (tenant_id, object_id, version, workspace_id),
        CONSTRAINT fk_data_scope_workspace_parent FOREIGN KEY (tenant_id, object_id, version)
            REFERENCES data_scope_policy_versions(tenant_id, object_id, version),
        CONSTRAINT fk_data_scope_workspace_target FOREIGN KEY
            (tenant_id, organization_id, workspace_id)
            REFERENCES workspaces(tenant_id, organization_id, id)
    );
    CREATE FUNCTION gridcrew_validate_data_scope_reference() RETURNS trigger
    LANGUAGE plpgsql AS $$ DECLARE body jsonb; parent_org uuid; parent_workspace uuid;
        target_sha text; target_schema integer;
    BEGIN
        SELECT v.snapshot, s.organization_id, s.workspace_id
            INTO body, parent_org, parent_workspace FROM data_scope_policy_versions v
            JOIN data_scope_policies s ON s.tenant_id = v.tenant_id AND s.id = v.object_id
            WHERE v.tenant_id = NEW.tenant_id AND v.object_id = NEW.object_id
                AND v.version = NEW.version;
        IF body->'definition'->>'kind' IS DISTINCT FROM 'data_scope_policy' THEN
            RAISE EXCEPTION 'data scope reference requires its typed policy version'
                USING ERRCODE = '23514';
        END IF;
        IF TG_TABLE_NAME = 'data_scope_permission_references' THEN
            SELECT checksum, schema_version INTO target_sha, target_schema
                FROM permission_policy_versions WHERE tenant_id = NEW.tenant_id
                    AND policy_id = NEW.permission_policy_id AND version = NEW.permission_version;
            IF NOT EXISTS (SELECT 1 FROM jsonb_array_elements(
                body->'definition'->'permission_policies') refs(ref)
                WHERE ref->>'kind' = 'permission_policy'
                    AND (ref->>'object_id')::uuid = NEW.permission_policy_id
                    AND (ref->>'version')::integer = NEW.permission_version
                    AND ref->>'checksum' = target_sha
                    AND (ref->>'schema_version')::integer = target_schema
                    AND (ref->'scope'->>'tenant_id')::uuid = NEW.tenant_id
                    AND ref->'scope'->>'organization_id' IS NULL
                    AND ref->'scope'->>'workspace_id' IS NULL) THEN
                RAISE EXCEPTION 'data scope permission reference missing or damaged'
                    USING ERRCODE = '23514';
            END IF;
        ELSIF (parent_org IS NOT NULL AND parent_org IS DISTINCT FROM NEW.organization_id)
            OR (parent_workspace IS NOT NULL
                AND parent_workspace IS DISTINCT FROM NEW.workspace_id)
            OR NOT EXISTS (SELECT 1 FROM jsonb_array_elements_text(
                body->'definition'->'workspace_ids') refs(ref)
                    WHERE ref::uuid = NEW.workspace_id) THEN
            RAISE EXCEPTION 'data scope workspace is outside the immutable definition'
                USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER trg_data_scope_permissions_validate BEFORE INSERT
        ON data_scope_permission_references FOR EACH ROW
        EXECUTE FUNCTION gridcrew_validate_data_scope_reference();
    CREATE TRIGGER trg_data_scope_workspaces_validate BEFORE INSERT
        ON data_scope_workspace_references FOR EACH ROW
        EXECUTE FUNCTION gridcrew_validate_data_scope_reference();
    CREATE TRIGGER trg_data_scope_permissions_immutable BEFORE UPDATE OR DELETE
        ON data_scope_permission_references FOR EACH ROW
        EXECUTE FUNCTION gridcrew_reject_immutable_row();
    CREATE TRIGGER trg_data_scope_workspaces_immutable BEFORE UPDATE OR DELETE
        ON data_scope_workspace_references FOR EACH ROW
        EXECUTE FUNCTION gridcrew_reject_immutable_row();
    -- Preserve earlier descriptive bodies unchanged; only typed versions have these dependencies.
    INSERT INTO data_scope_permission_references
        SELECT v.tenant_id, v.object_id, v.version, (ref->>'object_id')::uuid,
            (ref->>'version')::integer FROM data_scope_policy_versions v
            CROSS JOIN LATERAL jsonb_array_elements(
                v.snapshot->'definition'->'permission_policies') refs(ref)
            WHERE v.snapshot->'definition'->>'kind' = 'data_scope_policy';
    INSERT INTO data_scope_workspace_references
        SELECT v.tenant_id, v.object_id, v.version, w.organization_id, w.id
            FROM data_scope_policy_versions v CROSS JOIN LATERAL jsonb_array_elements_text(
                v.snapshot->'definition'->'workspace_ids') refs(ref)
            JOIN workspaces w ON w.tenant_id = v.tenant_id AND w.id = ref::uuid
            WHERE v.snapshot->'definition'->>'kind' = 'data_scope_policy';
    DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM data_scope_policy_versions v
            WHERE v.snapshot->'definition'->>'kind' = 'data_scope_policy' AND (
                jsonb_typeof(v.snapshot->'definition'->'workspace_ids') IS DISTINCT FROM 'array'
                OR jsonb_typeof(v.snapshot->'definition'->'permission_policies')
                    IS DISTINCT FROM 'array'
                OR COALESCE(jsonb_array_length(
                    v.snapshot->'definition'->'permission_policies'), 0) < 1
                OR jsonb_array_length(v.snapshot->'definition'->'workspace_ids') <> (
                    SELECT count(*) FROM data_scope_workspace_references w
                    WHERE w.tenant_id = v.tenant_id AND w.object_id = v.object_id
                        AND w.version = v.version))) THEN
            RAISE EXCEPTION 'existing typed data scope has missing dependency references'
                USING ERRCODE = '23514';
        END IF;
    END $$;
    CREATE FUNCTION gridcrew_check_data_scope_references() RETURNS trigger
    LANGUAGE plpgsql AS $$ DECLARE permissions jsonb; workspaces jsonb; body jsonb;
    BEGIN
        body := NEW.snapshot->'definition';
        IF body->>'kind' IS DISTINCT FROM 'data_scope_policy' THEN RETURN NEW; END IF;
        SELECT jsonb_agg(jsonb_build_array(permission_policy_id, permission_version)
            ORDER BY permission_policy_id, permission_version) INTO permissions
            FROM data_scope_permission_references WHERE tenant_id = NEW.tenant_id
                AND object_id = NEW.object_id AND version = NEW.version;
        SELECT COALESCE(jsonb_agg(to_jsonb(workspace_id) ORDER BY workspace_id), '[]'::jsonb)
            INTO workspaces FROM data_scope_workspace_references WHERE tenant_id = NEW.tenant_id
                AND object_id = NEW.object_id AND version = NEW.version;
        IF permissions IS NULL OR permissions IS DISTINCT FROM (
            SELECT jsonb_agg(jsonb_build_array((ref->>'object_id')::uuid,
                (ref->>'version')::integer) ORDER BY (ref->>'object_id')::uuid,
                (ref->>'version')::integer) FROM jsonb_array_elements(body->'permission_policies')
                    refs(ref)) OR workspaces IS DISTINCT FROM (
            SELECT COALESCE(jsonb_agg(to_jsonb(ref::uuid) ORDER BY ref::uuid), '[]'::jsonb)
                FROM jsonb_array_elements_text(body->'workspace_ids') refs(ref)) THEN
            RAISE EXCEPTION 'data scope dependency references are incomplete or changed'
                USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    END $$;
    CREATE CONSTRAINT TRIGGER trg_data_scope_version_dependencies AFTER INSERT
        ON data_scope_policy_versions DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
        EXECUTE FUNCTION gridcrew_check_data_scope_references();
    DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'gridcrew') THEN
            REVOKE UPDATE, DELETE ON data_scope_permission_references,
                data_scope_workspace_references FROM gridcrew;
        END IF;
    END $$;
    """)


def downgrade() -> None:
    _execute("""
    DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM data_scope_policy_versions
            WHERE snapshot->'definition'->>'kind' = 'data_scope_policy') THEN
            RAISE EXCEPTION 'cannot discard typed data scope dependency history';
        END IF;
    END $$;
    DROP TRIGGER trg_data_scope_version_dependencies ON data_scope_policy_versions;
    DROP TABLE data_scope_permission_references;
    DROP TABLE data_scope_workspace_references;
    DROP FUNCTION gridcrew_check_data_scope_references();
    DROP FUNCTION gridcrew_validate_data_scope_reference();
    """)
