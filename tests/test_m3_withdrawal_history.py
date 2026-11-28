from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_history_steps import checked_human_plan_paths
from gridcrew_application.evaluation_history_withdrawals import CANCEL_ACTIVITY, withdrawal_events
from gridcrew_persistence.evaluation_preparation_sources import _input_openings
from gridcrew_persistence.evaluation_task_withdrawals import original_withdrawal
from gridcrew_persistence.models import (
    CommandReceipt,
    InputRequest,
    Task,
    TaskCommand,
    TemporalDispatchRecord,
)
from gridcrew_persistence.task_commands import _digest
from gridcrew_temporal_workflows.evaluation_history_wire import TemporalHistoryWire
from temporalio.api.enums.v1 import EventType
from temporalio.api.history.v1 import HistoryEvent
from temporalio.contrib.pydantic import pydantic_data_converter

from tests.fixtures.m3_task_input_opening import InputOpeningFixture
from tests.test_m3_history_members import observe, target


async def test_human_opening_is_reconstructed_from_the_checked_plan_and_original_input_row() -> (
    None
):
    f = await InputOpeningFixture().initialize("expected_size_bytes")
    opened = await f.opener.open(f.open_request)
    start = cast(
        Any,
        SimpleNamespace(
            request=f.open_request,
            requester_principal_id=opened.assignee_principal_id,
            row_checksum="a" * 64,
        ),
    )
    plan = cast(
        Any,
        SimpleNamespace(
            document=SimpleNamespace(request=f.decision, result=f.plan, binding=f.binding),
            row_checksum="b" * 64,
        ),
    )
    originals = await _input_openings(cast(Any, f), f.task, start, (plan,))
    assert len(originals) == 1 and originals[0].request == f.open_request
    f.rows[InputRequest][0].schema = {"profile": "foreign"}
    with pytest.raises(InvalidMutation, match="Human input"):
        await _input_openings(cast(Any, f), f.task, start, (plan,))


async def test_model_step_names_require_an_independently_checked_plan_and_public_field_names() -> (
    None
):
    f = await InputOpeningFixture().initialize("expected_size_bytes")
    step = f.plan.steps[0].model_copy(update={"step_key": "verify_file"})
    assert f.plan.input_requirements
    requirement = f.plan.input_requirements[0].model_copy(update={"step_key": "verify_file"})
    plan = f.plan.model_copy(update={"steps": (step,), "input_requirements": (requirement,)})
    original = SimpleNamespace(
        reference=plan.decision,
        agrees_with_recorded=True,
        recheck_result="checked_candidate",
        disposition="request_input",
        selected_skill=step.capability,
        input_requirements=plan.input_requirements,
    )
    decisions = cast(Any, SimpleNamespace(decisions=(original,)))
    assert checked_human_plan_paths(plan, decisions) == {
        ("steps", 0, "step_key"),
        ("input_requirements", 0, "parameter"),
        ("input_requirements", 0, "step_key"),
    }
    private = plan.model_copy(
        update={"steps": (step.model_copy(update={"step_key": "private_hint"}),)}
    )
    assert not checked_human_plan_paths(private, decisions)
    original.agrees_with_recorded = False
    assert not checked_human_plan_paths(plan, decisions)


def originals() -> tuple[Task, TaskCommand, TemporalDispatchRecord, list[CommandReceipt]]:
    owner = target()
    task = Task(
        id=owner.task_id,
        tenant_id=owner.tenant_id,
        organization_id=owner.organization_id,
        workspace_id=owner.workspace_id,
    )
    command = TaskCommand(
        command_id=UUID(int=9),
        task_id=task.id,
        tenant_id=task.tenant_id,
        actor_id=UUID(int=17),
        organization_id=task.organization_id,
        workspace_id=task.workspace_id,
        command_type="cancel",
        schema_version=1,
        correlation_id="correlation",
        trace_id="trace",
        payload={"reason": "private original reason", "expected_projection_version": 1},
    )
    command.payload_hash = _digest(
        {
            "task_id": str(task.id),
            "organization_id": str(task.organization_id),
            "workspace_id": str(task.workspace_id),
            "command_id": str(command.command_id),
            "actor_id": str(command.actor_id),
            "command_type": "cancel",
            "payload": command.payload,
        }
    )
    payload = dict(
        schema_version=1,
        kind="cancel",
        tenant_id=str(task.tenant_id),
        task_id=str(task.id),
        command_id=str(command.command_id),
        workflow_id=owner.workflow_id,
        run_id=owner.run_id,
        correlation_id=command.correlation_id,
        trace_id=command.trace_id,
    )
    dispatch = TemporalDispatchRecord(
        id=UUID(int=18),
        tenant_id=task.tenant_id,
        target_id=task.id,
        command_id=command.command_id,
        actor_id=command.actor_id,
        kind="update",
        status="acknowledged",
        temporal_request_id=str(command.command_id),
        payload=payload,
        payload_hash=_digest(payload),
    )
    now = datetime(2026, 1, 1, tzinfo=UTC)
    receipts = [
        CommandReceipt(
            tenant_id=task.tenant_id,
            command_id=command.command_id,
            run_id=owner.run_id,
            run_generation=1,
            receipt_sequence=i,
            phase=phase,
            result_code=code,
            result_summary={"run_id": owner.run_id, "cancel_event_id": 7} if i == 3 else {},
            accepted_at=now if i >= 2 else None,
            completed_at=now if i == 3 else None,
            source_event_id=(
                f"command:persisted:{task.tenant_id}:{command.command_id}"
                if i == 1
                else f"lifecycle:{command.command_id}:{phase}:{i}"
            ),
        )
        for i, (phase, code) in enumerate(
            (
                ("persisted", None),
                ("accepted", "command_accepted"),
                ("completed", "cancel_requested"),
            ),
            1,
        )
    ]
    return task, command, dispatch, receipts


@pytest.mark.parametrize(
    "change",
    [
        "actor",
        "dispatch_digest",
        "task",
        "generation",
        "sequence",
        "scope",
        "command_digest",
        "event",
        "run",
        "receipt",
    ],
)
def test_foreign_or_changed_rows_cannot_prove_a_withdrawal(change: str) -> None:
    task, command, dispatch, receipts = originals()
    if change == "actor":
        dispatch.actor_id = UUID(int=20)
    elif change == "dispatch_digest":
        dispatch.payload_hash = "b" * 64
    elif change == "task":
        dispatch.target_id = UUID(int=20)
    elif change == "generation":
        receipts[-1].run_generation = 2
    elif change == "sequence":
        receipts.pop(1)
    elif change == "scope":
        command.workspace_id = UUID(int=20)
    elif change == "command_digest":
        command.payload["reason"] = "changed"
    elif change == "event":
        receipts[-1].result_summary["cancel_event_id"] = True
    elif change == "run":
        dispatch.acknowledged_run_id = "other-run"
    else:
        receipts[-1].source_event_id = "unrelated-receipt"
    with pytest.raises(InvalidMutation):
        original_withdrawal(task, target(), command, dispatch, receipts)


@pytest.mark.parametrize("damage", [None, "foreign", "activity", "link", "extra", "unknown"])
def test_cancel_requires_exact_request_result_and_native_event_links(damage: str | None) -> None:
    task, cmd, dispatch, receipts = originals()
    w = original_withdrawal(task, target(), cmd, dispatch, receipts)
    assert "private original reason" not in w.model_dump_json()
    messages = (
        "workflow_execution_started",
        "workflow_task_scheduled",
        "workflow_task_started",
        "workflow_task_completed",
        "workflow_execution_update_accepted",
        "activity_task_scheduled",
        "workflow_execution_cancel_requested",
        "activity_task_started",
        "activity_task_completed",
        "workflow_execution_update_completed",
        "workflow_task_completed",
        "workflow_execution_canceled",
    )
    events = []
    for i, kind in enumerate(messages, 1):
        event = HistoryEvent(event_id=i, event_type=EventType.Value("EVENT_TYPE_" + kind.upper()))
        getattr(event, kind + "_event_attributes").SetInParent()
        events.append(event)
    request = pydantic_data_converter.payload_converter.to_payloads([w.message()])
    response = pydantic_data_converter.payload_converter.to_payloads([w.result()])
    accepted = events[4].workflow_execution_update_accepted_event_attributes
    accepted.protocol_instance_id = accepted.accepted_request.meta.update_id = str(w.command_id)
    accepted.accepted_request_message_id = str(w.command_id) + "/request"
    accepted.accepted_request_sequencing_event_id = 2
    accepted.accepted_request.input.name = "request_cancel"
    accepted.accepted_request.input.args.payloads.extend(request)
    activity = events[5].activity_task_scheduled_event_attributes
    activity.activity_type.name, activity.task_queue.name = (
        CANCEL_ACTIVITY,
        "gridcrew.execution.control.v1",
    )
    activity.workflow_task_completed_event_id = 4
    activity.input.payloads.extend(request)
    cause = events[6].workflow_execution_cancel_requested_event_attributes
    cause.cause = cause.identity = "gridcrew-command:" + str(w.command_id)
    events[7].activity_task_started_event_attributes.scheduled_event_id = 6
    completed = events[8].activity_task_completed_event_attributes
    completed.scheduled_event_id, completed.started_event_id = 6, 8
    completed.result.payloads.extend(response)
    update = events[9].workflow_execution_update_completed_event_attributes
    update.meta.update_id, update.accepted_event_id = str(w.command_id), 5
    update.outcome.success.payloads.extend(response)
    events[-1].workflow_execution_canceled_event_attributes.workflow_task_completed_event_id = 11
    if damage == "foreign":
        accepted.accepted_request.meta.update_id = str(UUID(int=20))
    elif damage == "activity":
        activity.input.payloads[0].data += b" "
    elif damage == "link":
        update.accepted_event_id = 3
    elif damage == "extra":
        update.outcome.success.payloads[0].metadata["extra"] = b"private"
    native = cast(Any, SimpleNamespace(target=target(), status="canceled", event_count=len(events)))
    proven = withdrawal_events(
        native,
        observe(events),
        () if damage == "unknown" else (w,),
        wire=TemporalHistoryWire(),
    )
    assert set(proven) == ({5, 6, 7, 9, 10, 12} if damage is None else set())
