"""Require exact concrete source rows for new typed knowledge snapshots."""

from __future__ import annotations

from typing import Any

from alembic import context, op

revision = "0020_m3_knowledge_manifest"
down_revision = "0019_m3_data_scope_references"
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
        CREATE FUNCTION gridcrew_check_knowledge_manifest(t uuid, o uuid, v integer)
        RETURNS void LANGUAGE plpgsql AS $$
        DECLARE body jsonb; expected_count integer; actual_count integer;
        BEGIN
            SELECT snapshot INTO body FROM knowledge_snapshot_versions
                WHERE tenant_id = t AND object_id = o AND version = v;
            -- Existing descriptive versions retain their original meaning and bytes.
            IF body->'definition'->>'kind' IS DISTINCT FROM 'knowledge_snapshot' THEN
                RETURN;
            END IF;
            IF body->>'kind' IS DISTINCT FROM 'knowledge_snapshot'
                OR (body->>'object_id')::uuid IS DISTINCT FROM o
                OR (body->>'version')::integer IS DISTINCT FROM v
                OR (body->'scope'->>'tenant_id')::uuid IS DISTINCT FROM t
                OR jsonb_typeof(body->'definition'->'items') IS DISTINCT FROM 'array'
            THEN
                RAISE EXCEPTION 'invalid typed knowledge manifest' USING ERRCODE = '23514';
            END IF;
            expected_count := jsonb_array_length(body->'definition'->'items');
            SELECT count(*) INTO actual_count FROM knowledge_snapshot_items
                WHERE tenant_id = t AND snapshot_id = o AND snapshot_version = v;
            IF expected_count NOT BETWEEN 1 AND 32 OR actual_count <> expected_count THEN
                RAISE EXCEPTION 'incomplete knowledge source manifest' USING ERRCODE = '23514';
            END IF;
            IF EXISTS (
                SELECT 1 FROM knowledge_snapshot_items i
                LEFT JOIN artifact_versions a ON a.tenant_id = i.tenant_id
                    AND a.artifact_id = i.artifact_id AND a.version = i.artifact_version
                LEFT JOIN evidence e ON e.tenant_id = i.tenant_id AND e.id = i.evidence_id
                WHERE i.tenant_id = t AND i.snapshot_id = o AND i.snapshot_version = v
                    AND (i.checksum IS DISTINCT FROM
                        CASE WHEN i.artifact_id IS NOT NULL THEN a.checksum ELSE e.checksum END
                    OR i.data_time IS DISTINCT FROM
                        CASE WHEN i.artifact_id IS NOT NULL THEN a.created_at
                            ELSE coalesce(e.data_time, e.created_at) END)
            ) THEN
                RAISE EXCEPTION 'knowledge source checksum or time mismatch'
                    USING ERRCODE = '23514';
            END IF;
            IF EXISTS (
                WITH expected AS (
                    SELECT x->>'item_key' AS item_key, x->>'kind' AS kind,
                        (x->>'artifact_id')::uuid AS artifact_id,
                        (x->>'artifact_version')::integer AS artifact_version,
                        (x->>'evidence_id')::uuid AS evidence_id,
                        x->>'checksum' AS checksum, (x->>'data_time')::timestamptz AS data_time,
                        x->>'read_purpose' AS read_purpose
                    FROM jsonb_array_elements(body->'definition'->'items') x
                ), actual AS (
                    SELECT item_key,
                        CASE WHEN artifact_id IS NOT NULL THEN 'artifact' ELSE 'evidence' END,
                        artifact_id, artifact_version, evidence_id,
                        checksum, data_time, read_purpose
                    FROM knowledge_snapshot_items
                    WHERE tenant_id = t AND snapshot_id = o AND snapshot_version = v
                )
                SELECT 1 FROM (
                    (SELECT * FROM expected EXCEPT SELECT * FROM actual)
                    UNION ALL
                    (SELECT * FROM actual EXCEPT SELECT * FROM expected)
                ) difference
            ) THEN
                RAISE EXCEPTION 'knowledge source rows differ from manifest'
                    USING ERRCODE = '23514';
            END IF;
        END $$;

        CREATE FUNCTION gridcrew_require_knowledge_manifest() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_TABLE_NAME = 'knowledge_snapshot_versions' THEN
                PERFORM gridcrew_check_knowledge_manifest(
                    NEW.tenant_id, NEW.object_id, NEW.version);
            ELSE
                PERFORM gridcrew_check_knowledge_manifest(
                    NEW.tenant_id, NEW.snapshot_id, NEW.snapshot_version);
            END IF;
            RETURN NULL;
        END $$;

        CREATE CONSTRAINT TRIGGER trg_knowledge_versions_manifest
            AFTER INSERT ON knowledge_snapshot_versions DEFERRABLE INITIALLY DEFERRED
            FOR EACH ROW EXECUTE FUNCTION gridcrew_require_knowledge_manifest();
        CREATE CONSTRAINT TRIGGER trg_knowledge_items_manifest
            AFTER INSERT ON knowledge_snapshot_items DEFERRABLE INITIALLY DEFERRED
            FOR EACH ROW EXECUTE FUNCTION gridcrew_require_knowledge_manifest();

        CREATE FUNCTION gridcrew_validate_typed_knowledge_time() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE typed boolean; source_time timestamptz; source_active boolean;
        BEGIN
            SELECT snapshot->'definition'->>'kind' = 'knowledge_snapshot' INTO typed
                FROM knowledge_snapshot_versions WHERE tenant_id = NEW.tenant_id
                    AND object_id = NEW.snapshot_id AND version = NEW.snapshot_version;
            IF typed IS DISTINCT FROM TRUE THEN RETURN NEW; END IF;
            IF NEW.artifact_id IS NOT NULL THEN
                SELECT v.created_at, a.status = 'active' INTO source_time, source_active
                    FROM artifact_versions v JOIN artifacts a
                        ON a.tenant_id = v.tenant_id AND a.id = v.artifact_id
                    WHERE v.tenant_id = NEW.tenant_id AND v.artifact_id = NEW.artifact_id
                        AND v.version = NEW.artifact_version FOR SHARE;
            ELSE
                SELECT coalesce(data_time, created_at), verification_status = 'verified'
                    INTO source_time, source_active FROM evidence
                    WHERE tenant_id = NEW.tenant_id AND id = NEW.evidence_id FOR SHARE;
            END IF;
            IF source_active IS DISTINCT FROM TRUE OR source_time IS DISTINCT FROM NEW.data_time
            THEN
                RAISE EXCEPTION 'typed knowledge source time or status mismatch'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END $$;
        CREATE TRIGGER trg_knowledge_items_typed_time BEFORE INSERT ON knowledge_snapshot_items
            FOR EACH ROW EXECUTE FUNCTION gridcrew_validate_typed_knowledge_time();

        DO $$ DECLARE r record; BEGIN
            FOR r IN SELECT tenant_id, object_id, version FROM knowledge_snapshot_versions
                WHERE snapshot->'definition'->>'kind' = 'knowledge_snapshot'
            LOOP
                PERFORM gridcrew_check_knowledge_manifest(r.tenant_id, r.object_id, r.version);
            END LOOP;
        END $$;
    """)


def downgrade() -> None:
    _execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM knowledge_snapshot_versions
                WHERE snapshot->'definition'->>'kind' = 'knowledge_snapshot') THEN
                RAISE EXCEPTION 'cannot discard typed knowledge manifest protection';
            END IF;
        END $$;
        DROP TRIGGER trg_knowledge_items_manifest ON knowledge_snapshot_items;
        DROP TRIGGER trg_knowledge_versions_manifest ON knowledge_snapshot_versions;
        DROP TRIGGER trg_knowledge_items_typed_time ON knowledge_snapshot_items;
        DROP FUNCTION gridcrew_validate_typed_knowledge_time();
        DROP FUNCTION gridcrew_require_knowledge_manifest();
        DROP FUNCTION gridcrew_check_knowledge_manifest(uuid, uuid, integer);
    """)
