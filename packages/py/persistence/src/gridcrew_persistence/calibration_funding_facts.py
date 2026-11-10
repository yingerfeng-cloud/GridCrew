"""Validate original diagnostic holds for reads, without authorizing or releasing funds."""

from decimal import Decimal
from uuid import UUID

from gridcrew_application import InvalidMutation
from gridcrew_application.publication_funding import PublicationFundingUnavailable
from gridcrew_contracts.calibration_test_costs import (
    CALIBRATION_TEST_COST_KIND,
    CALIBRATION_TEST_COST_SOURCE,
    CalibrationTestCostDocument,
)
from gridcrew_contracts.model_budget_enrollment import FUNDING_PROFILE
from gridcrew_contracts.model_calibration import (
    CALIBRATION_OPERATION,
    CalibrationPlan,
    calibration_identity,
)
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.model_budget_models import (
    ModelBudgetReservation,
    ModelBudgetSettlement,
    ModelBudgetTaskBinding,
)
from gridcrew_persistence.model_calibration_models import ModelCalibrationRun, ModelCalibrationTask
from gridcrew_persistence.models import ActivityOperation, Evidence, Task


def original_calibration_hold(
    tenant: UUID,
    reservation: ModelBudgetReservation,
    operation: ActivityOperation,
    task: Task | None,
    binding: ModelCalibrationTask | None,
    original: ModelCalibrationRun | None,
    budget: ModelBudgetTaskBinding | None,
    *,
    allow_test_calculated: bool = False,
) -> bool:
    """Only the persisted original purpose qualifies; expiry is not a release receipt."""
    if task is None or binding is None or original is None or budget is None:
        return False
    try:
        plan = CalibrationPlan.model_validate(original.document)
    except (ValueError, TypeError, InvalidMutation):
        return False
    entry = next((value for value in plan.tasks if value.task_id == task.id), None)
    if entry is None:
        return False
    return (
        tenant
        == reservation.tenant_id
        == operation.tenant_id
        == task.tenant_id
        == binding.tenant_id
        == original.tenant_id
        == budget.tenant_id
        == plan.tenant_id
        and (original.run_id, original.checksum) == (plan.run_id, plan.checksum)
        and (binding.run_id, binding.task_id, binding.target_key)
        == (plan.run_id, task.id, entry.target.target_key)
        and (operation.operation_type, operation.target_type, operation.target_id)
        == (CALIBRATION_OPERATION, "task", task.id)
        and reservation.operation_id
        == operation.operation_id
        == calibration_identity(plan.run_id, f"budget/{task.id}")
        and operation.task_id == task.id
        and reservation.request_hash == operation.request_hash == plan.checksum
        and reservation.amount == Decimal(plan.task_hold_cny) == Decimal("1")
        and (
            reservation.state in {"held", "pending", "released"}
            or (allow_test_calculated is True and reservation.state == "settled")
        )
        and (
            task.organization_id,
            task.workspace_id,
            task.employee_release_id,
            task.requester_principal_id,
            task.owner_principal_id,
            task.input_digest,
        )
        == (
            plan.organization_id,
            plan.workspace_id,
            entry.employee_release_id,
            plan.requester_principal_id,
            plan.requester_principal_id,
            plan.checksum,
        )
        and task.input_manifest
        == {
            "profile": plan.profile,
            "plan_checksum": plan.checksum,
            "run_id": str(plan.run_id),
            "target_key": entry.target.target_key,
        }
        and (budget.task_id, budget.profile_key, budget.round_account_id)
        == (task.id, FUNDING_PROFILE, calibration_identity(plan.run_id, "round"))
    )


async def known_calibration_holds(session: AsyncSession, tenant: UUID) -> frozenset[UUID]:
    # Ordinary-only ledgers need no diagnostic joins. This also keeps the read
    # explicit: a bare operation label never asserts a valid diagnostic graph.
    candidates = (
        (
            await session.execute(
                select(ActivityOperation.operation_id)
                .select_from(ModelBudgetReservation)
                .join(
                    ActivityOperation,
                    and_(
                        ActivityOperation.tenant_id == ModelBudgetReservation.tenant_id,
                        ActivityOperation.operation_id == ModelBudgetReservation.operation_id,
                    ),
                )
                .where(
                    ModelBudgetReservation.tenant_id == tenant,
                    ActivityOperation.operation_type == CALIBRATION_OPERATION,
                )
                .limit(4097)
            )
        )
        .scalars()
        .all()
    )
    if len(candidates) > 4096:
        raise PublicationFundingUnavailable("Calibration funding source exceeds its bounded read")
    if not candidates:
        return frozenset()
    rows = (
        await session.execute(
            select(
                ModelBudgetReservation,
                ActivityOperation,
                Task,
                ModelCalibrationTask,
                ModelCalibrationRun,
                ModelBudgetTaskBinding,
            )
            .select_from(ModelBudgetReservation)
            .join(
                ActivityOperation,
                and_(
                    ActivityOperation.tenant_id == ModelBudgetReservation.tenant_id,
                    ActivityOperation.operation_id == ModelBudgetReservation.operation_id,
                ),
            )
            .outerjoin(
                Task,
                and_(
                    Task.tenant_id == ActivityOperation.tenant_id,
                    Task.id == ActivityOperation.task_id,
                ),
            )
            .outerjoin(
                ModelCalibrationTask,
                and_(
                    ModelCalibrationTask.tenant_id == ActivityOperation.tenant_id,
                    ModelCalibrationTask.task_id == ActivityOperation.task_id,
                ),
            )
            .outerjoin(
                ModelCalibrationRun,
                and_(
                    ModelCalibrationRun.tenant_id == ModelCalibrationTask.tenant_id,
                    ModelCalibrationRun.run_id == ModelCalibrationTask.run_id,
                ),
            )
            .outerjoin(
                ModelBudgetTaskBinding,
                and_(
                    ModelBudgetTaskBinding.tenant_id == ActivityOperation.tenant_id,
                    ModelBudgetTaskBinding.task_id == ActivityOperation.task_id,
                ),
            )
            .where(
                ModelBudgetReservation.tenant_id == tenant,
                ActivityOperation.operation_id.in_(candidates),
            )
            .limit(4097)
        )
    ).all()
    if len(rows) > 4096:
        raise PublicationFundingUnavailable("Calibration funding graph exceeds its bounded read")
    calculated: dict[UUID, CalibrationTestCostDocument] = {}
    if any(r.state == "settled" for r, *_ in rows):
        proofs = (
            await session.execute(
                select(ModelBudgetSettlement, Evidence)
                .join(
                    Evidence,
                    and_(
                        Evidence.tenant_id == ModelBudgetSettlement.tenant_id,
                        Evidence.id == ModelBudgetSettlement.evidence_id,
                    ),
                )
                .where(
                    ModelBudgetSettlement.tenant_id == tenant,
                    ModelBudgetSettlement.kind == "test_calculation",
                    Evidence.source_kind == CALIBRATION_TEST_COST_KIND,
                )
                .limit(4097)
            )
        ).all()
        if len(proofs) > 4096:
            raise PublicationFundingUnavailable(
                "Calibration calculation sources exceed bounded read"
            )
        for settlement, evidence in proofs:
            try:
                doc = CalibrationTestCostDocument.model_validate(evidence.verification_details)
            except ValueError:
                continue
            if (
                evidence.id == doc.evidence_id()
                and evidence.source == CALIBRATION_TEST_COST_SOURCE
                and evidence.verification_status == "verified"
                and evidence.schema_version == 1
                and evidence.checksum
                == settlement.proof_hash
                == payload_checksum(evidence.verification_details)
                and settlement.reservation_id == doc.reservation_id
                and settlement.amount == doc.calculated_amount_cny
                and doc.scope.tenant_id == tenant
            ):
                calculated[doc.reservation_id] = doc
    return frozenset(
        operation.operation_id
        for reservation, operation, task, binding, original, budget in rows
        if original_calibration_hold(
            tenant,
            reservation,
            operation,
            task,
            binding,
            original,
            budget,
            allow_test_calculated=(
                reservation.id in calculated
                and calculated[reservation.id].operation_id == operation.operation_id
                and calculated[reservation.id].task_id == operation.task_id
                and calculated[reservation.id].plan_checksum == reservation.request_hash
            ),
        )
    )
