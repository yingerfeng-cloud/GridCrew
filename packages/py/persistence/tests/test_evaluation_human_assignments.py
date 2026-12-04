"""Actual assignment/identity/Task code over explicit SQL/IAM/corpus doubles, not PG proof."""

from dataclasses import replace
from types import SimpleNamespace
from typing import cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import (
    AuthorizationDenied,
    AuthorizationService,
    IdempotencyConflict,
    InvalidMutation,
    ResourceNotFound,
    StartDispatch,
)
from gridcrew_application.evaluation_rules import evaluation_rules
from gridcrew_application.execution import ExecutionFactService
from gridcrew_contracts.evaluation_runs import EvaluationRunSnapshot, StartEvaluationRun
from gridcrew_contracts.task_agent_assignments import TaskAgentHumanAssignment
from gridcrew_contracts.task_agent_inputs import TaskAgentInputManifest
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.evaluation_case_inputs import SqlEvaluationActorReader
from gridcrew_persistence.evaluation_run_models import EvaluationCaseTask, EvaluationRun
from gridcrew_persistence.evaluation_task_start import (
    SqlEvaluationTaskStartQualification,
    assembled_task_start_source,
)
from gridcrew_persistence.model_budget_models import ModelBudgetAccount
from gridcrew_persistence.models import AuditEvent, OutboxEvent, Task, TemporalDispatchRecord
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_human_assignments import HumanAssignmentFixture, HumanAssignmentQueryFixture


async def test_actual_creation_pins_humans_in_run_all_tasks_dispatches_and_idempotent_receipt() -> (
    None
):
    f = HumanAssignmentFixture()
    first = await f.writer.create(f.subject, f.request_run, "assigned-run")
    again = await f.writer.create(f.subject, f.request_run, "assigned-run")
    assert first == again and len(f.rows[Task]) == 180
    snapshot = EvaluationRunSnapshot.model_validate(f.rows[EvaluationRun][0].snapshot)
    assert snapshot.human_approval == f.assignment
    for task in f.rows[Task]:
        manifest = TaskAgentInputManifest.model_validate(task.input_manifest)
        assert (manifest.approver_principal_id, manifest.escalation_principal_id) == (
            f.primary,
            f.escalation,
        )
        assert task.input_digest == payload_checksum(task.input_manifest)
    digests = {t.id: t.input_digest for t in f.rows[Task]}
    assert all(
        d.payload["input_digest"] == digests[d.target_id]
        for d in f.rows[TemporalDispatchRecord]
        if d.kind == "start"
    )
    assert len(f.rows[AuditEvent]) == len(f.rows[OutboxEvent]) == 1
    assert not any("approval_decide" in str(d.payload) for d in f.rows[TemporalDispatchRecord])


@pytest.mark.parametrize(
    "who",
    [
        "requester",
        "executor",
        "employee",
        "nonexistent",
        "service",
        "disabled",
        "membership",
        "primary_read",
        "primary_decide",
        "escalation_decide",
        "directory_read",
    ],
)
async def test_bad_human_assignment_writes_no_tasks_funding_or_dispatch(who: str) -> None:
    f = HumanAssignmentFixture()
    assignment = f.assignment.model_dump(mode="json")
    if who in {"requester", "executor", "employee", "nonexistent"}:
        identity = {
            "requester": f.subject.principal_id,
            "executor": f.history.receipt.evaluation_principal_id,
            "employee": f.history.receipt.snapshot.employee.principal_id,
            "nonexistent": uuid4(),
        }[who]
        assignment["approver_principal_id"] = str(identity)
        f.request_run = f.request_run.model_copy(
            update={"human_approval": TaskAgentHumanAssignment.model_validate(assignment)}
        )
    elif who in {"service", "disabled", "membership"}:
        person = f.people[f.primary]
        f.people[f.primary] = (
            replace(person, actor_type="service")
            if who == "service"
            else replace(person, status="disabled")
            if who == "disabled"
            else replace(person, membership_status="disabled")
        )
    elif who == "directory_read":
        f.denied_actions.add("identity:read")
    else:
        f.denied_human_actions.add(
            (
                f.escalation if who == "escalation_decide" else f.primary,
                "approval:read" if who == "primary_read" else "approval:decide",
            )
        )
    with pytest.raises((AuthorizationDenied, ResourceNotFound)):
        await f.writer.create(f.subject, f.request_run, "invalid-human")
    assert (
        not f.rows.get(Task)
        and not f.rows.get(ModelBudgetAccount)
        and not f.rows.get(TemporalDispatchRecord)
    )


async def test_replacing_humans_on_original_key_conflicts_without_overwriting_any_task() -> None:
    f = HumanAssignmentFixture()
    await f.writer.create(f.subject, f.request_run, "stable-assignment")
    original = [t.input_digest for t in f.rows[Task]]
    changed = TaskAgentHumanAssignment(approver_principal_id=f.escalation)
    with pytest.raises(IdempotencyConflict):
        await f.writer.create(
            f.subject,
            f.request_run.model_copy(update={"human_approval": changed}),
            "stable-assignment",
        )
    assert original == [t.input_digest for t in f.rows[Task]]


async def test_human_revoked_after_audit_outbox_flush_rolls_back_all_180_assignments() -> None:
    f = HumanAssignmentFixture()
    f.revoke_person_at_flush = 6
    with pytest.raises(AuthorizationDenied):
        await f.writer.create(f.subject, f.request_run, "revoke-before-commit")
    for kind in (
        Task,
        EvaluationRun,
        ModelBudgetAccount,
        TemporalDispatchRecord,
        AuditEvent,
        OutboxEvent,
    ):
        assert not f.rows.get(kind)


def test_nil_repeated_or_caller_claimed_approval_is_not_a_human_assignment() -> None:
    human = uuid4()
    for body in (
        {"approver_principal_id": UUID(int=0)},
        {"approver_principal_id": human, "escalation_principal_id": human},
        {"approver_principal_id": human, "approved": True},
    ):
        with pytest.raises(ValidationError):
            TaskAgentHumanAssignment.model_validate(body)


def test_omitted_assignment_preserves_legacy_request_and_snapshot_bytes() -> None:
    f = HumanAssignmentFixture()
    request = StartEvaluationRun.model_validate(
        {k: v for k, v in f.request_run.model_dump(mode="json").items() if k != "human_approval"}
    )
    assert "human_approval" not in request.model_dump(mode="json")


@pytest.mark.parametrize("change", ["none", "revoked", "disabled", "absent_validator", "manifest"])
async def test_actual_native_start_qualification_rechecks_original_humans(change: str) -> None:
    f = HumanAssignmentFixture()
    await f.writer.create(f.subject, f.request_run, "qualified-human-start")
    task, record = f.rows[Task][0], f.rows[TemporalDispatchRecord][0]
    dispatch = StartDispatch(
        id=record.id,
        tenant_id=task.tenant_id,
        task_id=task.id,
        command_id=record.command_id,
        actor_id=f.subject.principal_id,
        actor_type=ActorType.HUMAN,
        organization_id=task.organization_id,
        workspace_id=task.workspace_id,
        owner_principal_id=task.owner_principal_id,
        release_status="executable",
        release_source_kind="assembly",
        release_checksum=f.release_row.checksum,
        payload=record.payload,
        payload_hash=record.payload_hash,
        attempt_count=1,
        expires_at=record.expires_at,
    )
    qualifier = SqlEvaluationTaskStartQualification(
        cast(async_sessionmaker[AsyncSession], f),
        cast(AuthorizationService, f),
        cast(ExecutionFactService, SimpleNamespace(resolve_employee_release=f.resolve_release)),
        SqlEvaluationActorReader(cast(async_sessionmaker[AsyncSession], f)),
        None if change == "absent_validator" else f.human_validator,
        journal_admission=f.journals,
        current_rules=evaluation_rules,
    )
    if change == "revoked":
        f.denied_human_actions.add((f.escalation, "approval:decide"))
    elif change == "disabled":
        f.people[f.primary] = replace(f.people[f.primary], status="disabled")
    elif change == "manifest":
        task.input_manifest = {**task.input_manifest, "approver_principal_id": str(uuid4())}
        task.input_digest = payload_checksum(task.input_manifest)
        next(
            a for a in f.rows[EvaluationCaseTask] if a.task_id == task.id
        ).input_digest = task.input_digest
    if change == "none":
        await qualifier.require_current(dispatch)
        await assembled_task_start_source(cast(AsyncSession, f), task, f.release_row)
    else:
        with pytest.raises((InvalidMutation, AuthorizationDenied)):
            await qualifier.require_current(dispatch)


async def test_run_query_reconstructs_all_original_human_bound_task_digests() -> None:
    f = HumanAssignmentQueryFixture()
    created = await f.writer.create(f.subject, f.request_run, "read-human-assignment")
    result = await f.query_service.get(f.subject, created.run_id)
    assert result.human_approval == f.assignment and result.assessment == "not_scored"
    for offset in (0, 60, 120):
        page = await f.query_service.cases(f.subject, created.run_id, offset=offset, limit=60)
        assert len(page.items) == 60 and all(item.input_matches_assignment for item in page.items)


async def test_changing_run_humans_even_with_new_run_checksum_cannot_rewrite_original_tasks() -> (
    None
):
    f = HumanAssignmentQueryFixture()
    created = await f.writer.create(f.subject, f.request_run, "unchanged-human-assignment")
    row = f.rows[EvaluationRun][0]
    row.snapshot = {**row.snapshot, "human_approval": {"approver_principal_id": str(f.escalation)}}
    row.checksum = payload_checksum(row.snapshot)
    with pytest.raises(InvalidMutation):
        await f.query_service.get(f.subject, created.run_id)
    assert f.task_reads == 0


async def test_late_permission_version_change_rolls_back_unauditable_assignment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = HumanAssignmentFixture()
    original = f.authorize

    async def changed(**values: object):  # type: ignore[no-untyped-def]
        context, decision = await original(**values)
        if f.flushes >= 6:
            decision = replace(decision, policy_versions=("synthetic:2",))
        return context, decision

    monkeypatch.setattr(f, "authorize", changed)
    with pytest.raises(InvalidMutation, match="authorization changed"):
        await f.writer.create(f.subject, f.request_run, "policy-revision-changed")
    assert not f.rows.get(Task) and not f.rows.get(AuditEvent) and not f.rows.get(OutboxEvent)
