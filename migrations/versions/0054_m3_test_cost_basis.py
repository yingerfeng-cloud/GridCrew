"""Prepare the same-ledger test basis; original bills and calibration holds are preserved."""

from typing import Any

from alembic import context, op

revision = "0054_m3_test_cost_basis"
down_revision = "0053_m3_calibration_budget"
branch_labels = None
depends_on = None

UPGRADE = r"""
ALTER TABLE model_budget_settlements DROP CONSTRAINT ck_model_budget_settlement_kind;
ALTER TABLE model_budget_settlements ADD CONSTRAINT ck_model_budget_settlement_kind
    CHECK (kind IN ('primary','additional','unsent_release','test_calculation'));
CREATE UNIQUE INDEX uq_model_budget_test_calculation
    ON model_budget_settlements (tenant_id, reservation_id) WHERE kind = 'test_calculation';

CREATE OR REPLACE FUNCTION gridcrew_budget_consistency() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM model_budget_reservations r
        JOIN activity_operations o ON o.tenant_id = r.tenant_id AND o.operation_id = r.operation_id
        JOIN tasks t ON t.tenant_id = o.tenant_id AND t.id = o.task_id
        WHERE NOT (
            (o.operation_type = 'model_call' AND o.target_type = 'employee_release'
             AND o.target_id = t.employee_release_id)
            OR (o.operation_type = 'model_calibration' AND o.target_type = 'task'
                AND o.target_id = t.id AND r.amount = 1 AND EXISTS (
                SELECT 1 FROM model_calibration_tasks ct
                JOIN model_calibration_runs cp ON cp.tenant_id = ct.tenant_id
                    AND cp.run_id = ct.run_id
                JOIN model_budget_task_bindings cb ON cb.tenant_id = ct.tenant_id
                    AND cb.task_id = ct.task_id
                JOIN model_budget_accounts ca ON ca.tenant_id = cb.tenant_id
                    AND ca.id = cb.round_account_id
                JOIN model_budget_reservation_accounts cl ON cl.tenant_id = ca.tenant_id
                    AND cl.account_id = ca.id AND cl.reservation_id = r.id
                WHERE ct.tenant_id = o.tenant_id AND ct.task_id = o.task_id
                  AND cp.checksum = o.request_hash AND t.input_digest = cp.checksum
                  AND t.input_manifest = jsonb_build_object(
                      'profile', 'gridcrew.model.calibration.plan.v1',
                      'plan_checksum', cp.checksum, 'run_id', ct.run_id::text,
                      'target_key', ct.target_key)
                  AND ca.profile_key = 'm3-acceptance-v1' AND ca.kind = 'round'
                  AND ca.bucket_key = 'calibration:' || ct.run_id::text
                  AND ca.limit_amount <= 2
            ))
        )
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
                AND (s.kind IN ('primary','additional') OR (
                    s.kind = 'test_calculation' AND NOT EXISTS (
                        SELECT 1 FROM model_budget_settlements p
                        WHERE p.tenant_id = s.tenant_id AND p.reservation_id = s.reservation_id
                          AND p.kind = 'primary'
                    )
                ))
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
                 AND s.kind IN ('primary','test_calculation')) < 1)) OR
          (EXISTS (SELECT 1 FROM model_budget_settlements s
              WHERE s.tenant_id = r.tenant_id AND s.reservation_id = r.id
                AND s.kind = 'additional') AND NOT EXISTS (
              SELECT 1 FROM model_budget_settlements p
              WHERE p.tenant_id = r.tenant_id AND p.reservation_id = r.id
                AND p.kind = 'primary')) OR
          (EXISTS (SELECT 1 FROM model_budget_settlements s
              WHERE s.tenant_id = r.tenant_id AND s.reservation_id = r.id
                AND s.kind = 'test_calculation') AND NOT EXISTS (
              SELECT 1 FROM activity_operations o
              WHERE o.tenant_id = r.tenant_id AND o.operation_id = r.operation_id
                AND o.operation_type = 'model_call' AND o.target_type = 'employee_release'
                AND o.external_receipt->>'profile' = 'gridcrew.model.preparation.v2')) OR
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
"""

DOWNGRADE = r"""
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM model_budget_settlements WHERE kind = 'test_calculation') THEN
        RAISE EXCEPTION 'test calculation history prevents downgrade' USING ERRCODE = '23514';
    END IF;
END $$;
DROP INDEX uq_model_budget_test_calculation;
ALTER TABLE model_budget_settlements DROP CONSTRAINT ck_model_budget_settlement_kind;
ALTER TABLE model_budget_settlements ADD CONSTRAINT ck_model_budget_settlement_kind
    CHECK (kind IN ('primary','additional','unsent_release'));

CREATE OR REPLACE FUNCTION gridcrew_budget_consistency() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM model_budget_reservations r
        JOIN activity_operations o ON o.tenant_id = r.tenant_id AND o.operation_id = r.operation_id
        JOIN tasks t ON t.tenant_id = o.tenant_id AND t.id = o.task_id
        WHERE NOT (
            (o.operation_type = 'model_call' AND o.target_type = 'employee_release'
             AND o.target_id = t.employee_release_id)
            OR (o.operation_type = 'model_calibration' AND o.target_type = 'task'
                AND o.target_id = t.id AND r.amount = 1 AND EXISTS (
                SELECT 1 FROM model_calibration_tasks ct
                JOIN model_calibration_runs cp ON cp.tenant_id = ct.tenant_id
                    AND cp.run_id = ct.run_id
                JOIN model_budget_task_bindings cb ON cb.tenant_id = ct.tenant_id
                    AND cb.task_id = ct.task_id
                JOIN model_budget_accounts ca ON ca.tenant_id = cb.tenant_id
                    AND ca.id = cb.round_account_id
                JOIN model_budget_reservation_accounts cl ON cl.tenant_id = ca.tenant_id
                    AND cl.account_id = ca.id AND cl.reservation_id = r.id
                WHERE ct.tenant_id = o.tenant_id AND ct.task_id = o.task_id
                  AND cp.checksum = o.request_hash AND t.input_digest = cp.checksum
                  AND t.input_manifest = jsonb_build_object(
                      'profile', 'gridcrew.model.calibration.plan.v1',
                      'plan_checksum', cp.checksum, 'run_id', ct.run_id::text,
                      'target_key', ct.target_key)
                  AND ca.profile_key = 'm3-acceptance-v1' AND ca.kind = 'round'
                  AND ca.bucket_key = 'calibration:' || ct.run_id::text
                  AND ca.limit_amount <= 2
            ))
        )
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
"""


def _execute(sql: str) -> None:
    if context.is_offline_mode():
        op.execute(sql)
    else:
        connection: Any = op.get_bind().connection
        connection.run_async(lambda conn: conn.execute(sql))


def upgrade() -> None:
    _execute(UPGRADE)


def downgrade() -> None:
    _execute(DOWNGRADE)
