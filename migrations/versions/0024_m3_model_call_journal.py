"""Frozen model call request, attempt and receipt facts; no provider activation."""

from typing import Any

from alembic import context, op

revision = "0024_m3_model_call_journal"
down_revision = "0023_m3_model_budget"
branch_labels = None
depends_on = None
DDL = """

CREATE TABLE model_calls (
	id UUID NOT NULL,
	tenant_id UUID NOT NULL,
	operation_id UUID NOT NULL,
	call_key VARCHAR(128) NOT NULL,
	model_policy_id UUID NOT NULL,
	model_policy_version INTEGER NOT NULL,
	revision INTEGER NOT NULL,
	request_hash VARCHAR(64) NOT NULL,
	request_body JSONB NOT NULL,
	budget_reservation_id UUID NOT NULL,
	deadline TIMESTAMP WITH TIME ZONE NOT NULL,
	state VARCHAR(16) NOT NULL,
	fence INTEGER NOT NULL,
	attempt_count INTEGER NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_model_call_tenant UNIQUE (tenant_id, id),
	CONSTRAINT uq_model_call_key UNIQUE (tenant_id, call_key),
	CONSTRAINT uq_model_call_operation UNIQUE (tenant_id, operation_id),
        CONSTRAINT fk_model_call_operation FOREIGN KEY(tenant_id, operation_id) REFERENCES
activity_operations (tenant_id, operation_id),
        CONSTRAINT fk_model_call_budget FOREIGN KEY(tenant_id, budget_reservation_id)
REFERENCES model_budget_reservations (tenant_id, id),
        CONSTRAINT fk_model_call_policy FOREIGN KEY(tenant_id, model_policy_id,
model_policy_version) REFERENCES model_policy_versions (tenant_id, object_id, version),
	CONSTRAINT ck_model_call_revision CHECK (revision >= 1),
	CONSTRAINT ck_model_call_hash CHECK (request_hash ~ '^[0-9a-f]{64}$'),
        CONSTRAINT ck_model_call_state CHECK (state IN
('registered','claimed','sending','unknown','received')),
        CONSTRAINT ck_model_call_attempt_count CHECK (fence >= 0 AND attempt_count >= 0 AND
attempt_count <= 6),
	FOREIGN KEY(tenant_id) REFERENCES tenants (id)
)

;

CREATE TABLE model_call_attempts (
	tenant_id UUID NOT NULL,
	call_id UUID NOT NULL,
	number INTEGER NOT NULL,
	fence INTEGER NOT NULL,
	token UUID NOT NULL,
	owner_principal_id UUID NOT NULL,
	lease_until TIMESTAMP WITH TIME ZONE NOT NULL,
	target_key VARCHAR(128) NOT NULL,
	state VARCHAR(24) NOT NULL,
	sent_at TIMESTAMP WITH TIME ZONE,
	PRIMARY KEY (tenant_id, call_id, number),
        CONSTRAINT fk_model_attempt_call FOREIGN KEY(tenant_id, call_id) REFERENCES model_calls
(tenant_id, id),
	CONSTRAINT ck_model_attempt_number CHECK (number >= 1 AND number <= 6 AND fence >= 1),
        CONSTRAINT ck_model_attempt_state CHECK (state IN
('claimed','abandoned_unsent','sending','unknown','received')),
        CONSTRAINT fk_model_attempt_owner FOREIGN KEY(tenant_id, owner_principal_id) REFERENCES
tenant_memberships (tenant_id, principal_id)
)

;

CREATE TABLE model_call_receipts (
	id UUID NOT NULL,
	tenant_id UUID NOT NULL,
	call_id UUID NOT NULL,
	attempt_number INTEGER NOT NULL,
	checksum VARCHAR(64) NOT NULL,
	body JSONB NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (id),
        CONSTRAINT fk_model_receipt_attempt FOREIGN KEY(tenant_id, call_id, attempt_number)
REFERENCES model_call_attempts (tenant_id, call_id, number),
	CONSTRAINT uq_model_receipt_bytes UNIQUE (tenant_id, call_id, attempt_number, checksum),
	CONSTRAINT ck_model_receipt_hash CHECK (checksum ~ '^[0-9a-f]{64}$'),
	FOREIGN KEY(tenant_id) REFERENCES tenants (id)
)

;
"""


def _execute(script: str) -> None:
    if context.is_offline_mode():
        op.execute(script)
    else:
        connection: Any = op.get_bind().connection
        connection.run_async(lambda conn: conn.execute(script))


def upgrade() -> None:
    _execute(DDL)
    _execute(GUARDS)


def downgrade() -> None:
    _execute("""
    DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM model_calls) THEN
            RAISE EXCEPTION 'model call history prevents downgrade' USING ERRCODE = '23514';
        END IF;
    END $$;
    DROP TABLE model_call_receipts, model_call_attempts, model_calls;
    DROP FUNCTION gridcrew_model_call_guard();
    DROP FUNCTION gridcrew_model_call_graph();
    """)


GUARDS = r"""
CREATE FUNCTION gridcrew_model_call_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' OR TG_TABLE_NAME = 'model_call_receipts' THEN
        RAISE EXCEPTION 'model call history is append only' USING ERRCODE = '23514';
    END IF;
    IF TG_TABLE_NAME = 'model_calls' THEN
        IF (NEW.id, NEW.tenant_id, NEW.operation_id, NEW.call_key, NEW.request_hash,
            NEW.request_body, NEW.budget_reservation_id, NEW.deadline, NEW.created_at,
            NEW.model_policy_id, NEW.model_policy_version)
           IS DISTINCT FROM
           (OLD.id, OLD.tenant_id, OLD.operation_id, OLD.call_key, OLD.request_hash,
            OLD.request_body, OLD.budget_reservation_id, OLD.deadline, OLD.created_at,
            OLD.model_policy_id, OLD.model_policy_version)
           OR NEW.fence < OLD.fence OR NEW.attempt_count < OLD.attempt_count
           OR NEW.revision <> OLD.revision + 1
           OR (OLD.state IN ('sending','unknown') AND NEW.state IN ('registered','claimed')) THEN
            RAISE EXCEPTION 'model request or attempt identity changed' USING ERRCODE = '23514';
        END IF;
    ELSIF TG_TABLE_NAME = 'model_call_attempts' THEN
        IF (NEW.tenant_id, NEW.call_id, NEW.number, NEW.fence, NEW.token,
            NEW.owner_principal_id, NEW.lease_until, NEW.target_key)
           IS DISTINCT FROM
           (OLD.tenant_id, OLD.call_id, OLD.number, OLD.fence, OLD.token,
            OLD.owner_principal_id, OLD.lease_until, OLD.target_key)
           OR (OLD.sent_at IS NOT NULL AND NEW.sent_at IS DISTINCT FROM OLD.sent_at)
           OR (OLD.state = 'received' AND NEW.state <> 'received')
           OR (OLD.state = 'unknown' AND NEW.state = 'sending')
           OR (OLD.state IN ('sending','unknown','received') AND
               NEW.state NOT IN ('sending','unknown','received')) THEN
            RAISE EXCEPTION 'model attempt cannot be rebound or made unsent'
                USING ERRCODE = '23514';
        END IF;
    END IF;
    RETURN NEW;
END $$;

CREATE FUNCTION gridcrew_model_call_graph() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM model_calls c
        JOIN activity_operations o ON o.tenant_id = c.tenant_id AND o.operation_id = c.operation_id
        JOIN model_budget_reservations b ON b.tenant_id = c.tenant_id
            AND b.id = c.budget_reservation_id
        WHERE o.operation_type <> 'model_call' OR o.target_type <> 'employee_release'
           OR o.request_hash <> c.request_hash OR b.operation_id <> c.operation_id
           OR b.request_hash <> c.request_hash
           OR (c.request_body->>'call_key') IS DISTINCT FROM c.call_key
           OR (c.request_body->>'request_hash') IS DISTINCT FROM c.request_hash
           OR (c.request_body->>'budget_reservation_id')::uuid <> b.id
           OR (c.request_body->'context'->>'owner_id')::uuid <> o.task_id
           OR (c.request_body->'context'->'scope'->>'tenant_id')::uuid <> c.tenant_id
           OR (c.request_body->'policy'->>'object_id')::uuid <> c.model_policy_id
           OR (c.request_body->'policy'->>'version')::integer <> c.model_policy_version
           OR c.attempt_count <> (
                SELECT count(*) FROM model_call_attempts a
                WHERE a.tenant_id = c.tenant_id AND a.call_id = c.id)
    ) OR EXISTS (
        SELECT 1 FROM model_call_attempts a JOIN model_calls c
            ON c.tenant_id = a.tenant_id AND c.id = a.call_id
        WHERE a.fence > c.fence
           OR (a.state IN ('sending','unknown','received') AND a.sent_at IS NULL)
           OR (a.state = 'abandoned_unsent' AND a.sent_at IS NOT NULL)
    ) THEN
        RAISE EXCEPTION 'model call request, budget or attempt graph differs'
            USING ERRCODE = '23514';
    END IF;
    RETURN NULL;
END $$;

DO $$ DECLARE t text; BEGIN
    FOREACH t IN ARRAY ARRAY['model_calls','model_call_attempts','model_call_receipts'] LOOP
        EXECUTE format('CREATE TRIGGER %I BEFORE UPDATE OR DELETE ON %I FOR EACH ROW '
            'EXECUTE FUNCTION gridcrew_model_call_guard()', 'trg_' || t || '_guard', t);
        EXECUTE format('CREATE CONSTRAINT TRIGGER %I AFTER INSERT OR UPDATE OR DELETE ON %I '
            'DEFERRABLE INITIALLY DEFERRED FOR EACH ROW '
            'EXECUTE FUNCTION gridcrew_model_call_graph()', 'trg_' || t || '_graph', t);
    END LOOP;
END $$;
"""
