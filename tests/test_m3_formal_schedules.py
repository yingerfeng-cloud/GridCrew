"""Formal revision software facts and rejection paths, not execution acceptance."""

from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application import (
    AuthorizationDenied,
    IdempotencyConflict,
    InvalidMutation,
    ResourceConflict,
)
from gridcrew_application.policy import Action
from gridcrew_contracts.employee_activations import DisableEmployeeRequest
from gridcrew_contracts.formal_schedules import ReviseFormalScheduleRequest
from gridcrew_contracts.schedules import FormalScheduleTaskTemplate
from gridcrew_persistence.formal_schedule_models import FormalScheduleRevisionBinding
from gridcrew_persistence.formal_schedule_sources import read_formal_schedule_revision
from gridcrew_persistence.models import (
    AuditEvent,
    OutboxEvent,
    Principal,
    ScheduleBinding,
    ScheduleRevision,
    ServiceIdentity,
    Task,
    TemporalDispatchRecord,
    TenantMembership,
    WorkspaceMembership,
)
from gridcrew_persistence.schedules import SqlScheduleStore
from sqlalchemy import delete, func, select, update

from tests.fixtures.m3_formal_schedules import FormalScheduleFixture


def counts(f: FormalScheduleFixture) -> dict[str, int]:
    models = (
        ScheduleBinding,
        ScheduleRevision,
        FormalScheduleRevisionBinding,
        Task,
        TemporalDispatchRecord,
        AuditEvent,
        OutboxEvent,
    )
    with f.sql.engine.connect() as db:
        return {
            m.__tablename__: db.execute(select(func.count()).select_from(m)).scalar_one()
            for m in models
        }


def acknowledge_port(f: FormalScheduleFixture, command_id: Any) -> None:
    """Explicit already-acknowledged control source vector; never a native RPC."""
    with f.sql.engine.begin() as db:
        db.execute(
            update(TemporalDispatchRecord)
            .where(TemporalDispatchRecord.command_id == command_id)
            .values(status="acknowledged")
        )


async def test_create_commits_one_paused_revision_and_replays_original_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FormalScheduleFixture(monkeypatch)
    await f.activate()
    request = await f.schedule_request()
    before = counts(f)
    receipt = await f.schedules.create(f.subject, request, "schedule-create")
    assert receipt.document.request == request.task
    assert receipt.document.service_principal_id == f.scheduler
    assert receipt.control.status == "pending" and receipt.document.revision == 1
    after = counts(f)
    assert {k: after[k] - before[k] for k in before} == {
        "schedule_bindings": 1,
        "schedule_revisions": 1,
        "formal_schedule_revision_bindings": 1,
        "tasks": 0,
        "temporal_dispatch_records": 1,
        "audit_events": 1,
        "outbox_events": 1,
    }
    async with f.sessions() as session:
        doc = await read_formal_schedule_revision(
            session, f.subject.tenant_id, receipt.document.schedule_id, 1
        )
        binding = await session.get(ScheduleBinding, doc.schedule_id)
        assert binding is not None
        assert binding.status == "paused" and binding.current_revision == 1
    assert doc == receipt.document
    replay = await f.schedules.create(f.subject, request, "schedule-create")
    assert replay == receipt and counts(f) == after
    with pytest.raises(IdempotencyConflict):
        await f.schedules.create(
            f.subject,
            request.model_copy(
                update={
                    "task": request.task.model_copy(update={"reason": "different original reason"})
                }
            ),
            "schedule-create",
        )
    with pytest.raises(IdempotencyConflict):
        await f.schedules.create(
            replace(f.subject, principal_id=f.scheduler), request, "schedule-create"
        )


async def test_old_schedule_remains_original_after_gray_and_revision_stays_pending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FormalScheduleFixture(monkeypatch)
    await f.activate()
    request = await f.schedule_request()
    first = await f.schedules.create(f.subject, request, "schedule-before-gray")
    acknowledge_port(f, first.control.command_id)
    switch = await f.activation_request(spaces=(f.spaces[0],), left=False)
    await f.governance.change(
        f.subject, f.employee, "rollout", switch, expected_version=2, key="schedule-gray"
    )
    replay = await f.schedules.create(f.subject, request, "schedule-before-gray")
    assert replay.document == first.document and replay.control.status == "acknowledged"
    qualified = await f.qualification.get_release_qualification(
        f.subject.tenant_id,
        request.task.employee_release_id,
        workspace_id=f.spaces[0],
        schedule_id=first.document.schedule_id,
        schedule_revision=1,
    )
    assert qualified is not None and qualified.facts.activated_workspace_id == f.spaces[0]
    with pytest.raises(ResourceConflict):
        await f.schedules.create(
            f.subject,
            request.model_copy(
                update={
                    "task": request.task.model_copy(update={"business_key": "stale-other-schedule"})
                }
            ),
            "schedule-stale-selection",
        )
    current = await f.formal_request(key=request.task.business_key)
    second = await f.schedules.revise(
        f.subject,
        first.document.schedule_id,
        ReviseFormalScheduleRequest(expected_version=1, spec=request.spec, task=current),
        "schedule-revise",
    )
    assert (
        second.document.revision == 2
        and second.document.request.employee_release_id == current.employee_release_id
    )
    assert second.control.status == "pending"
    async with f.sessions() as session:
        binding = await session.get(ScheduleBinding, first.document.schedule_id)
        assert binding is not None
        assert (
            binding.current_revision == 1
            and binding.employee_release_id == request.task.employee_release_id
        )
        assert (
            await read_formal_schedule_revision(session, f.subject.tenant_id, binding.id, 1)
            == first.document
        )
        assert (
            await read_formal_schedule_revision(session, f.subject.tenant_id, binding.id, 2)
            == second.document
        )
    template = await SqlScheduleStore(f.sessions).get_revision_template(
        f.subject.tenant_id, first.document.schedule_id, 1
    )
    assert isinstance(template, FormalScheduleTaskTemplate) and template.task == request.task


@pytest.mark.parametrize(
    "actor,action",
    [
        ("manager", "schedule:manage"),
        ("manager", "artifact:download"),
        ("service", "task:create"),
        ("service", "artifact:download"),
        ("service", "employee_release:read"),
        ("service", "digital_employee:read"),
    ],
)
async def test_every_current_scoped_permission_is_required_before_writes(
    monkeypatch: pytest.MonkeyPatch, actor: str, action: str
) -> None:
    f = FormalScheduleFixture(monkeypatch)
    await f.activate()
    request = await f.schedule_request()
    f.denied_by_actor[f.subject.principal_id if actor == "manager" else f.scheduler] = {action}
    before = counts(f)
    with pytest.raises(AuthorizationDenied):
        await f.schedules.create(f.subject, request, "schedule-denied")
    assert counts(f) == before


@pytest.mark.parametrize(
    "model,field",
    [
        (Principal, "id"),
        (ServiceIdentity, "principal_id"),
        (TenantMembership, "principal_id"),
        (WorkspaceMembership, "principal_id"),
    ],
)
async def test_active_real_service_and_memberships_are_required(
    monkeypatch: pytest.MonkeyPatch, model: Any, field: str
) -> None:
    f = FormalScheduleFixture(monkeypatch)
    await f.activate()
    request = await f.schedule_request()
    with f.sql.engine.begin() as db:
        db.execute(
            update(model).where(getattr(model, field) == f.scheduler).values(status="inactive")
        )
    before = counts(f)
    with pytest.raises(ResourceConflict):
        await f.schedules.create(f.subject, request, "schedule-inactive")
    assert counts(f) == before


async def test_final_authority_change_and_audit_failure_roll_back_every_fact(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FormalScheduleFixture(monkeypatch)
    await f.activate()
    request = await f.schedule_request()
    verify = f.formal.qualify_selection
    calls = 0

    async def revoke(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 3:
            f.denied_by_actor[f.scheduler] = {"task:create"}
        return await verify(*args, **kwargs)

    monkeypatch.setattr(f.formal, "qualify_selection", revoke)
    before = counts(f)
    with pytest.raises(AuthorizationDenied):
        await f.schedules.create(f.subject, request, "schedule-final-denial")
    assert counts(f) == before
    f.denied_by_actor.clear()
    monkeypatch.setattr(f.formal, "qualify_selection", verify)

    async def fail_audit(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("Explicit Audit/Outbox write failure")

    monkeypatch.setattr("gridcrew_persistence.formal_schedules.append_change", fail_audit)
    with pytest.raises(RuntimeError, match="Audit/Outbox"):
        await f.schedules.create(f.subject, request, "schedule-audit-failure")
    assert counts(f) == before


@pytest.mark.parametrize(
    "corruption", ["pin", "template", "spec", "command", "audit", "outbox", "activation"]
)
async def test_historical_reader_rejects_missing_or_modified_original_sources(
    monkeypatch: pytest.MonkeyPatch, corruption: str
) -> None:
    f = FormalScheduleFixture(monkeypatch)
    await f.activate()
    receipt = await f.schedules.create(f.subject, await f.schedule_request(), "schedule-corrupt")
    schedule, tenant = receipt.document.schedule_id, f.subject.tenant_id
    with f.sql.engine.begin() as db:
        if corruption == "pin":
            db.execute(
                update(FormalScheduleRevisionBinding)
                .where(FormalScheduleRevisionBinding.schedule_id == schedule)
                .values(checksum="a" * 64)
            )
        elif corruption in {"template", "spec"}:
            db.execute(
                update(ScheduleRevision)
                .where(ScheduleRevision.schedule_id == schedule)
                .values(**({"input_manifest": {}} if corruption == "template" else {"spec": {}}))
            )
        elif corruption == "command":
            db.execute(
                update(TemporalDispatchRecord)
                .where(TemporalDispatchRecord.command_id == receipt.control.command_id)
                .values(payload_hash="a" * 64)
            )
        elif corruption == "audit":
            db.execute(delete(AuditEvent).where(AuditEvent.object_id == schedule))
        elif corruption == "outbox":
            db.execute(delete(OutboxEvent).where(OutboxEvent.aggregate_id == schedule))
        else:
            from gridcrew_persistence.assembly_models import EmployeeActivationEvent

            db.execute(
                delete(EmployeeActivationEvent).where(
                    EmployeeActivationEvent.id == receipt.document.activation_event_id
                )
            )
    async with f.sessions() as session:
        with pytest.raises(InvalidMutation):
            await read_formal_schedule_revision(session, tenant, schedule, 1)


async def test_history_survives_disable_but_does_not_grant_execution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FormalScheduleFixture(monkeypatch)
    await f.activate()
    request = await f.schedule_request()
    receipt = await f.schedules.create(f.subject, request, "schedule-history")
    await f.governance.change(
        f.subject,
        f.employee,
        "disable",
        DisableEmployeeRequest(reason="合成停用验证"),
        expected_version=2,
        key="schedule-disable",
    )
    async with f.sessions() as session:
        assert (
            await read_formal_schedule_revision(
                session, f.subject.tenant_id, receipt.document.schedule_id, 1
            )
            == receipt.document
        )
    qualified = await f.qualification.get_release_qualification(
        f.subject.tenant_id,
        request.task.employee_release_id,
        workspace_id=f.spaces[0],
        schedule_id=receipt.document.schedule_id,
        schedule_revision=1,
    )
    assert qualified is None or qualified.facts.activated_workspace_id is None


async def test_manager_needs_schedule_management_without_task_create(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FormalScheduleFixture(monkeypatch)
    await f.activate()
    f.denied_by_actor[f.subject.principal_id] = {Action.TASK_CREATE.value}
    receipt = await f.schedules.create(f.subject, await f.schedule_request(), "schedule-manager")
    assert receipt.document.requested_by == f.subject.principal_id


async def test_unresolved_control_stale_version_and_changed_scope_do_not_add_revisions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FormalScheduleFixture(monkeypatch)
    await f.activate()
    request = await f.schedule_request()
    first = await f.schedules.create(f.subject, request, "revision-source")
    schedule = first.document.schedule_id
    revision = ReviseFormalScheduleRequest(expected_version=1, spec=request.spec, task=request.task)
    before = counts(f)
    with pytest.raises(ResourceConflict, match="unresolved"):
        await f.schedules.revise(f.subject, schedule, revision, "revision-unresolved")
    assert counts(f) == before
    acknowledge_port(f, first.control.command_id)
    with pytest.raises(ResourceConflict, match="version"):
        await f.schedules.revise(
            f.subject,
            schedule,
            revision.model_copy(update={"expected_version": 2}),
            "revision-stale",
        )
    for name, value in (
        ("business_key", "another-business-key"),
        ("workspace_id", f.spaces[1]),
        ("employee_id", uuid4()),
    ):
        with pytest.raises(InvalidMutation, match="preserve"):
            await f.schedules.revise(
                f.subject,
                schedule,
                revision.model_copy(update={"task": request.task.model_copy(update={name: value})}),
                "revision-changed-" + name,
            )
    assert counts(f) == before
    revised = await f.schedules.revise(f.subject, schedule, revision, "revision-original")
    after = counts(f)
    assert await f.schedules.revise(f.subject, schedule, revision, "revision-original") == revised
    assert counts(f) == after


async def test_receipt_replay_requires_current_management_and_source_read_permissions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FormalScheduleFixture(monkeypatch)
    await f.activate()
    request = await f.schedule_request()
    await f.schedules.create(f.subject, request, "history-current-read")
    before = counts(f)
    for action in ("schedule:manage", "schedule:read", "artifact:read", "employee_release:read"):
        f.denied_by_actor[f.subject.principal_id] = {action}
        with pytest.raises(AuthorizationDenied):
            await f.schedules.create(f.subject, request, "history-current-read")
    assert counts(f) == before


async def test_worker_cannot_route_formal_template_through_legacy_task_creation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gridcrew_contracts import StartScheduleOccurrenceInput
    from gridcrew_persistence.tasks import SqlTaskStore
    from gridcrew_worker_tool.schedule_activities import ScheduleControlActivities
    from temporalio.client import Client
    from temporalio.exceptions import ApplicationError

    f = FormalScheduleFixture(monkeypatch)
    await f.activate()
    receipt = await f.schedules.create(f.subject, await f.schedule_request(), "not-yet-dispatched")
    before = counts(f)
    workflow_id, run_id = "formal-schedule-source-wrapper", str(uuid4())

    class NeverNativeClient:
        calls = 0

        def get_workflow_handle(self, *args: object, **kwargs: object) -> None:
            self.calls += 1
            raise AssertionError(
                "Formal source must stop before native I/O and legacy Task creation"
            )

    client = NeverNativeClient()
    monkeypatch.setattr(
        "gridcrew_worker_tool.schedule_activities.activity.info",
        lambda: SimpleNamespace(workflow_id=workflow_id, workflow_run_id=run_id),
    )
    monkeypatch.setattr(
        "gridcrew_worker_tool.schedule_activities.activity.heartbeat", lambda *a: None
    )
    activities = ScheduleControlActivities(
        SqlScheduleStore(f.sessions), SqlTaskStore(f.sessions), f.tasks, cast(Client, client)
    )
    with pytest.raises(ApplicationError) as error:
        await activities.start_occurrence(
            StartScheduleOccurrenceInput(
                schema_version=2,
                tenant_id=f.subject.tenant_id,
                schedule_id=receipt.document.schedule_id,
                revision=1,
                workflow_id=workflow_id,
                run_id=run_id,
            )
        )
    assert error.value.non_retryable and error.value.type == "InvalidMutation"
    assert client.calls == 0 and counts(f) == before


@pytest.mark.parametrize(
    "keys",
    [
        {"schedule_revision": 1},
        {"schedule_id": uuid4()},
        {"schedule_id": uuid4(), "schedule_revision": True},
        {"schedule_id": uuid4(), "schedule_revision": 0},
        {"schedule_id": uuid4(), "schedule_revision": 1, "task_id": uuid4()},
    ],
)
async def test_release_qualification_requires_one_exact_unambiguous_source(
    monkeypatch: pytest.MonkeyPatch,
    keys: dict[str, Any],
) -> None:
    f = FormalScheduleFixture(monkeypatch)
    await f.activate()
    request = await f.schedule_request()
    with pytest.raises(InvalidMutation):
        await f.qualification.get_release_qualification(
            f.subject.tenant_id, request.task.employee_release_id, workspace_id=f.spaces[0], **keys
        )


async def test_task_and_schedule_keep_the_same_tenant_idempotency_namespace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FormalScheduleFixture(monkeypatch)
    await f.activate()
    request = await f.schedule_request()
    await f.formal.create(
        f.subject,
        request.task.model_copy(update={"business_key": "original-task"}),
        "shared-task-key",
    )
    before = counts(f)
    with pytest.raises(IdempotencyConflict):
        await f.schedules.create(f.subject, request, "shared-task-key")
    assert counts(f) == before
    await f.schedules.create(f.subject, request, "shared-schedule-key")
    before = counts(f)
    with pytest.raises(IdempotencyConflict):
        await f.formal.create(
            f.subject,
            request.task.model_copy(update={"business_key": "other-task"}),
            "shared-schedule-key",
        )
    assert counts(f) == before
