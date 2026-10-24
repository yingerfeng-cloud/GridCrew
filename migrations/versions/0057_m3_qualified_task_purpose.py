"""Admit typed assembled Tasks only with their existing qualified source graphs."""

from typing import Any

from alembic import context, op

revision = "0057_m3_qualified_task_purpose"
down_revision = "0056_m3_usage_suite_rules"
branch_labels = None
depends_on = None

UPGRADE = r"""
CREATE OR REPLACE FUNCTION gridcrew_guard_legacy_task_release() RETURNS trigger
LANGUAGE plpgsql AS $$ BEGIN
    IF EXISTS (SELECT 1 FROM employee_releases WHERE tenant_id=NEW.tenant_id
        AND id=NEW.employee_release_id AND source_kind<>'acceptance_import')
        AND (NEW.input_manifest->'schema_version' IS DISTINCT FROM '2'::jsonb
            OR COALESCE(NEW.input_manifest->>'purpose','') NOT IN ('evaluation','formal')) THEN
        RAISE EXCEPTION 'assembled task requires its qualified purpose path'
            USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;

CREATE FUNCTION gridcrew_evaluation_task_requires_source() RETURNS trigger
LANGUAGE plpgsql AS $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM evaluation_case_tasks ct
        JOIN evaluation_runs r ON (r.tenant_id,r.id)=(ct.tenant_id,ct.run_id)
        WHERE (ct.tenant_id,ct.task_id)=(NEW.tenant_id,NEW.id)
            AND r.release_id=NEW.employee_release_id
            AND r.organization_id=NEW.organization_id AND r.workspace_id=NEW.workspace_id
            AND r.requested_by=NEW.requester_principal_id
            AND ct.input_digest=NEW.input_digest
            AND r.employee_id::text=NEW.input_manifest->>'employee_id'
            AND r.evaluation_context_id::text=NEW.input_manifest->>'evaluation_context_id'
            AND r.snapshot->>'execution_principal_id'
                =NEW.input_manifest->>'execution_principal_id'
    ) THEN
        RAISE EXCEPTION 'evaluation Task requires its original case and complete Run source'
            USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
CREATE CONSTRAINT TRIGGER evaluation_task_requires_source AFTER INSERT ON tasks
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
    WHEN (NEW.input_manifest->>'schema_version'='2'
        AND NEW.input_manifest->>'purpose'='evaluation')
    EXECUTE FUNCTION gridcrew_evaluation_task_requires_source();
"""

DOWNGRADE = r"""
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM tasks t JOIN employee_releases r
        ON (r.tenant_id,r.id)=(t.tenant_id,t.employee_release_id)
        WHERE r.source_kind<>'acceptance_import') THEN
        RAISE EXCEPTION 'qualified assembled Task history prevents downgrade'
            USING ERRCODE='23514';
    END IF;
END $$;
DROP TRIGGER evaluation_task_requires_source ON tasks;
DROP FUNCTION gridcrew_evaluation_task_requires_source();
CREATE OR REPLACE FUNCTION gridcrew_guard_legacy_task_release() RETURNS trigger
LANGUAGE plpgsql AS $$ BEGIN
    IF EXISTS (SELECT 1 FROM employee_releases WHERE tenant_id=NEW.tenant_id
        AND id=NEW.employee_release_id AND source_kind<>'acceptance_import') THEN
        RAISE EXCEPTION 'assembled task requires its qualified purpose path'
            USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
"""


def _execute(sql: str) -> None:
    if context.is_offline_mode():
        op.execute(sql)
    else:
        connection: Any = op.get_bind().connection
        connection.run_async(lambda conn: conn.execute(sql))


def upgrade() -> None:
    # Existing Run and formal-Task deferred graphs remain mandatory. This adds
    # the missing reverse edge: a claimed evaluation purpose needs a real case.
    _execute(UPGRADE)


def downgrade() -> None:
    _execute(DOWNGRADE)
