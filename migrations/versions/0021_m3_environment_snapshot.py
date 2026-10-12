"""Bind typed private environment snapshots to concrete immutable configuration columns."""

from typing import Any

from alembic import context, op

revision = "0021_m3_environment_snapshot"
down_revision = "0020_m3_knowledge_manifest"
branch_labels = None
depends_on = None


def _execute(script: str) -> None:
    if context.is_offline_mode():
        op.execute(script)
    else:
        connection: Any = op.get_bind().connection
        connection.run_async(lambda conn: conn.execute(script))


def upgrade() -> None:
    _execute("""
        CREATE FUNCTION gridcrew_check_environment_snapshot(
            t uuid, o uuid, v integer, require_active boolean DEFAULT false)
        RETURNS void LANGUAGE plpgsql AS $$
        DECLARE r record; dep jsonb; ref jsonb; target jsonb; c record; parent_org uuid;
            parent_workspace uuid; target_org uuid; target_workspace uuid;
            origin text; port integer;
        BEGIN
            SELECT * INTO r FROM connector_environment_bindings
                WHERE tenant_id = t AND object_id = o AND version = v;
            IF r.snapshot->'definition'->>'kind' IS DISTINCT FROM 'connector_environment' THEN
                RETURN;
            END IF;
            dep := r.snapshot->'definition'->'connector'; ref := dep->'reference';
            target := r.snapshot->'definition'->'target';
            SELECT organization_id, workspace_id INTO parent_org, parent_workspace
                FROM connector_environments WHERE tenant_id=t AND id=o;
            SELECT s.status, s.organization_id, s.workspace_id, value.checksum, value.snapshot,
                value.schema_version INTO c FROM connector_versions value JOIN connectors s
                    ON s.tenant_id=value.tenant_id AND s.id=value.object_id
                WHERE value.tenant_id=t AND value.object_id=r.connector_id
                    AND value.version=r.connector_version;
            target_org := (target->'scope'->>'organization_id')::uuid;
            target_workspace := (target->'scope'->>'workspace_id')::uuid;
            origin := target->'endpoint_allowlist'->>0;
            IF origin !~ '^http://127[.]0[.]0[.]1:[0-9]{4,5}$' THEN
                RAISE EXCEPTION 'invalid typed environment target' USING ERRCODE='23514';
            END IF;
            port := split_part(origin, ':', 3)::integer;
            IF r.snapshot->>'kind' IS DISTINCT FROM 'connector_environment'
                OR (r.snapshot->>'object_id')::uuid IS DISTINCT FROM o
                OR (r.snapshot->>'version')::integer IS DISTINCT FROM v
                OR (r.snapshot->'scope'->>'tenant_id')::uuid IS DISTINCT FROM t
                OR (r.snapshot->'scope'->>'organization_id')::uuid IS DISTINCT FROM parent_org
                OR (r.snapshot->'scope'->>'workspace_id')::uuid IS DISTINCT FROM parent_workspace
                OR r.schema_version<>1 OR r.snapshot->'definition'->'schema_version'<>'1'::jsonb
                OR ref->>'kind' IS DISTINCT FROM 'connector'
                OR (ref->>'object_id')::uuid IS DISTINCT FROM r.connector_id
                OR (ref->>'version')::integer IS DISTINCT FROM r.connector_version
                OR ref->>'checksum' IS DISTINCT FROM c.checksum
                OR ref->'schema_version' IS DISTINCT FROM to_jsonb(c.schema_version)
                OR c.schema_version IS DISTINCT FROM 1
                OR (ref->'scope'->>'tenant_id')::uuid IS DISTINCT FROM t
                OR (ref->'scope'->>'organization_id')::uuid IS DISTINCT FROM c.organization_id
                OR (ref->'scope'->>'workspace_id')::uuid IS DISTINCT FROM c.workspace_id
                OR (c.organization_id IS NOT NULL AND c.organization_id IS DISTINCT FROM parent_org)
                OR (c.workspace_id IS NOT NULL AND c.workspace_id IS DISTINCT FROM parent_workspace)
                OR (require_active AND c.status IS DISTINCT FROM 'active')
                OR dep->>'binding_id' IS DISTINCT FROM c.snapshot->'definition'->>'binding_id'
                OR dep->>'implementation_digest' IS DISTINCT FROM
                    c.snapshot->'definition'->>'implementation_digest'
                OR dep->>'input_schema_checksum' IS DISTINCT FROM
                    c.snapshot->'definition'->>'input_schema_checksum'
                OR dep->>'output_schema_checksum' IS DISTINCT FROM
                    c.snapshot->'definition'->>'output_schema_checksum'
                OR r.snapshot->'definition'->'dependencies' IS DISTINCT FROM jsonb_build_array(dep)
                OR target->>'binding_id' IS DISTINCT FROM
                    'gridcrew.m3.synthetic.documents.connector.v1'
                OR target->>'binding_id' IS DISTINCT FROM dep->>'binding_id'
                OR target->>'protocol_profile' IS DISTINCT FROM
                    'gridcrew.synthetic.documents.http.v1'
                OR (target->'scope'->>'tenant_id')::uuid IS DISTINCT FROM t
                OR (target_org IS NOT NULL AND target_org IS DISTINCT FROM parent_org)
                OR (target_workspace IS NOT NULL
                    AND target_workspace IS DISTINCT FROM parent_workspace)
                OR target->'endpoint_allowlist' IS DISTINCT FROM r.endpoint_allowlist
                OR jsonb_array_length(r.endpoint_allowlist)<>1 OR port NOT BETWEEN 1024 AND 65535
                OR target->>'credential_ref' IS DISTINCT FROM r.credential_ref
                OR (r.credential_ref IS NOT NULL AND
                    r.credential_ref<>'env:GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN')
                OR NOT (target->>'request_timeout_seconds')::integer BETWEEN 1 AND 60
                OR r.endpoint_allowlist_checksum IS DISTINCT FROM
                    encode(sha256(convert_to(gridcrew_m3_canonical_json(r.endpoint_allowlist),
                        'UTF8')),'hex')
                OR r.snapshot->'definition'->>'endpoint_allowlist_checksum' IS DISTINCT FROM
                    r.endpoint_allowlist_checksum
                OR r.snapshot->'definition'->>'target_checksum' IS DISTINCT FROM
                    encode(sha256(convert_to(gridcrew_m3_canonical_json(target),'UTF8')),'hex')
                OR r.checksum IS DISTINCT FROM
                    encode(sha256(convert_to(gridcrew_m3_canonical_json(r.snapshot),'UTF8')),'hex')
                OR c.checksum IS DISTINCT FROM
                    encode(sha256(convert_to(gridcrew_m3_canonical_json(c.snapshot),'UTF8')),'hex')
            THEN
                RAISE EXCEPTION 'typed environment configuration or dependency mismatch'
                    USING ERRCODE='23514';
            END IF;
        END $$;

        CREATE FUNCTION gridcrew_require_environment_snapshot() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
            PERFORM gridcrew_check_environment_snapshot(
                NEW.tenant_id, NEW.object_id, NEW.version, true);
            RETURN NULL;
        END $$;
        CREATE CONSTRAINT TRIGGER trg_environment_bindings_snapshot
            AFTER INSERT ON connector_environment_bindings DEFERRABLE INITIALLY DEFERRED
            FOR EACH ROW EXECUTE FUNCTION gridcrew_require_environment_snapshot();
        DO $$ DECLARE r record; BEGIN
            FOR r IN SELECT tenant_id, object_id, version FROM connector_environment_bindings
                WHERE snapshot->'definition'->>'kind'='connector_environment'
            LOOP
                PERFORM gridcrew_check_environment_snapshot(r.tenant_id,r.object_id,r.version);
            END LOOP;
        END $$;
    """)


def downgrade() -> None:
    _execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM connector_environment_bindings
                WHERE snapshot->'definition'->>'kind'='connector_environment') THEN
                RAISE EXCEPTION 'cannot discard typed environment snapshot protection';
            END IF;
        END $$;
        DROP TRIGGER trg_environment_bindings_snapshot ON connector_environment_bindings;
        DROP FUNCTION gridcrew_require_environment_snapshot();
        DROP FUNCTION gridcrew_check_environment_snapshot(uuid,uuid,integer,boolean);
    """)
