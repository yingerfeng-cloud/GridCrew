"""Real source/collector/result algorithms; explicit SQL/IAM/native-case boundaries."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation, ResourceConflict
from gridcrew_application.evaluation_workflow import (
    EvaluationWorkflowDispatchService,
    EvaluationWorkflowStart,
)
from gridcrew_application.model_cost_collection import ClosedTaskTestCosts
from gridcrew_contracts.evaluation_workflow import EvaluationWorkflowReference
from gridcrew_persistence.evaluation_result_models import EvaluationCaseResult, EvaluationResult
from gridcrew_persistence.models import Principal, TemporalDispatchRecord

from tests.fixtures.m3_evaluation_workflow import WorkflowFixture


async def test_native_progress_waits_for_references_and_does_not_score_projection_success(
    tmp_path: Path,
) -> None:
    w = await WorkflowFixture.create(tmp_path)
    before = {k: len(v) for k, v in w.f.x.f.rows.items()}
    assert not (await w.service.observe(w.intent)).all_parents_closed
    assert {k: len(v) for k, v in w.f.x.f.rows.items()} == before
    w.native_references_ready()
    task_id = next(iter(w.f.x.cases))
    w.f.x.f.native_statuses[task_id] = "running"
    assert not (await w.service.observe(w.intent)).all_parents_closed
    w.f.x.f.native_statuses.pop(task_id)
    w.f.x.f.pending_activity = True
    assert not (await w.service.observe(w.intent)).all_parents_closed
    w.f.x.f.pending_activity = False
    assert (await w.service.observe(w.intent)).all_parents_closed
    assert not w.f.x.f.rows.get(EvaluationResult) and w.closing_port.calls == 0


@pytest.mark.parametrize(
    "action",
    ["evaluation:read", "evaluation:run", "evidence:create", "task:read", "execution:read"],
)
async def test_current_permission_revocation_cannot_be_hidden_as_waiting_or_success(
    tmp_path: Path, action: str
) -> None:
    w = await WorkflowFixture.create(tmp_path)
    w.f.x.f.denied_actions.add(action)
    with pytest.raises(AuthorizationDenied):
        await w.service.observe(w.intent)
    assert w.closing_port.calls == 0 and not w.f.x.f.rows.get(EvaluationResult)


async def test_changed_code_or_requester_or_production_prevents_source_collection(
    tmp_path: Path,
) -> None:
    w = await WorkflowFixture.create(tmp_path)
    with pytest.raises(AuthorizationDenied):
        await w.service.close(
            replace(w.intent, subject=replace(w.intent.subject, principal_id=uuid4()))
        )
    original_rules = w.service.authority.current_rules()
    changed_rules = original_rules.model_copy(update={"scoring_code_checksum": "0" * 64})
    assert changed_rules != original_rules
    w.service.authority.current_rules = lambda: changed_rules
    with pytest.raises(InvalidMutation, match="original Run and code"):
        await w.service.close(w.intent)
    w.service.authority.environment = "production"
    with pytest.raises(InvalidMutation, match="production"):
        await w.service.observe(w.intent)
    assert w.closing_port.calls == 0


async def test_closed_sources_result_and_response_loss_reuse_one_immutable_180_case_result(
    tmp_path: Path,
) -> None:
    w = await WorkflowFixture.create(tmp_path)
    closing = await w.service.close(w.intent)
    result = await w.service.save(w.intent, closing)
    assert result.publication_qualification == "not_issued"
    assert (
        len(w.f.x.f.rows[EvaluationResult]) == 1 and len(w.f.x.f.rows[EvaluationCaseResult]) == 180
    )
    before = {k: len(v) for k, v in w.f.x.f.rows.items()}
    assert await w.service.close(w.intent) == closing
    assert await w.service.save(w.intent, closing) == result
    assert {k: len(v) for k, v in w.f.x.f.rows.items()} == before
    assert w.f.x.f.rows[EvaluationResult][0].status == "unknown"
    with pytest.raises(InvalidMutation, match="different collection"):
        await w.service.save(
            w.intent, closing.model_copy(update={"journal_collection_id": uuid4()})
        )
    w.f.x.f.denied_actions.add("evaluation:run")
    with pytest.raises(AuthorizationDenied):
        await w.service.save(w.intent, closing)


async def test_intent_lease_is_disjoint_from_180_tasks_and_timeout_start_is_idempotent(
    tmp_path: Path,
) -> None:
    w = await WorkflowFixture.create(tmp_path)
    starter = AsyncMock()
    starter.start_or_find.side_effect = [TimeoutError(), EvaluationWorkflowStart(str(uuid4()))]
    service = EvaluationWorkflowDispatchService(w.intents, w.service.authority, starter)
    first = await service.run_once("dispatcher-one")
    assert (first.claimed, first.outcome_unknown) == (1, 1)
    row = next(r for r in w.f.x.f.rows[TemporalDispatchRecord] if r.kind == "evaluation")
    assert row.status == "outcome_unknown"
    row.available_at = datetime.now(UTC) - timedelta(seconds=1)
    second = await service.run_once("dispatcher-two")
    assert (second.claimed, second.acknowledged) == (1, 1)
    assert row.status == "acknowledged" and row.acknowledged_run_id
    assert all(
        r.status == "pending" and r.attempt_count == 0
        for r in w.f.x.f.rows[TemporalDispatchRecord]
        if r.kind == "start"
    )
    assert (await service.run_once("dispatcher-three")).claimed == 0
    assert (
        starter.start_or_find.await_args_list[0].args
        == starter.start_or_find.await_args_list[1].args
    )


@pytest.mark.parametrize("failure", ["payload", "inactive", "wrong_actor", "wrong_checksum"])
async def test_persisted_intent_rejects_tampering_without_starting_native(
    tmp_path: Path, failure: str
) -> None:
    w = await WorkflowFixture.create(tmp_path)
    row = next(r for r in w.f.x.f.rows[TemporalDispatchRecord] if r.kind == "evaluation")
    if failure == "payload":
        row.payload_hash = "f" * 64
    elif failure == "inactive":
        next(
            p for p in w.f.x.f.rows[Principal] if p.id == w.intent.subject.principal_id
        ).status = "disabled"
    elif failure == "wrong_actor":
        row.actor_id = uuid4()
    else:
        with pytest.raises(InvalidMutation):
            await w.intents.load(w.intent.reference.model_copy(update={"run_checksum": "f" * 64}))
        return
    with pytest.raises((AuthorizationDenied, InvalidMutation)):
        await w.intents.load(w.intent.reference)
    assert await w.intents.claim("owner", datetime.now(UTC), timedelta(seconds=60), 4) == ()
    assert row.status == "quarantined"


async def test_leases_recover_after_expiry_and_old_owner_cannot_acknowledge(tmp_path: Path) -> None:
    w = await WorkflowFixture.create(tmp_path)
    now = datetime.now(UTC)
    assert len(await w.intents.claim("one", now, timedelta(seconds=60), 4)) == 1
    assert await w.intents.claim("two", now, timedelta(seconds=60), 4) == ()
    assert (
        len(await w.intents.claim("two", now + timedelta(seconds=61), timedelta(seconds=60), 4))
        == 1
    )
    with pytest.raises(ResourceConflict):
        await w.intents.acknowledge(w.intent, "one", EvaluationWorkflowStart(str(uuid4())))


@pytest.mark.parametrize("failure", ["revoked", "expired"])
async def test_expired_or_revoked_start_never_calls_temporal(tmp_path: Path, failure: str) -> None:
    w = await WorkflowFixture.create(tmp_path)
    starter = AsyncMock()
    if failure == "revoked":
        w.f.x.f.denied_actions.add("evaluation:run")
    else:
        next(
            r for r in w.f.x.f.rows[TemporalDispatchRecord] if r.kind == "evaluation"
        ).expires_at = datetime.now(UTC) - timedelta(seconds=1)
    result = await EvaluationWorkflowDispatchService(
        w.intents, w.service.authority, starter
    ).run_once("owner")
    assert (result.claimed, result.rejected) == (1, 1)
    starter.start_or_find.assert_not_awaited()


def test_reference_forbids_client_scores_and_different_stable_command() -> None:
    from gridcrew_contracts.evaluation_workflow import evaluation_command_id

    r = {
        "tenant_id": str(uuid4()),
        "run_id": str(uuid4()),
        "run_checksum": "a" * 64,
        "command_id": str(uuid4()),
    }
    with pytest.raises(ValueError):
        EvaluationWorkflowReference.model_validate(r)
    r["command_id"] = str(evaluation_command_id(UUID(r["run_id"])))
    assert EvaluationWorkflowReference.model_validate(r)
    with pytest.raises(ValueError, match="Extra inputs"):
        EvaluationWorkflowReference.model_validate({**r, "scores": {"passed": True}})


@pytest.mark.parametrize("cost_state", ["projection_pending", "retained", "calculated"])
async def test_closed_parent_accounting_uses_existing_observe_activity_and_never_claims_a_score(
    tmp_path: Path, cost_state: str
) -> None:
    w = await WorkflowFixture.create(tmp_path)
    collect = AsyncMock(
        return_value=ClosedTaskTestCosts(
            cost_state != "projection_pending",
            calculated=int(cost_state == "calculated"),
            retained=int(cost_state == "retained"),
        )
    )
    w.service.closed_task_costs = SimpleNamespace(collect=collect)
    assert not (await w.service.observe(w.intent)).all_parents_closed
    collect.assert_not_awaited()
    w.native_references_ready()
    result = await w.service.observe(w.intent)
    assert result.all_parents_closed  # Accounting projection lag cannot reopen native parents.
    assert collect.await_count == 180
    assert not w.f.x.f.rows.get(EvaluationResult) and w.closing_port.calls == 0
