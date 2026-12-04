"""Create M2 schedule, execution projection, and operation facts.

Revision ID: 0012_m2_schedules_execution
Revises: 0011_m2_commands_approvals
Create Date: 2026-09-22
"""

from collections.abc import Sequence
from typing import Any

from alembic import context, op

revision: str = "0012_m2_schedules_execution"
down_revision: str | None = "0011_m2_commands_approvals"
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
        CREATE TABLE schedule_bindings (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            business_key varchar(128) NOT NULL,
            organization_id uuid NOT NULL,
            workspace_id uuid NOT NULL,
            temporal_schedule_id varchar(256) NOT NULL,
            employee_release_id uuid NOT NULL,
            service_principal_id uuid NOT NULL,
            status varchar(32) NOT NULL DEFAULT 'paused',
            current_revision integer NOT NULL DEFAULT 1,
            version integer NOT NULL DEFAULT 1,
            created_by uuid NOT NULL REFERENCES principals(id),
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_schedule_bindings_tenant_id_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_schedule_bindings_tenant_business_key UNIQUE (
                tenant_id, business_key
            ),
            CONSTRAINT uq_schedule_bindings_temporal_id UNIQUE (temporal_schedule_id),
            CONSTRAINT fk_schedule_bindings_organization FOREIGN KEY (
                tenant_id, organization_id
            ) REFERENCES organizations(tenant_id, id),
            CONSTRAINT fk_schedule_bindings_workspace FOREIGN KEY (
                tenant_id, workspace_id
            ) REFERENCES workspaces(tenant_id, id),
            CONSTRAINT fk_schedule_bindings_release FOREIGN KEY (
                tenant_id, employee_release_id
            ) REFERENCES employee_releases(tenant_id, id),
            CONSTRAINT fk_schedule_bindings_service_membership FOREIGN KEY (
                tenant_id, service_principal_id
            ) REFERENCES tenant_memberships(tenant_id, principal_id),
            CONSTRAINT ck_schedule_bindings_status CHECK (
                status IN ('paused', 'enabled', 'deleted')
            ),
            CONSTRAINT ck_schedule_bindings_versions CHECK (
                current_revision >= 1 AND version >= 1
            )
        );

        CREATE TABLE schedule_revisions (
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            schedule_id uuid NOT NULL,
            revision integer NOT NULL,
            spec jsonb NOT NULL,
            time_zone varchar(128) NOT NULL,
            start_at timestamptz,
            end_at timestamptz,
            overlap_policy varchar(32) NOT NULL,
            catchup_window_seconds integer NOT NULL,
            max_backfill_occurrences integer NOT NULL,
            input_manifest jsonb NOT NULL,
            input_digest varchar(64) NOT NULL,
            created_by uuid NOT NULL REFERENCES principals(id),
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (tenant_id, schedule_id, revision),
            CONSTRAINT fk_schedule_revisions_binding FOREIGN KEY (
                tenant_id, schedule_id
            ) REFERENCES schedule_bindings(tenant_id, id),
            CONSTRAINT ck_schedule_revisions_revision CHECK (revision >= 1),
            CONSTRAINT ck_schedule_revisions_overlap CHECK (
                overlap_policy IN ('skip', 'buffer_one')
            ),
            CONSTRAINT ck_schedule_revisions_catchup CHECK (
                catchup_window_seconds BETWEEN 60 AND 86400
            ),
            CONSTRAINT ck_schedule_revisions_backfill CHECK (
                max_backfill_occurrences BETWEEN 0 AND 100
            )
        );
        CREATE TRIGGER trg_schedule_revisions_immutable
            BEFORE UPDATE OR DELETE ON schedule_revisions
            FOR EACH ROW EXECUTE FUNCTION gridcrew_reject_immutable_row();

        CREATE TABLE schedule_occurrences (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            schedule_id uuid NOT NULL,
            occurrence_key varchar(256) NOT NULL,
            scheduled_at timestamptz NOT NULL,
            trigger_kind varchar(32) NOT NULL,
            task_id uuid NOT NULL,
            workflow_id varchar(256),
            run_id varchar(64),
            result varchar(32) NOT NULL,
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_schedule_occurrences_key UNIQUE (
                tenant_id, schedule_id, occurrence_key
            ),
            CONSTRAINT fk_schedule_occurrences_binding FOREIGN KEY (
                tenant_id, schedule_id
            ) REFERENCES schedule_bindings(tenant_id, id),
            CONSTRAINT fk_schedule_occurrences_task FOREIGN KEY (
                tenant_id, task_id
            ) REFERENCES tasks(tenant_id, id),
            CONSTRAINT ck_schedule_occurrences_trigger CHECK (
                trigger_kind IN ('scheduled', 'manual', 'backfill', 'retry')
            )
        );

        CREATE FUNCTION gridcrew_protect_schedule_occurrence() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' OR
               (OLD.id, OLD.tenant_id, OLD.schedule_id, OLD.occurrence_key,
                OLD.scheduled_at, OLD.trigger_kind, OLD.task_id, OLD.created_at)
               IS DISTINCT FROM
               (NEW.id, NEW.tenant_id, NEW.schedule_id, NEW.occurrence_key,
                NEW.scheduled_at, NEW.trigger_kind, NEW.task_id, NEW.created_at) THEN
                RAISE EXCEPTION 'schedule occurrence identity is immutable'
                    USING ERRCODE = '55000';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER trg_schedule_occurrences_protect
            BEFORE UPDATE OR DELETE ON schedule_occurrences
            FOR EACH ROW EXECUTE FUNCTION gridcrew_protect_schedule_occurrence();

        CREATE TABLE execution_projections (
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            task_id uuid NOT NULL,
            state varchar(64) NOT NULL,
            detail_code varchar(128),
            namespace varchar(128) NOT NULL,
            workflow_id varchar(256) NOT NULL,
            run_id varchar(64) NOT NULL,
            run_generation integer NOT NULL,
            run_sequence integer NOT NULL,
            chain_sequence integer NOT NULL,
            input_round integer,
            approval_round integer,
            progress integer NOT NULL DEFAULT 0,
            source varchar(64) NOT NULL,
            source_event_id varchar(256) NOT NULL,
            observed_at timestamptz NOT NULL,
            synchronized_at timestamptz NOT NULL,
            sync_status varchar(32) NOT NULL,
            PRIMARY KEY (tenant_id, task_id),
            CONSTRAINT uq_execution_projection_source UNIQUE (
                tenant_id, source_event_id
            ),
            CONSTRAINT fk_execution_projections_task FOREIGN KEY (
                tenant_id, task_id
            ) REFERENCES tasks(tenant_id, id),
            CONSTRAINT ck_execution_projections_sequences CHECK (
                run_generation >= 1 AND run_sequence >= 1 AND chain_sequence >= 1
            ),
            CONSTRAINT ck_execution_projections_sync CHECK (
                sync_status IN ('current', 'stale', 'unknown')
            )
        );

        CREATE TABLE execution_timeline_events (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            task_id uuid NOT NULL,
            chain_sequence integer NOT NULL,
            run_id varchar(64) NOT NULL,
            run_generation integer NOT NULL,
            run_sequence integer NOT NULL,
            event_type varchar(128) NOT NULL,
            summary jsonb NOT NULL,
            source varchar(64) NOT NULL,
            source_event_id varchar(256) NOT NULL,
            occurred_at timestamptz NOT NULL,
            observed_at timestamptz NOT NULL,
            CONSTRAINT uq_execution_timeline_chain UNIQUE (
                tenant_id, task_id, chain_sequence
            ),
            CONSTRAINT uq_execution_timeline_source UNIQUE (
                tenant_id, source_event_id
            ),
            CONSTRAINT fk_execution_timeline_events_task FOREIGN KEY (
                tenant_id, task_id
            ) REFERENCES tasks(tenant_id, id),
            CONSTRAINT ck_execution_timeline_sequences CHECK (
                run_generation >= 1 AND run_sequence >= 1 AND chain_sequence >= 1
            )
        );
        CREATE INDEX ix_execution_timeline_task
            ON execution_timeline_events(tenant_id, task_id, chain_sequence);
        CREATE TRIGGER trg_execution_timeline_immutable
            BEFORE UPDATE OR DELETE ON execution_timeline_events
            FOR EACH ROW EXECUTE FUNCTION gridcrew_reject_immutable_row();

        CREATE TABLE activity_operations (
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            operation_id uuid NOT NULL,
            task_id uuid NOT NULL,
            operation_type varchar(128) NOT NULL,
            target_type varchar(128) NOT NULL,
            target_id uuid NOT NULL,
            request_hash varchar(64) NOT NULL,
            state varchar(32) NOT NULL,
            external_receipt jsonb,
            result_digest varchar(64),
            first_run_id varchar(64) NOT NULL,
            completed_run_id varchar(64),
            attempt_count integer NOT NULL DEFAULT 0,
            outcome_verified_at timestamptz,
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (tenant_id, operation_id),
            CONSTRAINT fk_activity_operations_task FOREIGN KEY (
                tenant_id, task_id
            ) REFERENCES tasks(tenant_id, id),
            CONSTRAINT ck_activity_operations_state CHECK (
                state IN ('claimed', 'applied', 'outcome_unknown', 'failed',
                    'compensating', 'compensated', 'compensation_pending')
            ),
            CONSTRAINT ck_activity_operations_attempts CHECK (attempt_count >= 0)
        );

        CREATE TABLE compensation_receipts (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            compensation_operation_id uuid NOT NULL UNIQUE,
            original_operation_id uuid NOT NULL,
            task_id uuid NOT NULL,
            action varchar(128) NOT NULL,
            request_hash varchar(64) NOT NULL,
            result varchar(32) NOT NULL,
            result_digest varchar(64),
            performed_by uuid NOT NULL REFERENCES principals(id),
            performed_at timestamptz NOT NULL,
            failure_code varchar(128),
            CONSTRAINT uq_compensation_receipts_tenant_id_id UNIQUE (tenant_id, id),
            CONSTRAINT fk_compensation_receipts_operation FOREIGN KEY (
                tenant_id, original_operation_id
            ) REFERENCES activity_operations(tenant_id, operation_id),
            CONSTRAINT fk_compensation_receipts_task FOREIGN KEY (
                tenant_id, task_id
            ) REFERENCES tasks(tenant_id, id),
            CONSTRAINT ck_compensation_receipts_result CHECK (
                result IN ('completed', 'failed')
            )
        );
        CREATE TRIGGER trg_compensation_receipts_immutable
            BEFORE UPDATE OR DELETE ON compensation_receipts
            FOR EACH ROW EXECUTE FUNCTION gridcrew_reject_immutable_row();

        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'gridcrew') THEN
                REVOKE UPDATE, DELETE ON schedule_revisions FROM gridcrew;
                REVOKE DELETE ON schedule_occurrences FROM gridcrew;
                REVOKE UPDATE, DELETE ON execution_timeline_events FROM gridcrew;
                REVOKE UPDATE, DELETE ON compensation_receipts FROM gridcrew;
            END IF;
        END;
        $$;
        """
    )


def downgrade() -> None:
    _execute_script(
        """
        DROP TABLE compensation_receipts;
        DROP TABLE activity_operations;
        DROP TABLE execution_timeline_events;
        DROP TABLE execution_projections;
        DROP TRIGGER trg_schedule_occurrences_protect ON schedule_occurrences;
        DROP FUNCTION gridcrew_protect_schedule_occurrence();
        DROP TABLE schedule_occurrences;
        DROP TABLE schedule_revisions;
        DROP TABLE schedule_bindings;
        """
    )
