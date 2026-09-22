"""Create M2 employee release, task, execution reference, and dispatch facts.

Revision ID: 0010_m2_employee_releases_tasks
Revises: 0009_artifact_security_scope
Create Date: 2026-09-22
"""

from collections.abc import Sequence
from typing import Any

from alembic import context, op

revision: str = "0010_m2_employee_releases_tasks"
down_revision: str | None = "0009_artifact_security_scope"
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
        CREATE TABLE employee_releases (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            digital_employee_id uuid NOT NULL,
            release_version integer NOT NULL,
            workflow_type varchar(128) NOT NULL,
            workflow_build_id varchar(256) NOT NULL,
            workflow_contract_version integer NOT NULL,
            input_schema jsonb NOT NULL,
            output_schema jsonb NOT NULL,
            dependency_manifest jsonb NOT NULL,
            snapshot jsonb NOT NULL,
            checksum varchar(64) NOT NULL,
            source_kind varchar(64) NOT NULL,
            status varchar(32) NOT NULL DEFAULT 'executable',
            imported_by uuid NOT NULL REFERENCES principals(id),
            imported_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            revoked_by uuid REFERENCES principals(id),
            revoked_at timestamptz,
            revoke_reason text,
            CONSTRAINT uq_employee_releases_tenant_id_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_employee_releases_employee_version UNIQUE (
                tenant_id, digital_employee_id, release_version
            ),
            CONSTRAINT fk_employee_releases_employee FOREIGN KEY (
                tenant_id, digital_employee_id
            ) REFERENCES digital_employees(tenant_id, id),
            CONSTRAINT ck_employee_releases_version CHECK (release_version >= 1),
            CONSTRAINT ck_employee_releases_contract_version CHECK (
                workflow_contract_version >= 1
            ),
            CONSTRAINT ck_employee_releases_status CHECK (
                status IN ('executable', 'revoked')
            ),
            CONSTRAINT ck_employee_releases_source_kind CHECK (
                source_kind = 'acceptance_import'
            ),
            CONSTRAINT ck_employee_releases_revocation CHECK (
                (status = 'executable' AND revoked_by IS NULL AND revoked_at IS NULL
                    AND revoke_reason IS NULL)
                OR (status = 'revoked' AND revoked_by IS NOT NULL AND revoked_at IS NOT NULL
                    AND revoke_reason IS NOT NULL)
            )
        );
        CREATE INDEX ix_employee_releases_employee
            ON employee_releases(tenant_id, digital_employee_id);

        CREATE TABLE employee_release_policy_references (
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            employee_release_id uuid NOT NULL,
            policy_id uuid NOT NULL,
            policy_version integer NOT NULL,
            PRIMARY KEY (tenant_id, employee_release_id, policy_id, policy_version),
            CONSTRAINT fk_employee_release_policy_references_release FOREIGN KEY (
                tenant_id, employee_release_id
            ) REFERENCES employee_releases(tenant_id, id),
            CONSTRAINT fk_employee_release_policy_references_policy FOREIGN KEY (
                tenant_id, policy_id, policy_version
            ) REFERENCES permission_policy_versions(tenant_id, policy_id, version),
            CONSTRAINT ck_employee_release_policy_version CHECK (policy_version >= 1)
        );

        CREATE FUNCTION gridcrew_protect_employee_release() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'employee release cannot be deleted' USING ERRCODE = '55000';
            END IF;
            IF (OLD.id, OLD.tenant_id, OLD.digital_employee_id, OLD.release_version,
                OLD.workflow_type, OLD.workflow_build_id, OLD.workflow_contract_version,
                OLD.input_schema, OLD.output_schema, OLD.dependency_manifest, OLD.snapshot,
                OLD.checksum, OLD.source_kind, OLD.imported_by, OLD.imported_at)
               IS DISTINCT FROM
               (NEW.id, NEW.tenant_id, NEW.digital_employee_id, NEW.release_version,
                NEW.workflow_type, NEW.workflow_build_id, NEW.workflow_contract_version,
                NEW.input_schema, NEW.output_schema, NEW.dependency_manifest, NEW.snapshot,
                NEW.checksum, NEW.source_kind, NEW.imported_by, NEW.imported_at)
               OR OLD.status = 'revoked' THEN
                RAISE EXCEPTION 'employee release snapshot is immutable'
                    USING ERRCODE = '55000';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER trg_employee_releases_protect
            BEFORE UPDATE OR DELETE ON employee_releases
            FOR EACH ROW EXECUTE FUNCTION gridcrew_protect_employee_release();
        CREATE TRIGGER trg_employee_release_policy_references_immutable
            BEFORE UPDATE OR DELETE ON employee_release_policy_references
            FOR EACH ROW EXECUTE FUNCTION gridcrew_reject_immutable_row();

        CREATE TABLE tasks (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            business_key varchar(128) NOT NULL,
            organization_id uuid NOT NULL,
            workspace_id uuid NOT NULL,
            requester_principal_id uuid NOT NULL,
            owner_principal_id uuid NOT NULL,
            employee_release_id uuid NOT NULL,
            goal text NOT NULL,
            risk_level varchar(32) NOT NULL,
            input_manifest jsonb NOT NULL,
            input_digest varchar(64) NOT NULL,
            version integer NOT NULL DEFAULT 1,
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_tasks_tenant_id_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_tasks_tenant_business_key UNIQUE (tenant_id, business_key),
            CONSTRAINT fk_tasks_organization FOREIGN KEY (
                tenant_id, organization_id
            ) REFERENCES organizations(tenant_id, id),
            CONSTRAINT fk_tasks_workspace FOREIGN KEY (
                tenant_id, workspace_id
            ) REFERENCES workspaces(tenant_id, id),
            CONSTRAINT fk_tasks_requester FOREIGN KEY (
                tenant_id, requester_principal_id
            ) REFERENCES tenant_memberships(tenant_id, principal_id),
            CONSTRAINT fk_tasks_owner FOREIGN KEY (
                tenant_id, owner_principal_id
            ) REFERENCES tenant_memberships(tenant_id, principal_id),
            CONSTRAINT fk_tasks_employee_release FOREIGN KEY (
                tenant_id, employee_release_id
            ) REFERENCES employee_releases(tenant_id, id),
            CONSTRAINT ck_tasks_risk CHECK (
                risk_level IN ('low', 'medium', 'high', 'critical')
            ),
            CONSTRAINT ck_tasks_version CHECK (version >= 1)
        );
        CREATE INDEX ix_tasks_workspace_created
            ON tasks(tenant_id, workspace_id, created_at);

        CREATE TABLE task_input_artifacts (
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            task_id uuid NOT NULL,
            artifact_id uuid NOT NULL,
            artifact_version integer NOT NULL,
            input_role varchar(64) NOT NULL,
            PRIMARY KEY (tenant_id, task_id, artifact_id, artifact_version, input_role),
            CONSTRAINT fk_task_input_artifacts_task FOREIGN KEY (
                tenant_id, task_id
            ) REFERENCES tasks(tenant_id, id),
            CONSTRAINT fk_task_input_artifacts_version FOREIGN KEY (
                tenant_id, artifact_id, artifact_version
            ) REFERENCES artifact_versions(tenant_id, artifact_id, version)
        );
        CREATE TRIGGER trg_task_input_artifacts_immutable
            BEFORE UPDATE OR DELETE ON task_input_artifacts
            FOR EACH ROW EXECUTE FUNCTION gridcrew_reject_immutable_row();

        CREATE TABLE task_deliverables (
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            task_id uuid NOT NULL,
            artifact_id uuid NOT NULL,
            artifact_version integer NOT NULL,
            relation_type varchar(64) NOT NULL,
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (tenant_id, task_id, artifact_id, artifact_version, relation_type),
            CONSTRAINT fk_task_deliverables_task FOREIGN KEY (
                tenant_id, task_id
            ) REFERENCES tasks(tenant_id, id),
            CONSTRAINT fk_task_deliverables_version FOREIGN KEY (
                tenant_id, artifact_id, artifact_version
            ) REFERENCES artifact_versions(tenant_id, artifact_id, version)
        );
        CREATE TRIGGER trg_task_deliverables_immutable
            BEFORE UPDATE OR DELETE ON task_deliverables
            FOR EACH ROW EXECUTE FUNCTION gridcrew_reject_immutable_row();

        CREATE TABLE workflow_execution_chains (
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            task_id uuid NOT NULL,
            namespace varchar(128) NOT NULL,
            workflow_id varchar(256) NOT NULL,
            workflow_type varchar(128) NOT NULL,
            task_queue varchar(256) NOT NULL,
            first_run_id varchar(64) NOT NULL,
            current_run_id varchar(64) NOT NULL,
            current_generation integer NOT NULL,
            worker_build_id varchar(256) NOT NULL,
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (tenant_id, task_id),
            CONSTRAINT uq_workflow_execution_chains_workflow_id UNIQUE (workflow_id),
            CONSTRAINT fk_workflow_execution_chains_task FOREIGN KEY (
                tenant_id, task_id
            ) REFERENCES tasks(tenant_id, id),
            CONSTRAINT ck_workflow_execution_chains_generation CHECK (
                current_generation >= 1
            )
        );

        CREATE TABLE workflow_execution_runs (
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            task_id uuid NOT NULL,
            run_generation integer NOT NULL,
            run_id varchar(64) NOT NULL,
            parent_run_id varchar(64),
            worker_build_id varchar(256) NOT NULL,
            started_at timestamptz NOT NULL,
            closed_at timestamptz,
            close_status varchar(32),
            close_event_id bigint,
            PRIMARY KEY (tenant_id, task_id, run_generation),
            CONSTRAINT uq_workflow_execution_runs_run_id UNIQUE (run_id),
            CONSTRAINT fk_workflow_execution_runs_task FOREIGN KEY (
                tenant_id, task_id
            ) REFERENCES tasks(tenant_id, id),
            CONSTRAINT ck_workflow_execution_runs_generation CHECK (run_generation >= 1),
            CONSTRAINT ck_workflow_execution_runs_close_status CHECK (
                close_status IS NULL OR close_status IN (
                    'completed', 'failed', 'timed_out', 'cancelled', 'terminated'
                )
            )
        );

        CREATE TABLE temporal_dispatch_records (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            kind varchar(32) NOT NULL,
            target_id uuid NOT NULL,
            command_id uuid NOT NULL,
            payload jsonb NOT NULL,
            payload_hash varchar(64) NOT NULL,
            actor_id uuid NOT NULL REFERENCES principals(id),
            expires_at timestamptz NOT NULL,
            status varchar(32) NOT NULL DEFAULT 'pending',
            attempt_count integer NOT NULL DEFAULT 0,
            available_at timestamptz NOT NULL,
            lease_owner varchar(256),
            lease_expires_at timestamptz,
            temporal_request_id varchar(256),
            acknowledged_run_id varchar(64),
            last_error_code varchar(128),
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_temporal_dispatch_identity UNIQUE (
                tenant_id, kind, target_id, command_id
            ),
            CONSTRAINT ck_temporal_dispatch_kind CHECK (
                kind IN ('start', 'update', 'signal', 'schedule_control')
            ),
            CONSTRAINT ck_temporal_dispatch_status CHECK (
                status IN ('pending', 'leased', 'acknowledged', 'rejected',
                    'outcome_unknown', 'quarantined')
            ),
            CONSTRAINT ck_temporal_dispatch_attempt_count CHECK (attempt_count >= 0)
        );
        CREATE INDEX ix_temporal_dispatch_claim
            ON temporal_dispatch_records(status, available_at, lease_expires_at);

        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'gridcrew') THEN
                REVOKE UPDATE, DELETE ON employee_release_policy_references FROM gridcrew;
                REVOKE DELETE ON employee_releases FROM gridcrew;
                REVOKE UPDATE, DELETE ON task_input_artifacts FROM gridcrew;
                REVOKE UPDATE, DELETE ON task_deliverables FROM gridcrew;
                REVOKE DELETE ON workflow_execution_runs FROM gridcrew;
                REVOKE DELETE ON temporal_dispatch_records FROM gridcrew;
            END IF;
        END;
        $$;
        """
    )


def downgrade() -> None:
    _execute_script(
        """
        DROP TABLE temporal_dispatch_records;
        DROP TABLE workflow_execution_runs;
        DROP TABLE workflow_execution_chains;
        DROP TABLE task_deliverables;
        DROP TABLE task_input_artifacts;
        DROP TABLE tasks;
        DROP TRIGGER trg_employee_release_policy_references_immutable
            ON employee_release_policy_references;
        DROP TABLE employee_release_policy_references;
        DROP TRIGGER trg_employee_releases_protect ON employee_releases;
        DROP FUNCTION gridcrew_protect_employee_release();
        DROP TABLE employee_releases;
        """
    )
