"""Frozen M3 model budget facts; no provider or Task lifecycle wiring."""

from typing import Any

from alembic import context, op

revision = "0023_m3_model_budget"
down_revision = "0022_m3_position_blueprints"
branch_labels = None
depends_on = None

DDL = """

CREATE TABLE model_budget_pools (
	profile_key VARCHAR(64) NOT NULL,
	tenant_id UUID NOT NULL,
	created_by UUID NOT NULL,
	PRIMARY KEY (profile_key),
    CONSTRAINT uq_model_budget_pool_tenant UNIQUE (tenant_id, profile_key),
    CONSTRAINT fk_model_budget_pool_creator FOREIGN KEY(tenant_id, created_by)
        REFERENCES tenant_memberships (tenant_id, principal_id),
	CONSTRAINT ck_model_budget_profile CHECK (profile_key = 'm3-acceptance-v1'),
	FOREIGN KEY(tenant_id) REFERENCES tenants (id),
	FOREIGN KEY(created_by) REFERENCES principals (id)
)

;

CREATE TABLE model_budget_accounts (
	id UUID NOT NULL,
	tenant_id UUID NOT NULL,
	profile_key VARCHAR(64) NOT NULL,
	kind VARCHAR(16) NOT NULL,
	bucket_key VARCHAR(128) NOT NULL,
	limit_amount NUMERIC(38, 8) NOT NULL,
	held_amount NUMERIC(38, 8) NOT NULL,
	settled_amount NUMERIC(38, 8) NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_model_budget_account_tenant UNIQUE (tenant_id, id),
	CONSTRAINT uq_model_budget_bucket UNIQUE (profile_key, kind, bucket_key),
        CONSTRAINT fk_model_budget_account_pool FOREIGN KEY(tenant_id, profile_key) REFERENCES
model_budget_pools (tenant_id, profile_key),
	CONSTRAINT ck_model_budget_kind CHECK (kind IN ('total','daily','round','task')),
	CONSTRAINT ck_model_budget_total_bucket CHECK (kind <> 'total' OR bucket_key = 'total'),
        CONSTRAINT ck_model_budget_amounts CHECK (limit_amount > 0 AND held_amount >= 0 AND
settled_amount >= 0),
        CONSTRAINT ck_model_budget_ceiling CHECK (limit_amount <= CASE kind WHEN 'total' THEN
500 WHEN 'daily' THEN 100 WHEN 'round' THEN 30 WHEN 'task' THEN 1 END)
)

;

CREATE TABLE model_budget_reservations (
	id UUID NOT NULL,
	tenant_id UUID NOT NULL,
	operation_id UUID NOT NULL,
	request_hash VARCHAR(64) NOT NULL,
	amount NUMERIC(38, 8) NOT NULL,
	revision INTEGER NOT NULL,
	state VARCHAR(16) NOT NULL,
	sent_at TIMESTAMP WITH TIME ZONE,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_model_budget_reservation_tenant UNIQUE (tenant_id, id),
	CONSTRAINT uq_model_budget_operation UNIQUE (tenant_id, operation_id),
        CONSTRAINT fk_model_budget_operation FOREIGN KEY(tenant_id, operation_id) REFERENCES
activity_operations (tenant_id, operation_id),
	CONSTRAINT ck_model_budget_request_hash CHECK (request_hash ~ '^[0-9a-f]{64}$'),
	CONSTRAINT ck_model_budget_reservation_amount CHECK (amount > 0 AND amount <= 1),
	CONSTRAINT ck_model_budget_reservation_revision CHECK (revision >= 1),
        CONSTRAINT ck_model_budget_reservation_state CHECK (state IN
('held','pending','settled','released')),
	CONSTRAINT ck_model_budget_release_unsent CHECK (state <> 'released' OR sent_at IS NULL),
	FOREIGN KEY(tenant_id) REFERENCES tenants (id)
)

;

CREATE TABLE model_budget_reservation_accounts (
	tenant_id UUID NOT NULL,
	reservation_id UUID NOT NULL,
	account_id UUID NOT NULL,
	PRIMARY KEY (tenant_id, reservation_id, account_id),
        CONSTRAINT fk_model_budget_reservation_link FOREIGN KEY(tenant_id, reservation_id)
REFERENCES model_budget_reservations (tenant_id, id),
        CONSTRAINT fk_model_budget_account_link FOREIGN KEY(tenant_id, account_id) REFERENCES
model_budget_accounts (tenant_id, id)
)

;

CREATE TABLE model_budget_settlements (
	id UUID NOT NULL,
	tenant_id UUID NOT NULL,
	reservation_id UUID NOT NULL,
	kind VARCHAR(24) NOT NULL,
	amount NUMERIC(38, 8) NOT NULL,
	proof_hash VARCHAR(64) NOT NULL,
	evidence_id UUID,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (id),
        CONSTRAINT fk_model_budget_settlement_reservation FOREIGN KEY(tenant_id,
reservation_id) REFERENCES model_budget_reservations (tenant_id, id),
        CONSTRAINT fk_model_budget_settlement_evidence FOREIGN KEY(tenant_id, evidence_id)
REFERENCES evidence (tenant_id, id),
	CONSTRAINT uq_model_budget_charge_proof UNIQUE (tenant_id, evidence_id),
	CONSTRAINT ck_model_budget_proof_hash CHECK (proof_hash ~ '^[0-9a-f]{64}$'),
        CONSTRAINT ck_model_budget_settlement_kind CHECK (kind IN
('primary','additional','unsent_release')),
	CONSTRAINT ck_model_budget_settlement_amount CHECK (amount >= 0),
        CONSTRAINT ck_model_budget_settlement_source CHECK ((kind = 'unsent_release' AND
evidence_id IS NULL AND amount = 0) OR (kind <> 'unsent_release' AND evidence_id IS NOT NULL)),
	FOREIGN KEY(tenant_id) REFERENCES tenants (id)
)

;
CREATE UNIQUE INDEX uq_model_budget_primary ON model_budget_settlements (tenant_id,
reservation_id) WHERE kind = 'primary';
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
        IF EXISTS (SELECT 1 FROM model_budget_pools) THEN
            RAISE EXCEPTION 'model budget history prevents downgrade' USING ERRCODE = '23514';
        END IF;
    END $$;
    DROP TABLE model_budget_settlements, model_budget_reservation_accounts,
        model_budget_reservations, model_budget_accounts, model_budget_pools;
    DROP TRIGGER trg_activity_budget_consistency ON activity_operations;
    DROP FUNCTION gridcrew_budget_consistency();
    DROP FUNCTION gridcrew_budget_immutable();
    """)


GUARDS = r"""
CREATE FUNCTION gridcrew_budget_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' OR TG_TABLE_NAME IN ('model_budget_pools', 'model_budget_settlements',
                                           'model_budget_reservation_accounts') THEN
        RAISE EXCEPTION 'budget identity and history are immutable' USING ERRCODE = '23514';
    END IF;
    IF TG_TABLE_NAME = 'model_budget_accounts' THEN
        IF (NEW.id, NEW.tenant_id, NEW.profile_key, NEW.kind, NEW.bucket_key, NEW.limit_amount)
           IS DISTINCT FROM
           (OLD.id, OLD.tenant_id, OLD.profile_key, OLD.kind, OLD.bucket_key, OLD.limit_amount) THEN
            RAISE EXCEPTION 'budget bucket cannot be reset or moved' USING ERRCODE = '23514';
        END IF;
    ELSIF TG_TABLE_NAME = 'model_budget_reservations' THEN
        IF (NEW.id, NEW.tenant_id, NEW.operation_id, NEW.request_hash, NEW.amount, NEW.created_at)
           IS DISTINCT FROM
           (OLD.id, OLD.tenant_id, OLD.operation_id, OLD.request_hash, OLD.amount, OLD.created_at)
           OR (OLD.sent_at IS NOT NULL AND NEW.sent_at IS DISTINCT FROM OLD.sent_at)
           OR (OLD.state IN ('settled','released') AND NEW.state <> OLD.state)
           OR (OLD.state = 'pending' AND NEW.state NOT IN ('pending','settled'))
           OR NEW.revision <> OLD.revision + 1 THEN
            RAISE EXCEPTION 'budget reservation identity or monotone history differs'
                USING ERRCODE = '23514';
        END IF;
    END IF;
    RETURN NEW;
END $$;

CREATE FUNCTION gridcrew_budget_consistency() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM model_budget_reservations r
        JOIN activity_operations o ON o.tenant_id = r.tenant_id AND o.operation_id = r.operation_id
        JOIN tasks t ON t.tenant_id = o.tenant_id AND t.id = o.task_id
        WHERE o.target_id <> t.employee_release_id OR o.operation_type <> 'model_call'
           OR o.target_type <> 'employee_release'
           OR o.request_hash <> r.request_hash
    ) OR EXISTS (
        SELECT 1 FROM model_budget_reservations r
        LEFT JOIN model_budget_reservation_accounts l ON l.tenant_id = r.tenant_id
            AND l.reservation_id = r.id
        LEFT JOIN model_budget_accounts a ON a.tenant_id = l.tenant_id AND a.id = l.account_id
        GROUP BY r.id HAVING count(a.id) <> 4 OR count(DISTINCT a.kind) <> 4
    ) OR EXISTS (
        SELECT 1 FROM model_budget_accounts a WHERE
          a.held_amount <> COALESCE((
            SELECT sum(r.amount) FROM model_budget_reservation_accounts l
            JOIN model_budget_reservations r ON r.tenant_id = l.tenant_id
                AND r.id = l.reservation_id
            WHERE l.tenant_id = a.tenant_id AND l.account_id = a.id
                AND r.state IN ('held','pending')
          ), 0) OR
          a.settled_amount <> COALESCE((
            SELECT sum(s.amount) FROM model_budget_reservation_accounts l
            JOIN model_budget_settlements s ON s.tenant_id = l.tenant_id
                AND s.reservation_id = l.reservation_id
            WHERE l.tenant_id = a.tenant_id AND l.account_id = a.id
                AND s.kind IN ('primary','additional')
          ), 0)
    ) OR EXISTS (
        SELECT 1 FROM model_budget_settlements s
        JOIN model_budget_reservations r ON r.tenant_id = s.tenant_id
            AND r.id = s.reservation_id
        WHERE (s.kind = 'unsent_release' AND (r.state <> 'released' OR r.sent_at IS NOT NULL))
           OR (s.kind <> 'unsent_release' AND (r.state <> 'settled' OR r.sent_at IS NULL))
    ) OR EXISTS (
        SELECT 1 FROM model_budget_reservations r WHERE
          (r.state = 'settled' AND (r.sent_at IS NULL OR
             (SELECT count(*) FROM model_budget_settlements s
               WHERE s.tenant_id = r.tenant_id AND s.reservation_id = r.id
                 AND s.kind = 'primary') <> 1)) OR
          (r.state = 'released' AND
             (SELECT count(*) FROM model_budget_settlements s
               WHERE s.tenant_id = r.tenant_id AND s.reservation_id = r.id
                 AND s.kind = 'unsent_release') <> 1) OR
          (r.state IN ('held','pending') AND EXISTS (
             SELECT 1 FROM model_budget_settlements s
               WHERE s.tenant_id = r.tenant_id AND s.reservation_id = r.id)) OR
          (r.state = 'pending' AND r.sent_at IS NULL)
    ) THEN
        RAISE EXCEPTION 'budget graph, counters or receipt history differs'
            USING ERRCODE = '23514';
    END IF;
    RETURN NULL;
END $$;

DO $$ DECLARE t text; BEGIN
    FOREACH t IN ARRAY ARRAY['model_budget_pools', 'model_budget_accounts',
        'model_budget_reservations', 'model_budget_reservation_accounts',
        'model_budget_settlements'] LOOP
        EXECUTE format('CREATE TRIGGER %I BEFORE UPDATE OR DELETE ON %I '
            'FOR EACH ROW EXECUTE FUNCTION gridcrew_budget_immutable()',
            'trg_' || t || '_immutable', t);
        EXECUTE format('CREATE CONSTRAINT TRIGGER %I AFTER INSERT OR UPDATE OR DELETE ON %I '
            'DEFERRABLE INITIALLY DEFERRED FOR EACH ROW '
            'EXECUTE FUNCTION gridcrew_budget_consistency()', 'trg_' || t || '_consistency', t);
    END LOOP;
END $$;
CREATE CONSTRAINT TRIGGER trg_activity_budget_consistency
AFTER UPDATE ON activity_operations DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW EXECUTE FUNCTION gridcrew_budget_consistency();
"""
