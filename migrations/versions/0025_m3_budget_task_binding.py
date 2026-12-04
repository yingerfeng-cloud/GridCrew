"""Immutable task accounting assignments; no evaluation, dispatch or model send authority."""

from typing import Any

from alembic import context, op

revision = "0025_m3_budget_task_binding"
down_revision = "0024_m3_model_call_journal"
branch_labels = None
depends_on = None

DDL = """
CREATE TABLE model_budget_task_bindings (
    tenant_id UUID NOT NULL,
    task_id UUID NOT NULL,
    profile_key VARCHAR(64) NOT NULL,
    round_account_id UUID NOT NULL,
    created_by UUID NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, task_id),
    CONSTRAINT fk_model_budget_binding_task FOREIGN KEY (tenant_id, task_id)
        REFERENCES tasks (tenant_id, id),
    CONSTRAINT fk_model_budget_binding_pool FOREIGN KEY (tenant_id, profile_key)
        REFERENCES model_budget_pools (tenant_id, profile_key),
    CONSTRAINT fk_model_budget_binding_round FOREIGN KEY (tenant_id, round_account_id)
        REFERENCES model_budget_accounts (tenant_id, id),
    CONSTRAINT fk_model_budget_binding_creator FOREIGN KEY (tenant_id, created_by)
        REFERENCES tenant_memberships (tenant_id, principal_id),
    CONSTRAINT ck_model_budget_binding_profile CHECK (profile_key = 'm3-acceptance-v1')
);
CREATE FUNCTION gridcrew_budget_task_binding_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'task budget binding is immutable' USING ERRCODE = '23514';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM model_budget_accounts a WHERE a.tenant_id = NEW.tenant_id
        AND a.id = NEW.round_account_id AND a.profile_key = NEW.profile_key AND a.kind = 'round'
    ) THEN
        RAISE EXCEPTION 'task budget binding requires its concrete round account'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_model_budget_task_binding_guard BEFORE INSERT OR UPDATE OR DELETE
    ON model_budget_task_bindings FOR EACH ROW
    EXECUTE FUNCTION gridcrew_budget_task_binding_guard();
"""


def _execute(sql: str) -> None:
    if context.is_offline_mode():
        op.execute(sql)
    else:
        connection: Any = op.get_bind().connection
        connection.run_async(lambda conn: conn.execute(sql))


def upgrade() -> None:
    _execute(DDL)


def downgrade() -> None:
    _execute("""
    DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM model_budget_task_bindings) THEN
            RAISE EXCEPTION 'task budget binding history prevents downgrade'
                USING ERRCODE = '23514';
        END IF;
    END $$;
    DROP TABLE model_budget_task_bindings;
    DROP FUNCTION gridcrew_budget_task_binding_guard();
    """)
