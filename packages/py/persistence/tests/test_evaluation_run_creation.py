"""Real SQL writer logic with explicit transaction/IAM/blob doubles, not PG atomicity proof."""

from datetime import timedelta
from decimal import Decimal
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application import (
    AuthorizationDenied,
    IdempotencyConflict,
    InvalidMutation,
    ResourceNotFound,
)
from gridcrew_application.dispatch import EVALUATION_DISPATCH_POLICY, EvaluationDispatchPolicy
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.evaluation_runtime_bindings import (
    S09_RUNTIME_BINDING_CASES,
    runtime_binding_pin,
)
from gridcrew_contracts.evaluation_runs import EvaluationRunReceipt, StartEvaluationRun
from gridcrew_contracts.task_agent_inputs import TaskAgentInputManifest
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.evaluation_run_models import (
    EvaluationCaseTask,
    EvaluationRound,
    EvaluationRun,
)
from gridcrew_persistence.model_budget_models import (
    ModelBudgetAccount,
    ModelBudgetPool,
    ModelBudgetTaskBinding,
)
from gridcrew_persistence.models import AuditEvent, OutboxEvent, Task, TemporalDispatchRecord
from pydantic import ValidationError

from tests.fixtures.m3_evaluation_run_store import EvaluationRunSqlFixture


async def test_registered_dataset_is_bound_to_each_actual_request_after_service_startup() -> None:
    from types import SimpleNamespace

    from gridcrew_application.evaluation_privacy_operations import (
        OwnedM1OperationCapture,
        install_m1_capture,
    )

    seen: list[tuple[str, Any, bytes]] = []
    exchange = str(uuid4())
    capture = OwnedM1OperationCapture(
        SimpleNamespace(emit=lambda k, p, raw: seen.append((k, p, raw))),
        cast(Any, SimpleNamespace(current=lambda: None)),
        http_exchange=lambda: exchange,
    )
    with install_m1_capture(capture):
        f = EvaluationRunSqlFixture()
    first = await f.writer.create(f.subject, f.request_run, "source-test")
    exchange = str(uuid4())
    replayed = await f.writer.create(f.subject, f.request_run, "source-test")
    assert first == replayed
    assert len(seen) == 2 and seen[0][1]["http_exchange_id"] != seen[1][1]["http_exchange_id"]
    for kind, meta, raw in seen:
        assert kind == "evaluation_registration_dataset"
        assert meta["evaluation_run_id"] == str(first.run_id) and meta["task_id"] is None
        assert raw == f.dataset.snapshot.model_dump_json().encode()


async def test_selected_profile_freezes_180_task_manifests_and_replays_exact_request() -> None:
    f = EvaluationRunSqlFixture()
    request = f.request_run.model_copy(update={"runtime_bindings": runtime_binding_pin()})
    first = await f.writer.create(f.subject, request, "runtime-profile")
    assert first == await f.writer.create(f.subject, request, "runtime-profile")
    assert len(f.rows[EvaluationRun]) == 1 and len(f.rows[Task]) == 180
    assert f.rows[EvaluationRun][0].snapshot[
        "runtime_bindings"
    ] == runtime_binding_pin().model_dump(mode="json")
    by_id = {task.id: task for task in f.rows[Task]}
    for assignment in f.rows[EvaluationCaseTask]:
        task = by_id[assignment.task_id]
        manifest = TaskAgentInputManifest.model_validate(task.input_manifest)
        if assignment.case_id in S09_RUNTIME_BINDING_CASES:
            assert manifest.require_approval and len(manifest.sources) == 1
        assert task.input_digest == assignment.input_digest == payload_checksum(task.input_manifest)
    before = {model: len(rows) for model, rows in f.rows.items()}
    with pytest.raises(IdempotencyConflict):
        await f.writer.create(f.subject, f.request_run, "runtime-profile")
    assert {model: len(rows) for model, rows in f.rows.items()} == before


@pytest.mark.parametrize("flush", [1, 4, 6])
async def test_selected_profile_storage_failure_rolls_back_every_assignment_and_budget(
    flush: int,
) -> None:
    f = EvaluationRunSqlFixture()
    request = f.request_run.model_copy(update={"runtime_bindings": runtime_binding_pin()})
    f.fail_at_flush = flush
    with pytest.raises(RuntimeError, match="synthetic transaction"):
        await f.writer.create(f.subject, request, "runtime-rollback")
    assert all(
        not f.rows.get(model)
        for model in (
            EvaluationRun,
            EvaluationRound,
            Task,
            ModelBudgetAccount,
            ModelBudgetTaskBinding,
            TemporalDispatchRecord,
            EvaluationCaseTask,
            AuditEvent,
            OutboxEvent,
        )
    )


async def test_three_rounds_create_180_actual_task_rows_with_original_inputs_and_dispatches() -> (
    None
):
    f = EvaluationRunSqlFixture()
    receipt = await f.writer.create(f.subject, f.request_run, "start-one")
    assert len(receipt.tasks) == 180 and len(f.rows[Task]) == 180
    assert len(f.rows[EvaluationRun]) == 1 and len(f.rows[EvaluationRound]) == 3
    assert len(f.rows[ModelBudgetAccount]) == 3 and len(f.rows[ModelBudgetTaskBinding]) == 180
    assert all(
        (a.limit_amount, a.held_amount, a.settled_amount) == (Decimal(30), Decimal(0), Decimal(0))
        for a in f.rows[ModelBudgetAccount]
    )
    assert all(a.kind == "round" for a in f.rows[ModelBudgetAccount])
    specs = {c.case_id: c for c in evaluation_preset().cases}
    task_by_id = {t.id: t for t in f.rows[Task]}
    for assignment in f.rows[EvaluationCaseTask]:
        t = task_by_id[assignment.task_id]
        manifest = TaskAgentInputManifest.model_validate(t.input_manifest)
        assert t.goal == specs[assignment.case_id].goal
        assert t.input_digest == payload_checksum(t.input_manifest) == assignment.input_digest
        assert (
            manifest.purpose == "evaluation"
            and manifest.execution_principal_id == f.history.receipt.evaluation_principal_id
        )
        assert manifest.evaluation_context_id == f.history.receipt.evaluation_context_id
    assert sum(t.risk_level == "high" for t in f.rows[Task]) == 9
    dispatches = [d for d in f.rows[TemporalDispatchRecord] if d.kind == "start"]
    assert len(dispatches) == 180 and len({d.command_id for d in dispatches}) == 180
    native = [d for d in f.rows[TemporalDispatchRecord] if d.kind == "evaluation"]
    assert len(native) == 1 and native[0].target_id == receipt.run_id
    assert native[0].payload["reference"]["run_checksum"] == receipt.checksum
    for dispatch in dispatches:
        t = task_by_id[dispatch.target_id]
        assert dispatch.payload["input_digest"] == t.input_digest
        assert dispatch.payload["release_id"] == str(t.employee_release_id)
        assert dispatch.status == "pending" and dispatch.attempt_count == 0
        assert dispatch.payload["workflow_type"] == "DigitalEmployeeTaskWorkflow"
        assert dispatch.expires_at - receipt.created_at == timedelta(hours=12)
        assert (
            dispatch.payload["evaluation_dispatch_policy"] == EVALUATION_DISPATCH_POLICY.document()
        )
    assert len(f.rows[AuditEvent]) == len(f.rows[OutboxEvent]) == 1


@pytest.mark.parametrize(
    "changed",
    [
        {"maximum_in_flight": 3},
        {"maximum_in_flight": True},
        {"start_window_seconds": 3600},
        {"profile": "unreviewed"},
    ],
)
def test_fixed_dispatch_policy_cannot_be_widened_or_relabelled(changed: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        EvaluationDispatchPolicy(**changed)


async def test_existing_request_keeps_original_start_expiry_and_payload_on_replay() -> None:
    """An explicitly legacy row double cannot be rewritten by a new creation policy."""
    f = EvaluationRunSqlFixture()
    original = await f.writer.create(f.subject, f.request_run, "preserved-window")
    records = [row for row in f.rows[TemporalDispatchRecord] if row.kind == "start"]
    for row in records:
        row.expires_at = original.created_at + timedelta(hours=1)
        row.payload = {k: v for k, v in row.payload.items() if k != "evaluation_dispatch_policy"}
    before = [(r.id, r.expires_at, dict(r.payload)) for r in records]
    assert await f.writer.create(f.subject, f.request_run, "preserved-window") == original
    assert [(r.id, r.expires_at, dict(r.payload)) for r in records] == before


async def test_same_request_reuses_all_original_tasks_and_budget_accounts() -> None:
    f = EvaluationRunSqlFixture()
    first = await f.writer.create(f.subject, f.request_run, "stable")
    second = await f.writer.create(f.subject, f.request_run, "stable")
    assert first == second
    assert len(f.rows[Task]) == 180 and len(f.rows[ModelBudgetAccount]) == 3
    assert len(f.rows[AuditEvent]) == len(f.rows[OutboxEvent]) == 1


@pytest.mark.parametrize("change", ["missing", "duplicate_task", "duplicate_case"])
async def test_creation_receipt_cannot_claim_an_incomplete_round_or_repeated_task(
    change: str,
) -> None:
    f = EvaluationRunSqlFixture()
    receipt = await f.writer.create(f.subject, f.request_run, "contract")
    body = receipt.model_dump(mode="json")
    if change == "missing":
        body["tasks"].pop()
    elif change == "duplicate_task":
        body["tasks"][1]["task_id"] = body["tasks"][0]["task_id"]
    else:
        body["tasks"][1]["case_id"] = body["tasks"][0]["case_id"]
    with pytest.raises(ValidationError):
        EvaluationRunReceipt.model_validate(body)


def test_caller_cannot_claim_success_change_round_count_or_supply_execution_identity() -> None:
    f = EvaluationRunSqlFixture()
    for name in ("passed", "complete_rounds", "tasks", "execution_principal_id", "ready"):
        with pytest.raises(ValidationError):
            StartEvaluationRun.model_validate({**f.request_run.model_dump(mode="json"), name: True})


@pytest.mark.parametrize("flush", [1, 2, 3, 4, 5, 6])
async def test_transaction_failure_never_leaves_partial_tasks_or_funding_assignments(
    flush: int,
) -> None:
    f = EvaluationRunSqlFixture()
    f.fail_at_flush = flush
    with pytest.raises(RuntimeError, match="synthetic transaction"):
        await f.writer.create(f.subject, f.request_run, "fail")
    assert all(
        not f.rows.get(cls)
        for cls in (
            EvaluationRun,
            EvaluationRound,
            Task,
            ModelBudgetAccount,
            ModelBudgetTaskBinding,
            TemporalDispatchRecord,
            EvaluationCaseTask,
            AuditEvent,
            OutboxEvent,
        )
    )


@pytest.mark.parametrize("change", ["permission", "release", "owner", "pool"])
async def test_bad_current_creation_facts_write_no_tasks_or_budget_accounts(change: str) -> None:
    f = EvaluationRunSqlFixture()
    if change == "permission":
        f.denied_actions.add("evaluation:run")
    elif change == "release":
        f.release_row.status = "revoked"
    elif change == "owner":
        from uuid import uuid4

        f.employee_row.owner_principal_id = uuid4()
    else:
        f.rows[ModelBudgetPool] = []
    with pytest.raises((AuthorizationDenied, InvalidMutation, ResourceNotFound)):
        await f.writer.create(f.subject, f.request_run, "denied")
    assert not f.rows.get(Task) and not f.rows.get(ModelBudgetAccount)
