"""Create M2 command, input revision, and approval facts.

Revision ID: 0011_m2_commands_approvals
Revises: 0010_m2_employee_releases_tasks
Create Date: 2026-09-22
"""

from collections.abc import Sequence
from typing import Any

from alembic import context, op

revision: str = "0011_m2_commands_approvals"
down_revision: str | None = "0010_m2_employee_releases_tasks"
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
        CREATE TABLE task_commands (
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            command_id uuid NOT NULL,
            schema_version integer NOT NULL DEFAULT 1,
            task_id uuid NOT NULL,
            command_type varchar(64) NOT NULL,
            target_input_round integer,
            target_approval_round integer,
            expected_task_version integer,
            actor_id uuid NOT NULL REFERENCES principals(id),
            organization_id uuid NOT NULL,
            workspace_id uuid NOT NULL,
            payload jsonb NOT NULL,
            payload_hash varchar(64) NOT NULL,
            correlation_id varchar(256) NOT NULL,
            trace_id varchar(64) NOT NULL,
            expires_at timestamptz NOT NULL,
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (tenant_id, command_id),
            CONSTRAINT fk_task_commands_task FOREIGN KEY (
                tenant_id, task_id
            ) REFERENCES tasks(tenant_id, id),
            CONSTRAINT fk_task_commands_organization FOREIGN KEY (
                tenant_id, organization_id
            ) REFERENCES organizations(tenant_id, id),
            CONSTRAINT fk_task_commands_workspace FOREIGN KEY (
                tenant_id, workspace_id
            ) REFERENCES workspaces(tenant_id, id),
            CONSTRAINT ck_task_commands_schema CHECK (schema_version >= 1)
        );
        CREATE TRIGGER trg_task_commands_immutable
            BEFORE UPDATE OR DELETE ON task_commands
            FOR EACH ROW EXECUTE FUNCTION gridcrew_reject_immutable_row();

        CREATE TABLE command_receipts (
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            command_id uuid NOT NULL,
            receipt_sequence integer NOT NULL,
            phase varchar(32) NOT NULL,
            result_code varchar(128),
            result_summary jsonb NOT NULL,
            run_id varchar(64),
            run_generation integer NOT NULL DEFAULT 1,
            accepted_at timestamptz,
            completed_at timestamptz,
            source_event_id varchar(256) NOT NULL,
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (tenant_id, command_id, receipt_sequence),
            CONSTRAINT uq_command_receipts_source_event UNIQUE (
                tenant_id, source_event_id
            ),
            CONSTRAINT fk_command_receipts_command FOREIGN KEY (
                tenant_id, command_id
            ) REFERENCES task_commands(tenant_id, command_id),
            CONSTRAINT ck_command_receipts_sequence CHECK (receipt_sequence >= 1),
            CONSTRAINT ck_command_receipts_generation CHECK (run_generation >= 1),
            CONSTRAINT ck_command_receipts_phase CHECK (
                phase IN ('persisted', 'delivery_unknown', 'accepted', 'processing',
                    'completed', 'rejected')
            )
        );
        CREATE TRIGGER trg_command_receipts_immutable
            BEFORE UPDATE OR DELETE ON command_receipts
            FOR EACH ROW EXECUTE FUNCTION gridcrew_reject_immutable_row();

        CREATE TABLE input_requests (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            task_id uuid NOT NULL,
            round integer NOT NULL,
            schema jsonb NOT NULL,
            baseline_input_digest varchar(64) NOT NULL,
            assignee_principal_id uuid NOT NULL REFERENCES principals(id),
            deadline_at timestamptz NOT NULL,
            close_reason varchar(32),
            closed_at timestamptz,
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_input_requests_tenant_id_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_input_requests_round UNIQUE (tenant_id, task_id, round),
            CONSTRAINT fk_input_requests_task FOREIGN KEY (
                tenant_id, task_id
            ) REFERENCES tasks(tenant_id, id),
            CONSTRAINT ck_input_requests_round CHECK (round >= 1),
            CONSTRAINT ck_input_requests_close_reason CHECK (
                close_reason IS NULL OR close_reason IN ('provided', 'timed_out', 'cancelled')
            )
        );

        CREATE FUNCTION gridcrew_protect_input_request() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' OR OLD.close_reason IS NOT NULL OR
               (OLD.id, OLD.tenant_id, OLD.task_id, OLD.round, OLD.schema,
                OLD.baseline_input_digest, OLD.assignee_principal_id, OLD.deadline_at,
                OLD.created_at)
               IS DISTINCT FROM
               (NEW.id, NEW.tenant_id, NEW.task_id, NEW.round, NEW.schema,
                NEW.baseline_input_digest, NEW.assignee_principal_id, NEW.deadline_at,
                NEW.created_at) THEN
                RAISE EXCEPTION 'input request facts are immutable' USING ERRCODE = '55000';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER trg_input_requests_protect
            BEFORE UPDATE OR DELETE ON input_requests
            FOR EACH ROW EXECUTE FUNCTION gridcrew_protect_input_request();

        CREATE TABLE input_revisions (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            task_id uuid NOT NULL,
            request_id uuid NOT NULL,
            round integer NOT NULL,
            revision integer NOT NULL,
            submitted_by uuid NOT NULL REFERENCES principals(id),
            values jsonb NOT NULL,
            input_digest varchar(64) NOT NULL,
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_input_revisions_tenant_id_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_input_revisions_revision UNIQUE (
                tenant_id, request_id, revision
            ),
            CONSTRAINT fk_input_revisions_request FOREIGN KEY (
                tenant_id, request_id
            ) REFERENCES input_requests(tenant_id, id),
            CONSTRAINT fk_input_revisions_task FOREIGN KEY (
                tenant_id, task_id
            ) REFERENCES tasks(tenant_id, id),
            CONSTRAINT ck_input_revisions_versions CHECK (round >= 1 AND revision >= 1)
        );
        CREATE TRIGGER trg_input_revisions_immutable
            BEFORE UPDATE OR DELETE ON input_revisions
            FOR EACH ROW EXECUTE FUNCTION gridcrew_reject_immutable_row();

        CREATE TABLE input_revision_artifacts (
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            input_revision_id uuid NOT NULL,
            artifact_id uuid NOT NULL,
            artifact_version integer NOT NULL,
            PRIMARY KEY (tenant_id, input_revision_id, artifact_id, artifact_version),
            CONSTRAINT fk_input_revision_artifacts_revision FOREIGN KEY (
                tenant_id, input_revision_id
            ) REFERENCES input_revisions(tenant_id, id),
            CONSTRAINT fk_input_revision_artifacts_version FOREIGN KEY (
                tenant_id, artifact_id, artifact_version
            ) REFERENCES artifact_versions(tenant_id, artifact_id, version)
        );
        CREATE TRIGGER trg_input_revision_artifacts_immutable
            BEFORE UPDATE OR DELETE ON input_revision_artifacts
            FOR EACH ROW EXECUTE FUNCTION gridcrew_reject_immutable_row();

        CREATE TABLE approvals (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            task_id uuid NOT NULL,
            approval_type varchar(64) NOT NULL,
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_approvals_tenant_id_id UNIQUE (tenant_id, id),
            CONSTRAINT fk_approvals_task FOREIGN KEY (
                tenant_id, task_id
            ) REFERENCES tasks(tenant_id, id)
        );
        CREATE TRIGGER trg_approvals_immutable
            BEFORE UPDATE OR DELETE ON approvals
            FOR EACH ROW EXECUTE FUNCTION gridcrew_reject_immutable_row();

        CREATE TABLE approval_rounds (
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            approval_id uuid NOT NULL,
            round integer NOT NULL,
            target_action varchar(128) NOT NULL,
            subject_digest varchar(64) NOT NULL,
            input_revision_id uuid,
            artifact_id uuid,
            artifact_version integer,
            risk_level varchar(32) NOT NULL,
            approver_principal_id uuid NOT NULL REFERENCES principals(id),
            escalation_principal_id uuid REFERENCES principals(id),
            deadline_at timestamptz NOT NULL,
            child_workflow_id varchar(256) NOT NULL,
            child_run_id varchar(64) NOT NULL,
            status_view varchar(32) NOT NULL,
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (tenant_id, approval_id, round),
            CONSTRAINT fk_approval_rounds_approval FOREIGN KEY (
                tenant_id, approval_id
            ) REFERENCES approvals(tenant_id, id),
            CONSTRAINT fk_approval_rounds_input_revision FOREIGN KEY (
                tenant_id, input_revision_id
            ) REFERENCES input_revisions(tenant_id, id),
            CONSTRAINT fk_approval_rounds_artifact_version FOREIGN KEY (
                tenant_id, artifact_id, artifact_version
            ) REFERENCES artifact_versions(tenant_id, artifact_id, version),
            CONSTRAINT ck_approval_rounds_round CHECK (round >= 1),
            CONSTRAINT ck_approval_rounds_risk CHECK (
                risk_level IN ('low', 'medium', 'high', 'critical')
            )
        );

        CREATE FUNCTION gridcrew_protect_approval_round() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' OR
               (OLD.tenant_id, OLD.approval_id, OLD.round, OLD.target_action,
                OLD.subject_digest, OLD.input_revision_id, OLD.artifact_id,
                OLD.artifact_version, OLD.risk_level, OLD.approver_principal_id,
                OLD.escalation_principal_id, OLD.deadline_at, OLD.child_workflow_id,
                OLD.child_run_id, OLD.created_at)
               IS DISTINCT FROM
               (NEW.tenant_id, NEW.approval_id, NEW.round, NEW.target_action,
                NEW.subject_digest, NEW.input_revision_id, NEW.artifact_id,
                NEW.artifact_version, NEW.risk_level, NEW.approver_principal_id,
                NEW.escalation_principal_id, NEW.deadline_at, NEW.child_workflow_id,
                NEW.child_run_id, NEW.created_at) THEN
                RAISE EXCEPTION 'approval round facts are immutable' USING ERRCODE = '55000';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER trg_approval_rounds_protect
            BEFORE UPDATE OR DELETE ON approval_rounds
            FOR EACH ROW EXECUTE FUNCTION gridcrew_protect_approval_round();

        CREATE TABLE approval_decisions (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            approval_id uuid NOT NULL,
            round integer NOT NULL,
            command_id uuid NOT NULL,
            decision varchar(32) NOT NULL,
            conditions jsonb NOT NULL,
            decided_by uuid NOT NULL REFERENCES principals(id),
            authorization_result jsonb NOT NULL,
            policy_versions jsonb NOT NULL,
            decided_at timestamptz NOT NULL,
            CONSTRAINT uq_approval_decisions_tenant_id_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_approval_decisions_winner UNIQUE (
                tenant_id, approval_id, round
            ),
            CONSTRAINT fk_approval_decisions_round FOREIGN KEY (
                tenant_id, approval_id, round
            ) REFERENCES approval_rounds(tenant_id, approval_id, round),
            CONSTRAINT fk_approval_decisions_command FOREIGN KEY (
                tenant_id, command_id
            ) REFERENCES task_commands(tenant_id, command_id),
            CONSTRAINT ck_approval_decisions_decision CHECK (
                decision IN ('approved', 'rejected', 'changes_requested',
                    'conditionally_approved', 'timed_out')
            )
        );
        CREATE TRIGGER trg_approval_decisions_immutable
            BEFORE UPDATE OR DELETE ON approval_decisions
            FOR EACH ROW EXECUTE FUNCTION gridcrew_reject_immutable_row();

        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'gridcrew') THEN
                REVOKE UPDATE, DELETE ON task_commands FROM gridcrew;
                REVOKE UPDATE, DELETE ON command_receipts FROM gridcrew;
                REVOKE DELETE ON input_requests FROM gridcrew;
                REVOKE UPDATE, DELETE ON input_revisions FROM gridcrew;
                REVOKE UPDATE, DELETE ON input_revision_artifacts FROM gridcrew;
                REVOKE UPDATE, DELETE ON approvals FROM gridcrew;
                REVOKE DELETE ON approval_rounds FROM gridcrew;
                REVOKE UPDATE, DELETE ON approval_decisions FROM gridcrew;
            END IF;
        END;
        $$;
        """
    )


def downgrade() -> None:
    _execute_script(
        """
        DROP TABLE approval_decisions;
        DROP TRIGGER trg_approval_rounds_protect ON approval_rounds;
        DROP FUNCTION gridcrew_protect_approval_round();
        DROP TABLE approval_rounds;
        DROP TABLE approvals;
        DROP TABLE input_revision_artifacts;
        DROP TABLE input_revisions;
        DROP TRIGGER trg_input_requests_protect ON input_requests;
        DROP FUNCTION gridcrew_protect_input_request();
        DROP TABLE input_requests;
        DROP TABLE command_receipts;
        DROP TABLE task_commands;
        """
    )
