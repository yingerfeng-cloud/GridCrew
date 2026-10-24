"""Original diagnostic graph counterexamples; no database or provider proof."""

from datetime import timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
from gridcrew_contracts.model_budget_enrollment import FUNDING_PROFILE
from gridcrew_contracts.model_calibration import CALIBRATION_OPERATION, calibration_identity
from gridcrew_persistence.calibration_funding_facts import original_calibration_hold
from gridcrew_persistence.model_budget_models import ModelBudgetReservation, ModelBudgetTaskBinding
from gridcrew_persistence.model_calibration_models import ModelCalibrationRun, ModelCalibrationTask
from gridcrew_persistence.models import ActivityOperation, Task

from tests.fixtures.m3_calibration import plan


def original_graph() -> tuple[Any, ...]:
    # Financial history stays readable after expiry; this grants no sending authority.
    initial = plan()
    p = initial.model_copy(
        update={
            "created_at": initial.created_at - timedelta(days=2),
            "expires_at": initial.expires_at - timedelta(days=2),
        }
    )
    entry = p.tasks[0]
    operation_id = calibration_identity(p.run_id, f"budget/{entry.task_id}")
    return (
        p.tenant_id,
        ModelBudgetReservation(
            tenant_id=p.tenant_id,
            operation_id=operation_id,
            request_hash=p.checksum,
            amount=Decimal("1"),
            state="pending",
        ),
        ActivityOperation(
            tenant_id=p.tenant_id,
            operation_id=operation_id,
            task_id=entry.task_id,
            operation_type=CALIBRATION_OPERATION,
            target_type="task",
            target_id=entry.task_id,
            request_hash=p.checksum,
        ),
        Task(
            id=entry.task_id,
            tenant_id=p.tenant_id,
            organization_id=p.organization_id,
            workspace_id=p.workspace_id,
            employee_release_id=entry.employee_release_id,
            requester_principal_id=p.requester_principal_id,
            owner_principal_id=p.requester_principal_id,
            input_digest=p.checksum,
            input_manifest={
                "profile": p.profile,
                "plan_checksum": p.checksum,
                "run_id": str(p.run_id),
                "target_key": entry.target.target_key,
            },
        ),
        ModelCalibrationTask(
            tenant_id=p.tenant_id,
            run_id=p.run_id,
            task_id=entry.task_id,
            target_key=entry.target.target_key,
        ),
        ModelCalibrationRun(
            tenant_id=p.tenant_id,
            run_id=p.run_id,
            checksum=p.checksum,
            document=p.model_dump(mode="json"),
        ),
        ModelBudgetTaskBinding(
            tenant_id=p.tenant_id,
            task_id=entry.task_id,
            profile_key=FUNDING_PROFILE,
            round_account_id=calibration_identity(p.run_id, "round"),
        ),
    )


def test_expired_original_hold_keeps_its_purpose_without_becoming_settled() -> None:
    graph = original_graph()
    assert original_calibration_hold(*graph)
    assert graph[1].state == "pending" and graph[1].amount == Decimal("1")


@pytest.mark.parametrize(
    "index,field,value",
    [
        (1, "tenant_id", uuid4()),
        (1, "operation_id", uuid4()),
        (1, "request_hash", "0" * 64),
        (1, "amount", Decimal("0.5")),
        (1, "state", "settled"),
        (2, "operation_type", "model_call"),
        (2, "target_id", uuid4()),
        (3, "workspace_id", uuid4()),
        (3, "employee_release_id", uuid4()),
        (3, "owner_principal_id", uuid4()),
        (3, "input_manifest", {}),
        (4, "target_key", "foreign-target"),
        (5, "document", {}),
        (5, "checksum", "0" * 64),
        (6, "round_account_id", uuid4()),
        (6, "profile_key", "foreign-profile"),
    ],
)
def test_partial_or_misbound_calibration_label_cannot_qualify(
    index: int, field: str, value: Any
) -> None:
    graph = original_graph()
    setattr(graph[index], field, value)
    assert not original_calibration_hold(*graph)


@pytest.mark.parametrize("index", [3, 4, 5, 6])
def test_missing_original_graph_cannot_qualify(index: int) -> None:
    graph = list(original_graph())
    graph[index] = None
    assert not original_calibration_hold(*graph)
