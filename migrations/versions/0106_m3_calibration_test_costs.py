"""Admit supplementary known diagnostic calculations without rewriting original sources."""

from importlib import import_module

revision = "0106_m3_calibration_test_costs"
down_revision = "0105_m3_bound_input_suite"
branch_labels = None
depends_on = None

PREVIOUS = import_module("migrations.versions.0054_m3_test_cost_basis")
HELPER = import_module("migrations.versions.0062_m3_estimated_decision_graph")
FUNCTION = "gridcrew_budget_consistency"
OLD = """AND o.operation_type = 'model_call' AND o.target_type = 'employee_release'
                AND o.external_receipt->>'profile' = 'gridcrew.model.preparation.v2'"""
NEW = """AND ((o.operation_type = 'model_call' AND o.target_type = 'employee_release'
                AND o.external_receipt->>'profile' = 'gridcrew.model.preparation.v2') OR (
                o.operation_type='model_calibration' AND o.target_type='task'
                AND o.target_id=o.task_id AND r.amount=1 AND EXISTS (
                  SELECT 1 FROM model_budget_settlements cs
                  JOIN evidence e ON e.tenant_id=cs.tenant_id AND e.id=cs.evidence_id
                  JOIN model_calibration_tasks ct ON ct.tenant_id=o.tenant_id
                    AND ct.task_id=o.task_id
                  JOIN model_calibration_runs cp ON cp.tenant_id=ct.tenant_id
                    AND cp.run_id=ct.run_id
                  JOIN model_calibration_stops stop ON stop.tenant_id=cp.tenant_id
                    AND stop.run_id=cp.run_id AND stop.reason='framing_unverified'
                  JOIN model_calibration_sends send ON send.tenant_id=ct.tenant_id
                    AND send.run_id=ct.run_id AND send.task_id=ct.task_id AND send.number=1
                  JOIN model_calibration_receipts receipt ON receipt.tenant_id=send.tenant_id
                    AND receipt.call_id=send.call_id
                  WHERE cs.tenant_id=r.tenant_id AND cs.reservation_id=r.id
                    AND cs.kind='test_calculation'
                    AND e.source_kind='model_calibration_test_cost_v1'
                    AND e.source='gridcrew.model.calibration.test-cost.v1'
                    AND e.verification_status='verified' AND e.schema_version=1
                    AND e.checksum=cs.proof_hash
                    AND encode(sha256(convert_to(gridcrew_m3_canonical_json(
                        e.verification_details),'UTF8')),'hex')=e.checksum
                    AND e.verification_details->>'profile'=
                        'gridcrew.model.calibration.test-cost.v1'
                    AND e.verification_details->>'plan_checksum'=cp.checksum
                    AND cp.checksum=r.request_hash
                    AND e.verification_details->>'reservation_id'=r.id::text
                    AND e.verification_details->>'operation_id'=o.operation_id::text
                    AND e.verification_details->>'task_id'=o.task_id::text
                    AND e.verification_details->>'run_id'=ct.run_id::text
                    AND e.verification_details->>'call_id'=send.call_id::text
                    AND e.verification_details->>'output_evidence_id'=
                        receipt.output_evidence_id::text
                    AND e.verification_details->>'input_evidence_id'=send.input_evidence_id::text
                    AND e.verification_details->>'sending_fence'=
                        'original_immutable_calibration_stop'
                    AND e.verification_details->>'stop_reason'='framing_unverified'
                    AND e.verification_details->>'metering_status'='unverified'
                    AND e.verification_details->>'actual_cost_status'='unknown'
                    AND (e.verification_details->>'calculated_amount_cny')::numeric=cs.amount
                    AND receipt.document->>'stop_reason'='framing_unverified'
                    AND jsonb_typeof(receipt.document#>'{usage,input_tokens}')='number'
                    AND jsonb_typeof(receipt.document#>'{usage,output_tokens}')='number'
                    AND (SELECT count(*) FROM model_calibration_sends all_sends
                      WHERE all_sends.tenant_id=ct.tenant_id
                        AND all_sends.run_id=ct.run_id)=1
                )
            ))"""


def original_body() -> str:
    sql = str(PREVIOUS.UPGRADE)
    body = (
        sql.split("CREATE OR REPLACE FUNCTION gridcrew_budget_consistency()", 1)[1]
        .split("AS $$", 1)[1]
        .split("$$;", 1)[0]
    )
    if body.count(OLD) != 1:
        raise ValueError("Unexpected original complete budget guard")
    return body


def updated_body() -> str:
    return original_body().replace(OLD, NEW, 1)


DOWNGRADE_GUARD = """
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM evidence WHERE source_kind='model_calibration_test_cost_v1') THEN
        RAISE EXCEPTION 'diagnostic test calculation history prevents downgrade'
            USING ERRCODE='23514';
    END IF;
END $$;
"""


def upgrade() -> None:
    HELPER._execute(HELPER.replacement_sql(FUNCTION, original_body(), updated_body()))


def downgrade() -> None:
    HELPER._execute(DOWNGRADE_GUARD)
    HELPER._execute(HELPER.replacement_sql(FUNCTION, updated_body(), original_body()))
