"""Extend the same release identity with immutable drafts and closed qualification facts.

Revision ID: 0018_m3_assembly_release
Revises: 0017_m3_registry_versions
Create Date: 2026-10-12
"""

from collections.abc import Sequence
from typing import Any

from alembic import context, op

revision: str = "0018_m3_assembly_release"
down_revision: str | None = "0017_m3_registry_versions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _execute_script(script: str) -> None:
    if context.is_offline_mode():
        op.execute(script)
        return
    adapted_connection: Any = op.get_bind().connection
    adapted_connection.run_async(lambda connection: connection.execute(script))


def upgrade() -> None:
    _execute_script("""
        CREATE FUNCTION gridcrew_m3_canonical_json(value jsonb, depth integer DEFAULT 0)
        RETURNS text LANGUAGE plpgsql IMMUTABLE STRICT AS $$
        DECLARE encoded text;
        BEGIN
            IF depth > 24 THEN
                RAISE EXCEPTION 'M3 JSON exceeds depth limit' USING ERRCODE = '23514';
            END IF;
            CASE jsonb_typeof(value)
                WHEN 'object' THEN
                    SELECT '{' || COALESCE(string_agg(to_json(key)::text || ':' ||
                        gridcrew_m3_canonical_json(v, depth + 1), ',' ORDER BY key COLLATE "C"), '')
                        || '}' INTO encoded FROM jsonb_each(value) AS entries(key, v);
                WHEN 'array' THEN
                    SELECT '[' || COALESCE(string_agg(gridcrew_m3_canonical_json(v, depth + 1),
                        ',' ORDER BY ordinal), '') || ']' INTO encoded
                        FROM jsonb_array_elements(value) WITH ORDINALITY AS entries(v, ordinal);
                WHEN 'number' THEN
                    IF value::text !~ '^-?[0-9]+$' THEN
                        RAISE EXCEPTION 'M3 canonical JSON requires integer numbers'
                            USING ERRCODE = '23514';
                    END IF;
                    encoded := value::text;
                ELSE encoded := value::text;
            END CASE;
            IF octet_length(encoded) > 262144 THEN
                RAISE EXCEPTION 'M3 JSON exceeds byte limit' USING ERRCODE = '23514';
            END IF;
            RETURN encoded;
        END $$;

        CREATE TABLE position_versions (
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            object_id uuid NOT NULL,
            version integer NOT NULL,
            snapshot jsonb NOT NULL,
            checksum varchar(64) NOT NULL,
            created_by uuid NOT NULL REFERENCES principals(id),
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (tenant_id, object_id, version),
            CONSTRAINT fk_position_versions_position FOREIGN KEY (tenant_id, object_id)
                REFERENCES positions(tenant_id, id),
            CONSTRAINT ck_position_versions_version CHECK (version >= 1),
            CONSTRAINT ck_position_versions_checksum CHECK (checksum ~ '^[0-9a-f]{64}$')
        );
        CREATE FUNCTION gridcrew_capture_position_version() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE body jsonb;
        BEGIN
            IF TG_OP = 'UPDATE' AND NEW.version = OLD.version THEN
                IF (OLD.tenant_id, OLD.id, OLD.organization_id, OLD.template_id,
                    OLD.template_version, OLD.business_key, OLD.status) IS DISTINCT FROM
                    (NEW.tenant_id, NEW.id, NEW.organization_id, NEW.template_id,
                    NEW.template_version, NEW.business_key, NEW.status) THEN
                    RAISE EXCEPTION 'position content requires a new version'
                        USING ERRCODE = '23514';
                END IF;
                RETURN NEW;
            END IF;
            body := jsonb_build_object('schema_version', 1, 'tenant_id', NEW.tenant_id,
                'object_id', NEW.id, 'version', NEW.version, 'organization_id', NEW.organization_id,
                'template_id', NEW.template_id, 'template_version', NEW.template_version,
                'business_key', NEW.business_key, 'status', NEW.status);
            INSERT INTO position_versions (tenant_id, object_id, version, snapshot, checksum,
                created_by, created_at) VALUES (NEW.tenant_id, NEW.id, NEW.version, body,
                encode(sha256(convert_to(gridcrew_m3_canonical_json(body), 'UTF8')), 'hex'),
                NEW.updated_by, NEW.updated_at);
            RETURN NEW;
        END $$;
        INSERT INTO position_versions (tenant_id, object_id, version, snapshot, checksum,
            created_by, created_at)
            SELECT tenant_id, id, version, body,
                encode(sha256(convert_to(gridcrew_m3_canonical_json(body), 'UTF8')), 'hex'),
                updated_by, updated_at FROM (
                    SELECT positions.*, jsonb_build_object('schema_version', 1,
                        'tenant_id', tenant_id, 'object_id', id, 'version', version,
                        'organization_id', organization_id, 'template_id', template_id,
                        'template_version', template_version, 'business_key', business_key,
                        'status', status) AS body FROM positions
                ) AS original_positions;
        CREATE TRIGGER trg_positions_capture_version AFTER INSERT OR UPDATE ON positions
            FOR EACH ROW EXECUTE FUNCTION gridcrew_capture_position_version();
        CREATE TRIGGER trg_position_versions_immutable BEFORE UPDATE OR DELETE ON position_versions
            FOR EACH ROW EXECUTE FUNCTION gridcrew_reject_immutable_row();

        CREATE TABLE employee_assembly_drafts (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            employee_id uuid NOT NULL,
            organization_id uuid NOT NULL,
            owner_principal_id uuid NOT NULL,
            current_revision integer,
            created_by uuid NOT NULL REFERENCES principals(id),
            updated_by uuid NOT NULL REFERENCES principals(id),
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_assembly_drafts_tenant_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_assembly_drafts_employee_id UNIQUE (tenant_id, employee_id, id),
            CONSTRAINT fk_assembly_drafts_employee FOREIGN KEY (tenant_id, employee_id)
                REFERENCES digital_employees(tenant_id, id),
            CONSTRAINT fk_assembly_drafts_organization FOREIGN KEY (tenant_id, organization_id)
                REFERENCES organizations(tenant_id, id),
            CONSTRAINT fk_assembly_drafts_owner FOREIGN KEY (tenant_id, owner_principal_id)
                REFERENCES tenant_memberships(tenant_id, principal_id)
        );
        CREATE TABLE employee_assembly_draft_revisions (
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            draft_id uuid NOT NULL,
            employee_id uuid NOT NULL,
            revision integer NOT NULL,
            position_id uuid NOT NULL,
            position_version integer NOT NULL,
            snapshot jsonb NOT NULL,
            checksum varchar(64) NOT NULL,
            created_by uuid NOT NULL REFERENCES principals(id),
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (tenant_id, draft_id, revision),
            CONSTRAINT uq_assembly_revision_employee UNIQUE
                (tenant_id, employee_id, draft_id, revision),
            CONSTRAINT fk_assembly_revision_draft FOREIGN KEY (tenant_id, employee_id, draft_id)
                REFERENCES employee_assembly_drafts(tenant_id, employee_id, id),
            CONSTRAINT fk_assembly_revision_position FOREIGN KEY
                (tenant_id, position_id, position_version)
                REFERENCES position_versions(tenant_id, object_id, version),
            CONSTRAINT ck_assembly_revision CHECK (revision >= 1),
            CONSTRAINT ck_assembly_revision_checksum CHECK (checksum ~ '^[0-9a-f]{64}$')
        );
        ALTER TABLE employee_assembly_drafts ADD CONSTRAINT fk_assembly_draft_current_revision
            FOREIGN KEY (tenant_id, id, current_revision)
            REFERENCES employee_assembly_draft_revisions(tenant_id, draft_id, revision);
        CREATE TRIGGER trg_assembly_revisions_immutable
            BEFORE UPDATE OR DELETE ON employee_assembly_draft_revisions
            FOR EACH ROW EXECUTE FUNCTION gridcrew_reject_immutable_row();

        CREATE FUNCTION gridcrew_validate_assembly_draft() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE org uuid; employee_owner uuid;
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'assembly draft history cannot be deleted' USING ERRCODE = '55000';
            END IF;
            IF TG_OP = 'UPDATE' AND (OLD.id, OLD.tenant_id, OLD.employee_id,
                OLD.organization_id, OLD.created_by, OLD.created_at) IS DISTINCT FROM
                (NEW.id, NEW.tenant_id, NEW.employee_id, NEW.organization_id,
                NEW.created_by, NEW.created_at) THEN
                RAISE EXCEPTION 'assembly draft identity is immutable' USING ERRCODE = '55000';
            END IF;
            SELECT p.organization_id, e.owner_principal_id INTO org, employee_owner
                FROM digital_employees e JOIN positions p
                ON e.tenant_id = p.tenant_id AND e.position_id = p.id
                WHERE e.tenant_id = NEW.tenant_id AND e.id = NEW.employee_id;
            IF org IS DISTINCT FROM NEW.organization_id
                OR NEW.owner_principal_id IS DISTINCT FROM employee_owner THEN
                RAISE EXCEPTION 'assembly draft employee organization mismatch'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END $$;
        CREATE TRIGGER trg_assembly_drafts_validate BEFORE INSERT OR UPDATE OR DELETE
            ON employee_assembly_drafts FOR EACH ROW
            EXECUTE FUNCTION gridcrew_validate_assembly_draft();

        CREATE FUNCTION gridcrew_validate_assembly_revision() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE body_org uuid; draft_org uuid; employee_position uuid; position_sha text;
            employee_identity jsonb;
        BEGIN
            SELECT d.organization_id, e.position_id INTO draft_org, employee_position
                FROM employee_assembly_drafts d JOIN digital_employees e
                    ON e.tenant_id = d.tenant_id AND e.id = d.employee_id
                WHERE d.tenant_id = NEW.tenant_id AND d.id = NEW.draft_id;
            SELECT jsonb_build_object('employee_id', e.id, 'principal_id', e.principal_id,
                'business_key', e.business_key, 'display_name', p.display_name,
                'owner_principal_id', e.owner_principal_id) INTO employee_identity
                FROM digital_employees e JOIN principals p ON p.id = e.principal_id
                WHERE e.tenant_id = NEW.tenant_id AND e.id = NEW.employee_id;
            SELECT (snapshot->>'organization_id')::uuid, checksum
                INTO body_org, position_sha FROM position_versions
                WHERE tenant_id = NEW.tenant_id AND object_id = NEW.position_id
                    AND version = NEW.position_version;
            IF NEW.snapshot->'employee' IS DISTINCT FROM employee_identity
                OR NEW.position_id IS DISTINCT FROM employee_position
                OR body_org IS DISTINCT FROM draft_org
                OR (NEW.snapshot->'scope'->>'tenant_id')::uuid IS DISTINCT FROM NEW.tenant_id
                OR (NEW.snapshot->'scope'->>'organization_id')::uuid IS DISTINCT FROM draft_org
                OR NEW.snapshot->'scope'->>'workspace_id' IS NOT NULL
                OR (NEW.snapshot->>'draft_id')::uuid IS DISTINCT FROM NEW.draft_id
                OR (NEW.snapshot->'employee'->>'employee_id')::uuid IS DISTINCT FROM NEW.employee_id
                OR (NEW.snapshot->>'revision')::integer IS DISTINCT FROM NEW.revision
                OR (NEW.snapshot->'content'->'position'->>'object_id')::uuid
                    IS DISTINCT FROM NEW.position_id
                OR (NEW.snapshot->'content'->'position'->>'version')::integer
                    IS DISTINCT FROM NEW.position_version
                OR NEW.snapshot->'content'->'position'->>'kind' IS DISTINCT FROM 'position'
                OR NEW.snapshot->'content'->'position'->>'checksum' IS DISTINCT FROM position_sha
                OR (NEW.snapshot->'content'->'position'->'scope'->>'tenant_id')::uuid
                    IS DISTINCT FROM NEW.tenant_id
                OR (NEW.snapshot->'content'->'position'->'scope'->>'organization_id')::uuid
                    IS DISTINCT FROM draft_org
                OR NEW.snapshot->'content'->'position'->'scope'->>'workspace_id' IS NOT NULL
                OR NEW.snapshot->>'schema_version' IS DISTINCT FROM '1'
                OR encode(sha256(convert_to(gridcrew_m3_canonical_json(NEW.snapshot),
                    'UTF8')), 'hex') IS DISTINCT FROM NEW.checksum
            THEN
                RAISE EXCEPTION 'assembly revision identity, scope or checksum mismatch'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END $$;
        CREATE TRIGGER trg_assembly_revision_validate BEFORE INSERT
            ON employee_assembly_draft_revisions FOR EACH ROW
            EXECUTE FUNCTION gridcrew_validate_assembly_revision();

        ALTER TABLE employee_releases
            DROP CONSTRAINT ck_employee_releases_source_kind,
            ALTER COLUMN imported_by DROP NOT NULL,
            ALTER COLUMN imported_at DROP NOT NULL,
            ADD COLUMN assembled_by uuid REFERENCES principals(id),
            ADD COLUMN assembled_at timestamptz,
            ADD COLUMN draft_id uuid,
            ADD COLUMN draft_revision integer,
            ADD COLUMN dependency_checksum varchar(64),
            ADD CONSTRAINT uq_employee_release_employee_id
                UNIQUE (tenant_id, digital_employee_id, id),
            ADD CONSTRAINT fk_employee_release_draft FOREIGN KEY
                (tenant_id, digital_employee_id, draft_id, draft_revision)
                REFERENCES employee_assembly_draft_revisions
                    (tenant_id, employee_id, draft_id, revision),
            ADD CONSTRAINT ck_employee_releases_source_kind CHECK
                (source_kind IN ('acceptance_import', 'assembly')),
            ADD CONSTRAINT ck_employee_release_provenance CHECK (
                (source_kind = 'acceptance_import' AND imported_by IS NOT NULL
                    AND imported_at IS NOT NULL AND assembled_by IS NULL AND assembled_at IS NULL
                    AND draft_id IS NULL AND draft_revision IS NULL AND dependency_checksum IS NULL)
                OR (source_kind = 'assembly' AND imported_by IS NULL AND imported_at IS NULL
                    AND assembled_by IS NOT NULL AND assembled_at IS NOT NULL
                    AND draft_id IS NOT NULL AND draft_revision IS NOT NULL AND draft_revision >= 1
                    AND dependency_checksum IS NOT NULL
                    AND dependency_checksum ~ '^[0-9a-f]{64}$')
            );
        CREATE OR REPLACE FUNCTION gridcrew_protect_employee_release() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'employee release cannot be deleted' USING ERRCODE = '55000';
            END IF;
            IF (OLD.id, OLD.tenant_id, OLD.digital_employee_id, OLD.release_version,
                OLD.workflow_type, OLD.workflow_build_id, OLD.workflow_contract_version,
                OLD.input_schema, OLD.output_schema, OLD.dependency_manifest, OLD.snapshot,
                OLD.checksum, OLD.source_kind, OLD.imported_by, OLD.imported_at,
                OLD.assembled_by, OLD.assembled_at, OLD.draft_id, OLD.draft_revision,
                OLD.dependency_checksum) IS DISTINCT FROM
                (NEW.id, NEW.tenant_id, NEW.digital_employee_id, NEW.release_version,
                NEW.workflow_type, NEW.workflow_build_id, NEW.workflow_contract_version,
                NEW.input_schema, NEW.output_schema, NEW.dependency_manifest, NEW.snapshot,
                NEW.checksum, NEW.source_kind, NEW.imported_by, NEW.imported_at,
                NEW.assembled_by, NEW.assembled_at, NEW.draft_id, NEW.draft_revision,
                NEW.dependency_checksum) OR OLD.status = 'revoked' THEN
                RAISE EXCEPTION 'employee release snapshot is immutable' USING ERRCODE = '55000';
            END IF;
            RETURN NEW;
        END $$;

        CREATE TABLE employee_evaluation_contexts (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            employee_id uuid NOT NULL,
            organization_id uuid NOT NULL,
            workspace_id uuid NOT NULL,
            principal_id uuid NOT NULL,
            created_by uuid NOT NULL REFERENCES principals(id),
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_evaluation_context_employee UNIQUE (tenant_id, employee_id, id),
            CONSTRAINT fk_evaluation_context_employee FOREIGN KEY (tenant_id, employee_id)
                REFERENCES digital_employees(tenant_id, id),
            CONSTRAINT fk_evaluation_context_workspace FOREIGN KEY
                (tenant_id, organization_id, workspace_id)
                REFERENCES workspaces(tenant_id, organization_id, id),
            CONSTRAINT fk_evaluation_context_principal FOREIGN KEY (tenant_id, principal_id)
                REFERENCES tenant_memberships(tenant_id, principal_id)
        );
        CREATE FUNCTION gridcrew_validate_evaluation_context() RETURNS trigger
        LANGUAGE plpgsql AS $$ DECLARE employee_org uuid; employee_principal uuid; actor_kind text;
        BEGIN
            SELECT p.organization_id, e.principal_id INTO employee_org, employee_principal
                FROM digital_employees e JOIN positions p
                    ON p.tenant_id = e.tenant_id AND p.id = e.position_id
                WHERE e.tenant_id = NEW.tenant_id AND e.id = NEW.employee_id;
            SELECT actor_type INTO actor_kind FROM principals WHERE id = NEW.principal_id;
            IF employee_org IS DISTINCT FROM NEW.organization_id
                OR employee_principal IS NOT DISTINCT FROM NEW.principal_id
                OR actor_kind IS NULL OR actor_kind NOT IN ('service', 'digital_employee')
                OR NOT EXISTS (SELECT 1 FROM principals WHERE id = NEW.principal_id
                    AND status = 'active')
                OR NOT EXISTS (SELECT 1 FROM tenant_memberships WHERE tenant_id = NEW.tenant_id
                    AND principal_id = NEW.principal_id AND status = 'active')
                OR EXISTS (SELECT 1 FROM employee_workspace_activations
                    WHERE tenant_id = NEW.tenant_id AND workspace_id = NEW.workspace_id)
                OR NOT EXISTS (SELECT 1 FROM workspaces WHERE tenant_id = NEW.tenant_id
                    AND id = NEW.workspace_id AND status = 'active')
                OR (actor_kind = 'service' AND NOT EXISTS (SELECT 1 FROM service_identities
                    WHERE tenant_id = NEW.tenant_id AND principal_id = NEW.principal_id
                        AND status = 'active'))
                OR (actor_kind = 'digital_employee' AND NOT EXISTS
                    (SELECT 1 FROM digital_employees WHERE tenant_id = NEW.tenant_id
                        AND principal_id = NEW.principal_id AND status = 'active')) THEN
                RAISE EXCEPTION 'evaluation context must use a separate same-scope principal'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END $$;
        CREATE TRIGGER trg_evaluation_context_validate BEFORE INSERT
            ON employee_evaluation_contexts FOR EACH ROW
            EXECUTE FUNCTION gridcrew_validate_evaluation_context();
        CREATE TRIGGER trg_evaluation_context_immutable BEFORE UPDATE OR DELETE
            ON employee_evaluation_contexts FOR EACH ROW
            EXECUTE FUNCTION gridcrew_reject_immutable_row();
        CREATE TABLE employee_release_evaluation_bindings (
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            employee_id uuid NOT NULL,
            release_id uuid NOT NULL,
            context_id uuid NOT NULL,
            PRIMARY KEY (tenant_id, release_id),
            CONSTRAINT fk_release_evaluation_release FOREIGN KEY
                (tenant_id, employee_id, release_id)
                REFERENCES employee_releases(tenant_id, digital_employee_id, id),
            CONSTRAINT fk_release_evaluation_context FOREIGN KEY
                (tenant_id, employee_id, context_id)
                REFERENCES employee_evaluation_contexts(tenant_id, employee_id, id)
        );
        CREATE TRIGGER trg_release_evaluation_binding_immutable BEFORE UPDATE OR DELETE
            ON employee_release_evaluation_bindings FOR EACH ROW
            EXECUTE FUNCTION gridcrew_reject_immutable_row();
        CREATE FUNCTION gridcrew_validate_release_evaluation_binding() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
            IF NOT EXISTS (SELECT 1 FROM employee_releases WHERE tenant_id = NEW.tenant_id
                AND id = NEW.release_id AND source_kind = 'assembly') THEN
                RAISE EXCEPTION 'only assembled candidates have evaluation bindings'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END $$;
        CREATE TRIGGER trg_release_evaluation_binding_validate BEFORE INSERT
            ON employee_release_evaluation_bindings FOR EACH ROW
            EXECUTE FUNCTION gridcrew_validate_release_evaluation_binding();

        CREATE TABLE evaluation_gate_decisions (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            employee_id uuid NOT NULL,
            release_id uuid NOT NULL,
            candidate_checksum varchar(64) NOT NULL,
            dependency_checksum varchar(64) NOT NULL,
            decision varchar(32) NOT NULL DEFAULT 'pending',
            created_by uuid NOT NULL REFERENCES principals(id),
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_evaluation_gate_release UNIQUE (tenant_id, employee_id, release_id, id),
            CONSTRAINT fk_evaluation_gate_release FOREIGN KEY (tenant_id, employee_id, release_id)
                REFERENCES employee_releases(tenant_id, digital_employee_id, id),
            CONSTRAINT ck_evaluation_gate_closed_s1 CHECK (decision = 'pending'),
            CONSTRAINT ck_evaluation_gate_checksums CHECK
                (candidate_checksum ~ '^[0-9a-f]{64}$' AND dependency_checksum ~ '^[0-9a-f]{64}$')
        );
        CREATE TRIGGER trg_evaluation_gate_immutable BEFORE UPDATE OR DELETE
            ON evaluation_gate_decisions FOR EACH ROW
            EXECUTE FUNCTION gridcrew_reject_immutable_row();
        CREATE TABLE employee_release_publications (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            employee_id uuid NOT NULL,
            release_id uuid NOT NULL,
            candidate_checksum varchar(64) NOT NULL,
            dependency_checksum varchar(64) NOT NULL,
            evaluation_gate_id uuid NOT NULL,
            published_by uuid NOT NULL REFERENCES principals(id),
            published_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            operation_id uuid NOT NULL,
            request_hash varchar(64) NOT NULL,
            CONSTRAINT uq_publication_release UNIQUE (tenant_id, employee_id, release_id),
            CONSTRAINT uq_publication_operation UNIQUE (tenant_id, operation_id),
            CONSTRAINT fk_publication_release FOREIGN KEY (tenant_id, employee_id, release_id)
                REFERENCES employee_releases(tenant_id, digital_employee_id, id),
            CONSTRAINT fk_publication_gate FOREIGN KEY
                (tenant_id, employee_id, release_id, evaluation_gate_id)
                REFERENCES evaluation_gate_decisions(tenant_id, employee_id, release_id, id)
        );
        CREATE FUNCTION gridcrew_validate_publication() RETURNS trigger
        LANGUAGE plpgsql AS $$ DECLARE release_source text; release_status text;
            release_sha text; dependency_sha text; gate_decision text; gate_sha text; gate_dep text;
        BEGIN
            SELECT source_kind, status, checksum, dependency_checksum
                INTO release_source, release_status, release_sha, dependency_sha
                FROM employee_releases WHERE tenant_id = NEW.tenant_id AND id = NEW.release_id;
            SELECT decision, candidate_checksum, dependency_checksum
                INTO gate_decision, gate_sha, gate_dep FROM evaluation_gate_decisions
                WHERE tenant_id = NEW.tenant_id AND id = NEW.evaluation_gate_id;
            IF release_source IS DISTINCT FROM 'assembly' OR release_status <> 'executable'
                OR gate_decision IS DISTINCT FROM 'passed'
                OR release_sha IS DISTINCT FROM NEW.candidate_checksum
                OR gate_sha IS DISTINCT FROM NEW.candidate_checksum
                OR dependency_sha IS DISTINCT FROM NEW.dependency_checksum
                OR gate_dep IS DISTINCT FROM NEW.dependency_checksum THEN
                RAISE EXCEPTION 'release publication requires its real matching evaluation gate'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END $$;
        CREATE TRIGGER trg_publication_validate BEFORE INSERT ON employee_release_publications
            FOR EACH ROW EXECUTE FUNCTION gridcrew_validate_publication();
        CREATE TRIGGER trg_publication_immutable BEFORE UPDATE OR DELETE
            ON employee_release_publications FOR EACH ROW
            EXECUTE FUNCTION gridcrew_reject_immutable_row();

        ALTER TABLE digital_employees DROP CONSTRAINT ck_digital_employees_no_m1_release;
        ALTER TABLE digital_employees ADD CONSTRAINT fk_employee_active_release
            FOREIGN KEY (tenant_id, id, active_release_id)
            REFERENCES employee_releases(tenant_id, digital_employee_id, id);
        CREATE FUNCTION gridcrew_validate_active_release() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
            IF NEW.active_release_id IS NOT NULL AND (TG_OP = 'INSERT'
                OR NEW.active_release_id IS DISTINCT FROM OLD.active_release_id) THEN
                IF NOT EXISTS (SELECT 1 FROM employee_release_publications p
                    JOIN employee_releases r ON r.tenant_id = p.tenant_id AND r.id = p.release_id
                    WHERE p.tenant_id = NEW.tenant_id AND p.employee_id = NEW.id
                        AND p.release_id = NEW.active_release_id AND r.status = 'executable') THEN
                    RAISE EXCEPTION 'employee default release is not formally published'
                        USING ERRCODE = '23514';
                END IF;
            END IF;
            RETURN NEW;
        END $$;
        CREATE TRIGGER trg_employee_active_release BEFORE INSERT OR UPDATE ON digital_employees
            FOR EACH ROW EXECUTE FUNCTION gridcrew_validate_active_release();

        CREATE TABLE employee_workspace_activations (
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            employee_id uuid NOT NULL,
            organization_id uuid NOT NULL,
            workspace_id uuid NOT NULL,
            release_id uuid NOT NULL,
            revision integer NOT NULL DEFAULT 1,
            enabled boolean NOT NULL DEFAULT true,
            updated_by uuid NOT NULL REFERENCES principals(id),
            updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (tenant_id, employee_id, workspace_id),
            CONSTRAINT fk_activation_workspace FOREIGN KEY
                (tenant_id, organization_id, workspace_id)
                REFERENCES workspaces(tenant_id, organization_id, id),
            CONSTRAINT fk_activation_published_release FOREIGN KEY
                (tenant_id, employee_id, release_id)
                REFERENCES employee_release_publications(tenant_id, employee_id, release_id),
            CONSTRAINT ck_activation_revision CHECK (revision >= 1)
        );
        CREATE FUNCTION gridcrew_validate_activation() RETURNS trigger
        LANGUAGE plpgsql AS $$ DECLARE employee_org uuid;
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'activation history cannot be deleted' USING ERRCODE = '55000';
            END IF;
            IF TG_OP = 'UPDATE' AND (OLD.tenant_id, OLD.employee_id, OLD.workspace_id,
                OLD.organization_id) IS DISTINCT FROM (NEW.tenant_id, NEW.employee_id,
                NEW.workspace_id, NEW.organization_id) THEN
                RAISE EXCEPTION 'activation identity is immutable' USING ERRCODE = '55000';
            END IF;
            SELECT p.organization_id INTO employee_org FROM digital_employees e JOIN positions p
                ON e.tenant_id = p.tenant_id AND e.position_id = p.id
                WHERE e.tenant_id = NEW.tenant_id AND e.id = NEW.employee_id;
            IF employee_org IS DISTINCT FROM NEW.organization_id THEN
                RAISE EXCEPTION 'activation belongs to another employee organization'
                    USING ERRCODE = '23514';
            END IF;
            IF EXISTS (SELECT 1 FROM employee_evaluation_contexts
                WHERE tenant_id = NEW.tenant_id AND workspace_id = NEW.workspace_id) THEN
                RAISE EXCEPTION 'evaluation workspace cannot become a business activation'
                    USING ERRCODE = '23514';
            END IF;
            IF NEW.enabled AND NOT EXISTS (SELECT 1 FROM employee_releases r
                WHERE r.tenant_id = NEW.tenant_id AND r.id = NEW.release_id
                    AND r.digital_employee_id = NEW.employee_id AND r.source_kind = 'assembly'
                    AND r.status = 'executable') THEN
                RAISE EXCEPTION 'activation release is not usable' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END $$;
        CREATE TRIGGER trg_activation_validate BEFORE INSERT OR UPDATE OR DELETE
            ON employee_workspace_activations FOR EACH ROW
            EXECUTE FUNCTION gridcrew_validate_activation();

        CREATE FUNCTION gridcrew_guard_legacy_task_release() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
            IF EXISTS (SELECT 1 FROM employee_releases WHERE tenant_id = NEW.tenant_id
                AND id = NEW.employee_release_id AND source_kind <> 'acceptance_import') THEN
                RAISE EXCEPTION 'assembled task requires its qualified purpose path'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END $$;
        CREATE TRIGGER trg_task_release_purpose BEFORE INSERT ON tasks FOR EACH ROW
            EXECUTE FUNCTION gridcrew_guard_legacy_task_release();

        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'gridcrew') THEN
                REVOKE UPDATE, DELETE ON position_versions, employee_assembly_draft_revisions,
                    employee_evaluation_contexts, employee_release_evaluation_bindings
                    FROM gridcrew;
                REVOKE INSERT, UPDATE, DELETE ON evaluation_gate_decisions,
                    employee_release_publications, employee_workspace_activations FROM gridcrew;
                REVOKE DELETE ON employee_assembly_drafts FROM gridcrew;
            END IF;
        END $$;
    """)
    _execute_script("""
        CREATE TABLE release_dependency_references (
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            release_id uuid NOT NULL,
            kind varchar(64) NOT NULL,
            object_id uuid NOT NULL,
            version integer NOT NULL,
            checksum varchar(64) NOT NULL,
            organization_id uuid,
            workspace_id uuid,
            descriptor jsonb NOT NULL,
            PRIMARY KEY (tenant_id, release_id, kind, object_id, version),
            CONSTRAINT fk_release_dependency_release FOREIGN KEY (tenant_id, release_id)
                REFERENCES employee_releases(tenant_id, id),
            CONSTRAINT ck_release_dependency_version CHECK (version >= 1),
            CONSTRAINT ck_release_dependency_checksum CHECK (checksum ~ '^[0-9a-f]{64}$')
        );
        CREATE TABLE release_dependency_edges (
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            release_id uuid NOT NULL,
            parent_kind varchar(64) NOT NULL,
            parent_id uuid NOT NULL,
            parent_version integer NOT NULL,
            child_kind varchar(64) NOT NULL,
            child_id uuid NOT NULL,
            child_version integer NOT NULL,
            PRIMARY KEY (tenant_id, release_id, parent_kind, parent_id, parent_version,
                child_kind, child_id, child_version),
            CONSTRAINT fk_dependency_edge_parent FOREIGN KEY
                (tenant_id, release_id, parent_kind, parent_id, parent_version)
                REFERENCES release_dependency_references
                    (tenant_id, release_id, kind, object_id, version),
            CONSTRAINT fk_dependency_edge_child FOREIGN KEY
                (tenant_id, release_id, child_kind, child_id, child_version)
                REFERENCES release_dependency_references
                    (tenant_id, release_id, kind, object_id, version)
        );
        CREATE TRIGGER trg_release_dependency_immutable BEFORE UPDATE OR DELETE
            ON release_dependency_references FOR EACH ROW
            EXECUTE FUNCTION gridcrew_reject_immutable_row();
        CREATE TRIGGER trg_dependency_edges_immutable BEFORE UPDATE OR DELETE
            ON release_dependency_edges FOR EACH ROW
            EXECUTE FUNCTION gridcrew_reject_immutable_row();

        CREATE FUNCTION gridcrew_validate_release_reference() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE version_table text; stable_table text; id_column text := 'object_id';
            target_sha text; target_org uuid; target_workspace uuid; release_org uuid;
            release_source text; target_schema integer := 1;
            target_binding text; target_impl text; target_in text; target_out text;
            target_body jsonb;
        BEGIN
            SELECT (snapshot->'scope'->>'organization_id')::uuid, source_kind
                INTO release_org, release_source
                FROM employee_releases WHERE tenant_id = NEW.tenant_id AND id = NEW.release_id
                    AND source_kind = 'assembly';
            IF release_source IS DISTINCT FROM 'assembly' OR NOT EXISTS (
                SELECT 1 FROM employee_releases r CROSS JOIN LATERAL
                    jsonb_array_elements(r.dependency_manifest->'nodes') nodes(node)
                WHERE r.tenant_id = NEW.tenant_id AND r.id = NEW.release_id
                    AND node->'descriptor' = NEW.descriptor) THEN
                RAISE EXCEPTION 'only assembled releases have M3 dependency references'
                    USING ERRCODE = '23514';
            END IF;
            CASE NEW.kind
                WHEN 'skill' THEN stable_table := 'skills'; version_table := 'skill_versions';
                WHEN 'workflow' THEN stable_table := 'workflow_definitions';
                    version_table := 'workflow_definition_versions';
                WHEN 'tool' THEN stable_table := 'tools'; version_table := 'tool_versions';
                WHEN 'connector' THEN stable_table := 'connectors';
                    version_table := 'connector_versions';
                WHEN 'model_policy' THEN stable_table := 'model_policies';
                    version_table := 'model_policy_versions';
                WHEN 'autonomy_policy' THEN stable_table := 'autonomy_policies';
                    version_table := 'autonomy_policy_versions';
                WHEN 'memory_policy' THEN stable_table := 'memory_policies';
                    version_table := 'memory_policy_versions';
                WHEN 'data_scope_policy' THEN stable_table := 'data_scope_policies';
                    version_table := 'data_scope_policy_versions';
                WHEN 'prompt' THEN stable_table := 'prompt_templates';
                    version_table := 'prompt_template_versions';
                WHEN 'connector_environment' THEN stable_table := 'connector_environments';
                    version_table := 'connector_environment_bindings';
                WHEN 'knowledge_snapshot' THEN stable_table := 'knowledge_snapshots';
                    version_table := 'knowledge_snapshot_versions';
                WHEN 'position' THEN
                    SELECT checksum, (snapshot->>'organization_id')::uuid
                        INTO target_sha, target_org FROM position_versions
                        WHERE tenant_id = NEW.tenant_id AND object_id = NEW.object_id
                            AND version = NEW.version;
                WHEN 'position_template' THEN
                    SELECT checksum INTO target_sha FROM position_template_versions
                        WHERE tenant_id = NEW.tenant_id AND template_id = NEW.object_id
                            AND version = NEW.version;
                WHEN 'permission_policy' THEN
                    SELECT checksum INTO target_sha FROM permission_policy_versions
                        WHERE tenant_id = NEW.tenant_id AND policy_id = NEW.object_id
                            AND version = NEW.version;
                ELSE RAISE EXCEPTION 'unsupported release dependency type'
                    USING ERRCODE = '23514';
            END CASE;
            IF version_table IS NOT NULL THEN
                EXECUTE format('SELECT v.checksum, s.organization_id, s.workspace_id, '
                    'v.snapshot->''definition''->>''binding_id'', '
                    'v.snapshot->''definition''->>''implementation_digest'', '
                    'v.snapshot->''definition''->>''input_schema_checksum'', '
                    'v.snapshot->''definition''->>''output_schema_checksum'', '
                    'v.snapshot, v.schema_version '
                    'FROM %I v JOIN %I s ON s.tenant_id = v.tenant_id AND s.id = v.%I '
                    'WHERE v.tenant_id = $1 AND v.%I = $2 AND v.version = $3',
                    version_table, stable_table, id_column, id_column)
                    INTO target_sha, target_org, target_workspace, target_binding, target_impl,
                        target_in, target_out, target_body, target_schema
                        USING NEW.tenant_id, NEW.object_id, NEW.version;
            END IF;
            IF (version_table IS NOT NULL AND encode(sha256(convert_to(
                gridcrew_m3_canonical_json(target_body), 'UTF8')), 'hex')
                    IS DISTINCT FROM target_sha)
                OR target_sha IS NULL OR target_sha IS DISTINCT FROM NEW.checksum
                OR (NEW.descriptor->'reference'->>'schema_version')::integer
                    IS DISTINCT FROM target_schema
                OR target_org IS DISTINCT FROM NEW.organization_id
                OR target_workspace IS DISTINCT FROM NEW.workspace_id
                OR (target_org IS NOT NULL AND target_org IS DISTINCT FROM release_org)
                OR target_workspace IS NOT NULL
                OR NEW.descriptor->'reference'->>'kind' IS DISTINCT FROM NEW.kind
                OR (NEW.descriptor->'reference'->>'object_id')::uuid
                    IS DISTINCT FROM NEW.object_id
                OR (NEW.descriptor->'reference'->>'version')::integer
                    IS DISTINCT FROM NEW.version
                OR NEW.descriptor->'reference'->>'checksum' IS DISTINCT FROM NEW.checksum
                OR (NEW.descriptor->'reference'->'scope'->>'tenant_id')::uuid
                    IS DISTINCT FROM NEW.tenant_id
                OR (NEW.descriptor->'reference'->'scope'->>'organization_id')::uuid
                    IS DISTINCT FROM target_org
                OR (NEW.descriptor->'reference'->'scope'->>'workspace_id')::uuid
                    IS DISTINCT FROM target_workspace
                OR (NEW.kind IN ('skill', 'workflow', 'tool', 'connector') AND
                    (NEW.descriptor->>'binding_id' IS DISTINCT FROM target_binding
                    OR NEW.descriptor->>'implementation_digest' IS DISTINCT FROM target_impl
                    OR NEW.descriptor->>'input_schema_checksum' IS DISTINCT FROM target_in
                    OR NEW.descriptor->>'output_schema_checksum' IS DISTINCT FROM target_out))
            THEN
                RAISE EXCEPTION 'release dependency missing, damaged or outside scope'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END $$;
        CREATE TRIGGER trg_release_dependency_validate BEFORE INSERT
            ON release_dependency_references FOR EACH ROW
            EXECUTE FUNCTION gridcrew_validate_release_reference();

        CREATE FUNCTION gridcrew_validate_assembled_release() RETURNS trigger
        LANGUAGE plpgsql AS $$ DECLARE org uuid; draft_sha text; draft_body jsonb;
            workflow_body jsonb;
        BEGIN
            IF NEW.source_kind <> 'assembly' THEN RETURN NEW; END IF;
            SELECT d.organization_id, v.checksum, v.snapshot INTO org, draft_sha, draft_body
                FROM employee_assembly_drafts d JOIN employee_assembly_draft_revisions v
                    ON v.tenant_id = d.tenant_id AND v.draft_id = d.id
                WHERE d.tenant_id = NEW.tenant_id AND d.id = NEW.draft_id
                    AND d.employee_id = NEW.digital_employee_id AND v.revision = NEW.draft_revision;
            SELECT snapshot->'definition' INTO workflow_body FROM workflow_definition_versions
                WHERE tenant_id = NEW.tenant_id
                    AND object_id =
                        (NEW.snapshot->'content'->'workflow'->'reference'->>'object_id')::uuid
                    AND version =
                        (NEW.snapshot->'content'->'workflow'->'reference'->>'version')::integer;
            IF workflow_body IS NULL
                OR jsonb_typeof(NEW.snapshot->'content'->'responsibilities')
                    IS DISTINCT FROM 'array'
                OR jsonb_array_length(NEW.snapshot->'content'->'responsibilities') < 1
                OR jsonb_typeof(NEW.snapshot->'content'->'prohibited_goals')
                    IS DISTINCT FROM 'array'
                OR jsonb_array_length(NEW.snapshot->'content'->'prohibited_goals') < 1
                OR jsonb_typeof(NEW.snapshot->'content'->'skills') IS DISTINCT FROM 'array'
                OR jsonb_array_length(NEW.snapshot->'content'->'skills') < 1
                OR workflow_body->>'workflow_type' IS DISTINCT FROM NEW.workflow_type
                OR workflow_body->>'workflow_build_id' IS DISTINCT FROM NEW.workflow_build_id
                OR (workflow_body->>'workflow_contract_version')::integer
                    IS DISTINCT FROM NEW.workflow_contract_version
                OR workflow_body->'input_schema' IS DISTINCT FROM NEW.input_schema
                OR workflow_body->'output_schema' IS DISTINCT FROM NEW.output_schema
                OR NEW.snapshot->>'schema_version' IS DISTINCT FROM '2'
                OR NEW.snapshot->>'source_kind' IS DISTINCT FROM 'assembly'
                OR (NEW.snapshot->>'employee_id')::uuid IS DISTINCT FROM NEW.digital_employee_id
                OR (NEW.snapshot->>'release_version')::integer IS DISTINCT FROM NEW.release_version
                OR (NEW.snapshot->'scope'->>'tenant_id')::uuid IS DISTINCT FROM NEW.tenant_id
                OR (NEW.snapshot->'scope'->>'organization_id')::uuid IS DISTINCT FROM org
                OR NEW.snapshot->'scope'->>'workspace_id' IS NOT NULL
                OR (NEW.snapshot->>'draft_id')::uuid IS DISTINCT FROM NEW.draft_id
                OR (NEW.snapshot->>'draft_revision')::integer IS DISTINCT FROM NEW.draft_revision
                OR NEW.snapshot->>'draft_checksum' IS DISTINCT FROM draft_sha
                OR NEW.snapshot->'content' IS DISTINCT FROM draft_body->'content'
                OR NEW.snapshot->'employee' IS DISTINCT FROM draft_body->'employee'
                OR NEW.snapshot->'input_schema' IS DISTINCT FROM NEW.input_schema
                OR NEW.snapshot->'output_schema' IS DISTINCT FROM NEW.output_schema
                OR NEW.snapshot->'dependency_manifest' IS DISTINCT FROM NEW.dependency_manifest
                OR NEW.snapshot->>'dependency_checksum' IS DISTINCT FROM NEW.dependency_checksum
                OR NEW.snapshot->'workflow'->>'type' IS DISTINCT FROM NEW.workflow_type
                OR NEW.snapshot->'workflow'->>'build_id' IS DISTINCT FROM NEW.workflow_build_id
                OR (NEW.snapshot->'workflow'->>'contract_version')::integer
                    IS DISTINCT FROM NEW.workflow_contract_version
                OR encode(sha256(convert_to(gridcrew_m3_canonical_json(NEW.snapshot),
                    'UTF8')), 'hex') IS DISTINCT FROM NEW.checksum
                OR encode(sha256(convert_to(gridcrew_m3_canonical_json(NEW.dependency_manifest),
                    'UTF8')), 'hex') IS DISTINCT FROM NEW.dependency_checksum
            THEN
                RAISE EXCEPTION 'assembled release snapshot identity or checksum mismatch'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END $$;
        CREATE TRIGGER trg_assembled_release_validate BEFORE INSERT ON employee_releases
            FOR EACH ROW EXECUTE FUNCTION gridcrew_validate_assembled_release();

        CREATE FUNCTION gridcrew_check_release_closure() RETURNS trigger
        LANGUAGE plpgsql AS $$ DECLARE target_tenant uuid; target_release uuid;
            body jsonb; release_body jsonb; actual_descriptors jsonb; release_source text;
            node_count integer; actual_edges jsonb; expected_edges jsonb; roots jsonb;
            actual_policies jsonb; expected_policies jsonb;
        BEGIN
            target_tenant := NEW.tenant_id;
            IF TG_TABLE_NAME = 'employee_releases' THEN target_release := NEW.id;
            ELSIF TG_TABLE_NAME = 'employee_release_policy_references' THEN
                target_release := NEW.employee_release_id;
            ELSE target_release := NEW.release_id; END IF;
            SELECT r.dependency_manifest, r.source_kind, r.snapshot
                INTO body, release_source, release_body
                FROM employee_releases r
                WHERE r.tenant_id = target_tenant AND r.id = target_release;
            IF release_source <> 'assembly' THEN RETURN NEW; END IF;
            SELECT jsonb_agg(descriptor ORDER BY kind COLLATE "C", object_id, version), count(*)
                INTO actual_descriptors, node_count FROM release_dependency_references
                WHERE tenant_id = target_tenant AND release_id = target_release;
            IF node_count NOT BETWEEN 1 AND 128 OR actual_descriptors IS DISTINCT FROM
                (SELECT jsonb_agg(value->'descriptor' ORDER BY
                    value->'descriptor'->'reference'->>'kind' COLLATE "C",
                    (value->'descriptor'->'reference'->>'object_id')::uuid,
                    (value->'descriptor'->'reference'->>'version')::integer)
                    FROM jsonb_array_elements(body->'nodes')) THEN
                RAISE EXCEPTION 'release dependency closure is incomplete or changed'
                    USING ERRCODE = '23514';
            END IF;
            IF body->>'schema_version' IS DISTINCT FROM '2'
                OR body->'scope' IS DISTINCT FROM release_body->'scope'
                OR EXISTS (SELECT 1 FROM release_dependency_references
                    WHERE tenant_id = target_tenant AND release_id = target_release
                    GROUP BY kind, object_id HAVING count(*) > 1) THEN
                RAISE EXCEPTION 'release dependency scope or version pins mismatch'
                    USING ERRCODE = '23514';
            END IF;
            SELECT COALESCE(jsonb_agg(edge ORDER BY edge::text COLLATE "C"), '[]'::jsonb)
                INTO actual_edges FROM (
                    SELECT jsonb_build_object('parent', jsonb_build_array(parent_kind,
                        parent_id, parent_version), 'child', jsonb_build_array(child_kind,
                        child_id, child_version)) AS edge FROM release_dependency_edges
                    WHERE tenant_id = target_tenant AND release_id = target_release
                ) AS edges;
            SELECT COALESCE(jsonb_agg(edge ORDER BY edge::text COLLATE "C"), '[]'::jsonb)
                INTO expected_edges FROM (
                    SELECT jsonb_build_object('parent', jsonb_build_array(
                        node->'descriptor'->'reference'->>'kind',
                        node->'descriptor'->'reference'->>'object_id',
                        (node->'descriptor'->'reference'->>'version')::integer),
                        'child', jsonb_build_array(dep->'reference'->>'kind',
                        dep->'reference'->>'object_id', (dep->'reference'->>'version')::integer))
                        AS edge FROM jsonb_array_elements(body->'nodes') AS nodes(node)
                        CROSS JOIN LATERAL jsonb_array_elements(node->'dependencies') AS deps(dep)
                ) AS edges;
            IF actual_edges IS DISTINCT FROM expected_edges
                OR EXISTS (SELECT 1 FROM jsonb_array_elements(body->'nodes') AS nodes(node)
                    CROSS JOIN LATERAL jsonb_array_elements(node->'dependencies') AS deps(dep)
                    WHERE NOT EXISTS (SELECT 1 FROM release_dependency_references r
                        WHERE r.tenant_id = target_tenant AND r.release_id = target_release
                        AND r.descriptor = dep)) THEN
                RAISE EXCEPTION 'release dependency edges or descriptors mismatch'
                    USING ERRCODE = '23514';
            END IF;
            -- UNION deduplicates reachability pairs, bounding this to 128 squared;
            -- path enumeration would explode on a dense acyclic graph.
            IF EXISTS (WITH RECURSIVE reach(parent_key, child_key) AS (
                SELECT edge->'parent', edge->'child' FROM jsonb_array_elements(actual_edges) e(edge)
                UNION
                SELECT r.parent_key, e.edge->'child' FROM reach r
                    JOIN jsonb_array_elements(actual_edges) e(edge)
                        ON r.child_key = e.edge->'parent'
            ) SELECT 1 FROM reach WHERE parent_key = child_key) THEN
                RAISE EXCEPTION 'release dependency cycle' USING ERRCODE = '23514';
            END IF;
            IF EXISTS (WITH version_bodies(kind, object_id, version, version_body) AS (
                SELECT 'skill', object_id, version, snapshot FROM skill_versions
                    WHERE tenant_id = target_tenant
                UNION ALL SELECT 'workflow', object_id, version, snapshot
                    FROM workflow_definition_versions WHERE tenant_id = target_tenant
                UNION ALL SELECT 'tool', object_id, version, snapshot FROM tool_versions
                    WHERE tenant_id = target_tenant
                UNION ALL SELECT 'connector', object_id, version, snapshot FROM connector_versions
                    WHERE tenant_id = target_tenant
            ) SELECT 1 FROM jsonb_array_elements(body->'nodes') nodes(node)
                JOIN version_bodies v ON v.kind = node->'descriptor'->'reference'->>'kind'
                    AND v.object_id = (node->'descriptor'->'reference'->>'object_id')::uuid
                    AND v.version = (node->'descriptor'->'reference'->>'version')::integer
                WHERE COALESCE((SELECT jsonb_agg(dep ORDER BY dep::text COLLATE "C")
                    FROM jsonb_array_elements(node->'dependencies') deps(dep)), '[]'::jsonb)
                    IS DISTINCT FROM COALESCE((SELECT jsonb_agg(dep ORDER BY dep::text COLLATE "C")
                    FROM jsonb_array_elements(
                        v.version_body->'definition'->'dependencies') deps(dep)),
                    '[]'::jsonb)) THEN
                RAISE EXCEPTION 'release closure differs from the registered version dependencies'
                    USING ERRCODE = '23514';
            END IF;
            IF EXISTS (SELECT 1 FROM jsonb_array_elements(body->'nodes') nodes(node)
                JOIN position_versions p ON p.tenant_id = target_tenant
                    AND p.object_id = (node->'descriptor'->'reference'->>'object_id')::uuid
                    AND p.version = (node->'descriptor'->'reference'->>'version')::integer
                WHERE node->'descriptor'->'reference'->>'kind' = 'position' AND
                    node->'dependencies' IS DISTINCT FROM (
                        SELECT jsonb_build_array(r.descriptor) FROM release_dependency_references r
                        WHERE r.tenant_id = target_tenant AND r.release_id = target_release
                            AND r.kind = 'position_template'
                            AND r.object_id = (p.snapshot->>'template_id')::uuid
                            AND r.version = (p.snapshot->>'template_version')::integer)) THEN
                RAISE EXCEPTION 'release position template dependency is missing or changed'
                    USING ERRCODE = '23514';
            END IF;
            IF EXISTS (WITH RECURSIVE depths(node_key, depth) AS (
                SELECT edge->'child', 1 FROM jsonb_array_elements(actual_edges) e(edge)
                UNION SELECT e.edge->'child', d.depth + 1 FROM depths d
                    JOIN jsonb_array_elements(actual_edges) e(edge)
                        ON d.node_key = e.edge->'parent' WHERE d.depth < 25
            ) SELECT 1 FROM depths WHERE depth > 24) THEN
                RAISE EXCEPTION 'release dependency depth exceeds limit' USING ERRCODE = '23514';
            END IF;
            roots := jsonb_build_array(release_body->'content'->'position',
                release_body->'content'->'model_policy', release_body->'content'->'autonomy_policy',
                release_body->'content'->'memory_policy',
                release_body->'content'->'data_scope_policy',
                release_body->'content'->'prompt')
                || COALESCE(release_body->'content'->'environments', '[]'::jsonb)
                || COALESCE(release_body->'content'->'knowledge', '[]'::jsonb)
                || COALESCE(release_body->'content'->'permission_policies', '[]'::jsonb);
            IF EXISTS (SELECT 1 FROM jsonb_array_elements(roots) refs(ref)
                WHERE jsonb_typeof(ref) <> 'object' OR NOT EXISTS (
                    SELECT 1 FROM release_dependency_references r
                        WHERE r.tenant_id = target_tenant
                    AND r.release_id = target_release
                    AND r.descriptor->'reference' = ref))
                OR EXISTS (SELECT 1 FROM jsonb_array_elements(
                    jsonb_build_array(release_body->'content'->'workflow')
                    || COALESCE(release_body->'content'->'skills', '[]'::jsonb)
                    || COALESCE(release_body->'content'->'tools', '[]'::jsonb)
                    || COALESCE(release_body->'content'->'connectors', '[]'::jsonb)) deps(dep)
                    WHERE jsonb_typeof(dep) <> 'object' OR NOT EXISTS (
                        SELECT 1 FROM release_dependency_references r
                        WHERE r.tenant_id = target_tenant
                        AND r.release_id = target_release
                        AND r.descriptor = dep)) THEN
                RAISE EXCEPTION 'release assembly roots are missing or changed'
                    USING ERRCODE = '23514';
            END IF;
            IF EXISTS (WITH RECURSIVE reachable(node_key) AS (
                SELECT jsonb_build_array(ref->>'kind', ref->>'object_id',
                    (ref->>'version')::integer) FROM jsonb_array_elements(roots) refs(ref)
                UNION
                SELECT jsonb_build_array(dep->'reference'->>'kind',
                    dep->'reference'->>'object_id', (dep->'reference'->>'version')::integer)
                    FROM jsonb_array_elements(jsonb_build_array(release_body->'content'->'workflow')
                        || COALESCE(release_body->'content'->'skills', '[]'::jsonb)
                        || COALESCE(release_body->'content'->'tools', '[]'::jsonb)
                        || COALESCE(release_body->'content'->'connectors', '[]'::jsonb)) deps(dep)
                UNION
                SELECT e.edge->'child' FROM reachable r
                    JOIN jsonb_array_elements(actual_edges) e(edge)
                        ON r.node_key = e.edge->'parent'
            ) SELECT 1 WHERE (SELECT count(*) FROM reachable) <> node_count) THEN
                RAISE EXCEPTION 'release closure contains unreachable dependency nodes'
                    USING ERRCODE = '23514';
            END IF;
            SELECT jsonb_agg(to_jsonb(policy_id::text || ':' || policy_version::text)
                ORDER BY policy_id::text COLLATE "C", policy_version) INTO actual_policies
                FROM employee_release_policy_references WHERE tenant_id = target_tenant
                    AND employee_release_id = target_release;
            SELECT jsonb_agg(to_jsonb((ref->>'object_id') || ':' || (ref->>'version'))
                ORDER BY ref->>'object_id' COLLATE "C", (ref->>'version')::integer)
                INTO expected_policies FROM jsonb_array_elements(
                    release_body->'content'->'permission_policies') refs(ref);
            IF actual_policies IS NULL OR actual_policies IS DISTINCT FROM expected_policies
                OR actual_policies IS DISTINCT FROM (SELECT jsonb_agg(value ORDER BY
                    value::text COLLATE "C")
                    FROM jsonb_array_elements(release_body->'policy_references'))
                THEN RAISE EXCEPTION 'release permission policy references mismatch'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END $$;
        CREATE CONSTRAINT TRIGGER trg_release_closure_release AFTER INSERT ON employee_releases
            DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
            EXECUTE FUNCTION gridcrew_check_release_closure();
        CREATE FUNCTION gridcrew_validate_release_edge() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
            IF NOT EXISTS (SELECT 1 FROM employee_releases r CROSS JOIN LATERAL
                jsonb_array_elements(r.dependency_manifest->'nodes') nodes(node)
                CROSS JOIN LATERAL jsonb_array_elements(node->'dependencies') deps(dep)
                WHERE r.tenant_id = NEW.tenant_id AND r.id = NEW.release_id
                    AND node->'descriptor'->'reference'->>'kind' = NEW.parent_kind
                    AND (node->'descriptor'->'reference'->>'object_id')::uuid = NEW.parent_id
                    AND (node->'descriptor'->'reference'->>'version')::integer = NEW.parent_version
                    AND dep->'reference'->>'kind' = NEW.child_kind
                    AND (dep->'reference'->>'object_id')::uuid = NEW.child_id
                    AND (dep->'reference'->>'version')::integer = NEW.child_version) THEN
                RAISE EXCEPTION 'release edge is outside its immutable dependency manifest'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END $$;
        CREATE TRIGGER trg_release_edge_validate BEFORE INSERT ON release_dependency_edges
            FOR EACH ROW EXECUTE FUNCTION gridcrew_validate_release_edge();
        CREATE FUNCTION gridcrew_validate_release_policy() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
            IF EXISTS (SELECT 1 FROM employee_releases r WHERE r.tenant_id = NEW.tenant_id
                AND r.id = NEW.employee_release_id AND r.source_kind = 'assembly'
                AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(
                    r.snapshot->'content'->'permission_policies') refs(ref)
                    WHERE (ref->>'object_id')::uuid = NEW.policy_id
                        AND (ref->>'version')::integer = NEW.policy_version)) THEN
                RAISE EXCEPTION 'release policy is outside its immutable assembly'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END $$;
        CREATE TRIGGER trg_release_policy_validate BEFORE INSERT
            ON employee_release_policy_references FOR EACH ROW
            EXECUTE FUNCTION gridcrew_validate_release_policy();


        CREATE TABLE employee_release_revocations (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            employee_id uuid NOT NULL,
            release_id uuid NOT NULL,
            revoked_by uuid NOT NULL REFERENCES principals(id),
            revoked_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            reason text NOT NULL,
            operation_id uuid NOT NULL,
            request_hash varchar(64) NOT NULL,
            CONSTRAINT uq_release_revocation UNIQUE (tenant_id, release_id),
            CONSTRAINT uq_revocation_operation UNIQUE (tenant_id, operation_id),
            CONSTRAINT fk_revocation_release FOREIGN KEY (tenant_id, employee_id, release_id)
                REFERENCES employee_releases(tenant_id, digital_employee_id, id)
        );
        CREATE TRIGGER trg_release_revocations_immutable BEFORE UPDATE OR DELETE
            ON employee_release_revocations FOR EACH ROW
            EXECUTE FUNCTION gridcrew_reject_immutable_row();
        CREATE FUNCTION gridcrew_check_revocation_fact() RETURNS trigger
        LANGUAGE plpgsql AS $$ DECLARE target_tenant uuid; target_release uuid;
        BEGIN
            target_tenant := NEW.tenant_id;
            IF TG_TABLE_NAME = 'employee_releases' THEN
                target_release := NEW.id;
                IF NEW.source_kind <> 'assembly' OR NEW.status <> 'revoked' THEN RETURN NEW; END IF;
            ELSE target_release := NEW.release_id; END IF;
            IF NOT EXISTS (SELECT 1 FROM employee_releases r JOIN employee_release_revocations v
                ON v.tenant_id = r.tenant_id AND v.release_id = r.id
                WHERE r.tenant_id = target_tenant AND r.id = target_release
                    AND r.status = 'revoked' AND r.digital_employee_id = v.employee_id
                    AND r.revoked_by = v.revoked_by AND r.revoked_at = v.revoked_at
                    AND r.revoke_reason = v.reason) THEN
                RAISE EXCEPTION 'release revocation projection and append-only fact differ'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END $$;
        CREATE CONSTRAINT TRIGGER trg_revocation_fact_insert
            AFTER INSERT ON employee_release_revocations DEFERRABLE INITIALLY DEFERRED
            FOR EACH ROW EXECUTE FUNCTION gridcrew_check_revocation_fact();
        CREATE CONSTRAINT TRIGGER trg_revocation_projection_update
            AFTER UPDATE ON employee_releases DEFERRABLE INITIALLY DEFERRED
            FOR EACH ROW EXECUTE FUNCTION gridcrew_check_revocation_fact();
        CREATE TABLE employee_activation_events (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            employee_id uuid NOT NULL,
            workspace_id uuid NOT NULL,
            revision integer NOT NULL,
            operation_id uuid NOT NULL,
            action varchar(32) NOT NULL,
            previous_release_id uuid,
            release_id uuid,
            actor_id uuid NOT NULL REFERENCES principals(id),
            request_hash varchar(64) NOT NULL,
            occurred_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_activation_event_revision UNIQUE
                (tenant_id, employee_id, workspace_id, revision),
            CONSTRAINT uq_activation_event_operation UNIQUE (tenant_id, operation_id, workspace_id),
            CONSTRAINT fk_activation_event_workspace FOREIGN KEY (tenant_id, workspace_id)
                REFERENCES workspaces(tenant_id, id),
            CONSTRAINT fk_activation_event_previous FOREIGN KEY
                (tenant_id, employee_id, previous_release_id)
                REFERENCES employee_release_publications(tenant_id, employee_id, release_id),
            CONSTRAINT fk_activation_event_release FOREIGN KEY (tenant_id, employee_id, release_id)
                REFERENCES employee_release_publications(tenant_id, employee_id, release_id),
            CONSTRAINT ck_activation_event_revision CHECK (revision >= 1),
            CONSTRAINT ck_activation_event_action CHECK
                (action IN ('activate', 'rollout', 'disable', 'rollback'))
        );
        CREATE TRIGGER trg_activation_events_immutable BEFORE UPDATE OR DELETE
            ON employee_activation_events FOR EACH ROW
            EXECUTE FUNCTION gridcrew_reject_immutable_row();
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'gridcrew') THEN
                REVOKE UPDATE, DELETE ON release_dependency_references, release_dependency_edges,
                    employee_release_revocations FROM gridcrew;
                REVOKE INSERT, UPDATE, DELETE ON employee_activation_events FROM gridcrew;
            END IF;
        END $$;
    """)


def downgrade() -> None:
    _execute_script("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM employee_assembly_drafts)
                OR EXISTS (SELECT 1 FROM employee_releases WHERE source_kind = 'assembly')
                OR EXISTS (SELECT 1 FROM employee_evaluation_contexts)
                OR EXISTS (SELECT 1 FROM employee_release_publications)
                OR EXISTS (SELECT 1 FROM employee_workspace_activations)
                OR EXISTS (SELECT 1 FROM position_versions v JOIN positions p
                    ON p.tenant_id = v.tenant_id AND p.id = v.object_id
                    WHERE v.version <> p.version)
                OR EXISTS (SELECT 1 FROM employee_release_revocations) THEN
                RAISE EXCEPTION 'cannot discard M3 assembled release history';
            END IF;
        END $$;
        DROP TABLE employee_activation_events;
        DROP TRIGGER trg_revocation_projection_update ON employee_releases;
        DROP TABLE employee_release_revocations;
        DROP FUNCTION gridcrew_check_revocation_fact();
        DROP TABLE release_dependency_edges;
        DROP TABLE release_dependency_references;
        DROP TRIGGER trg_release_closure_release ON employee_releases;
        DROP TRIGGER trg_release_policy_validate ON employee_release_policy_references;
        DROP FUNCTION gridcrew_validate_release_policy();
        DROP FUNCTION gridcrew_validate_release_edge();
        DROP FUNCTION gridcrew_check_release_closure();
        DROP TRIGGER trg_assembled_release_validate ON employee_releases;
        DROP FUNCTION gridcrew_validate_assembled_release();
        DROP FUNCTION gridcrew_validate_release_reference();
        DROP TRIGGER trg_task_release_purpose ON tasks;
        DROP FUNCTION gridcrew_guard_legacy_task_release();
        DROP TABLE employee_workspace_activations;
        DROP FUNCTION gridcrew_validate_activation();
        DROP TRIGGER trg_employee_active_release ON digital_employees;
        DROP FUNCTION gridcrew_validate_active_release();
        ALTER TABLE digital_employees DROP CONSTRAINT fk_employee_active_release;
        ALTER TABLE digital_employees ADD CONSTRAINT ck_digital_employees_no_m1_release
            CHECK (active_release_id IS NULL);
        DROP TABLE employee_release_publications;
        DROP FUNCTION gridcrew_validate_publication();
        DROP TABLE evaluation_gate_decisions;
        DROP TABLE employee_release_evaluation_bindings;
        DROP FUNCTION gridcrew_validate_release_evaluation_binding();
        DROP TABLE employee_evaluation_contexts;
        DROP FUNCTION gridcrew_validate_evaluation_context();
        ALTER TABLE employee_releases DROP CONSTRAINT ck_employee_release_provenance,
            DROP CONSTRAINT fk_employee_release_draft,
            DROP CONSTRAINT uq_employee_release_employee_id,
            DROP CONSTRAINT ck_employee_releases_source_kind;
        CREATE OR REPLACE FUNCTION gridcrew_protect_employee_release() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'employee release cannot be deleted' USING ERRCODE = '55000';
            END IF;
            IF (OLD.id, OLD.tenant_id, OLD.digital_employee_id, OLD.release_version,
                OLD.workflow_type, OLD.workflow_build_id, OLD.workflow_contract_version,
                OLD.input_schema, OLD.output_schema, OLD.dependency_manifest, OLD.snapshot,
                OLD.checksum, OLD.source_kind, OLD.imported_by, OLD.imported_at) IS DISTINCT FROM
                (NEW.id, NEW.tenant_id, NEW.digital_employee_id, NEW.release_version,
                NEW.workflow_type, NEW.workflow_build_id, NEW.workflow_contract_version,
                NEW.input_schema, NEW.output_schema, NEW.dependency_manifest, NEW.snapshot,
                NEW.checksum, NEW.source_kind, NEW.imported_by, NEW.imported_at)
                OR OLD.status = 'revoked' THEN
                RAISE EXCEPTION 'employee release snapshot is immutable' USING ERRCODE = '55000';
            END IF;
            RETURN NEW;
        END $$;
        ALTER TABLE employee_releases DROP COLUMN dependency_checksum,
            DROP COLUMN draft_revision, DROP COLUMN draft_id, DROP COLUMN assembled_at,
            DROP COLUMN assembled_by, ALTER COLUMN imported_at SET NOT NULL,
            ALTER COLUMN imported_by SET NOT NULL,
            ADD CONSTRAINT ck_employee_releases_source_kind
                CHECK (source_kind = 'acceptance_import');
        ALTER TABLE employee_assembly_drafts DROP CONSTRAINT fk_assembly_draft_current_revision;
        DROP TABLE employee_assembly_draft_revisions;
        DROP TABLE employee_assembly_drafts;
        DROP FUNCTION gridcrew_validate_assembly_revision();
        DROP FUNCTION gridcrew_validate_assembly_draft();
        DROP TRIGGER trg_positions_capture_version ON positions;
        DROP FUNCTION gridcrew_capture_position_version();
        DROP TABLE position_versions;
        DROP FUNCTION gridcrew_m3_canonical_json(jsonb, integer);
    """)
