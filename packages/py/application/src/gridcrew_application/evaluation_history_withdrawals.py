"""Match completed requester withdrawals to the exact original Temporal messages."""

import base64
from dataclasses import dataclass

from gridcrew_contracts.evaluation_history_members import NativeHistoryMemberInventory
from gridcrew_contracts.evaluation_native import EvaluationNativeRun
from gridcrew_contracts.evaluation_preparations import HistoricalTaskWithdrawal
from gridcrew_contracts.task_commands import CommandProcessingResult, TaskLifecycleCommandMessage
from temporalio.api.common.v1 import Payloads
from temporalio.api.history.v1 import HistoryEvent
from temporalio.contrib.pydantic import pydantic_data_converter

from gridcrew_application import InvalidMutation

CANCEL_ACTIVITY = "gridcrew.execution.task.request_cancel.v1"


@dataclass(frozen=True, slots=True)
class WithdrawalEvent:
    source: HistoricalTaskWithdrawal
    # Only these fields were independently checked below. Worker identity and
    # tracing headers still require the normal sealed runtime sources.
    fields: tuple[str, ...] = ()
    carrier: str | None = None
    value: TaskLifecycleCommandMessage | CommandProcessingResult | None = None


def withdrawal_events(
    run: EvaluationNativeRun,
    inventory: NativeHistoryMemberInventory,
    originals: tuple[HistoricalTaskWithdrawal, ...],
) -> dict[int, WithdrawalEvent]:
    selected = [w for w in originals if w.native_run_id == run.target.run_id]
    if not selected or run.status != "canceled":
        return {}
    events = {
        e.event_id: HistoryEvent.FromString(base64.b64decode(e.raw_event_base64, validate=True))
        for e in inventory.events
    }
    result: dict[int, WithdrawalEvent] = {}
    target = run.target
    for w in selected:
        if (
            w.scope.tenant_id,
            w.scope.organization_id,
            w.scope.workspace_id,
            w.task_id,
            w.workflow_id,
            w.run_generation,
        ) != (
            target.tenant_id,
            target.organization_id,
            target.workspace_id,
            target.task_id,
            target.workflow_id,
            target.run_generation,
        ):
            raise InvalidMutation("Withdrawal belongs to a different original Task Run")
        command = str(w.command_id)
        message, outcome = w.message(), w.result()
        encode = pydantic_data_converter.payload_converter.to_payloads
        request_wire, response_wire = (
            Payloads(payloads=encode([message])),
            Payloads(payloads=encode([outcome])),
        )
        accepted = []
        scheduled = []
        for e in events.values():
            if e.HasField("workflow_execution_update_accepted_event_attributes"):
                a = e.workflow_execution_update_accepted_event_attributes
                sequence = events.get(a.accepted_request_sequencing_event_id)
                if (
                    a.protocol_instance_id == a.accepted_request.meta.update_id == command
                    and a.accepted_request_message_id == command + "/request"
                    and a.accepted_request.input.name == "request_cancel"
                    and a.accepted_request.input.args == request_wire
                    and sequence is not None
                    and sequence.event_id < e.event_id
                    and sequence.HasField("workflow_task_scheduled_event_attributes")
                ):
                    accepted.append(e.event_id)
            elif e.HasField("activity_task_scheduled_event_attributes"):
                activity = e.activity_task_scheduled_event_attributes
                if (
                    activity.activity_type.name == CANCEL_ACTIVITY
                    and activity.task_queue.name == "gridcrew.execution.control.v1"
                    and activity.input == request_wire
                ):
                    scheduled.append(e.event_id)
        if len(accepted) != 1 or len(scheduled) != 1:
            continue
        ack, schedule = accepted[0], scheduled[0]
        cause = events.get(w.cancel_event_id)
        issuing_wft = events.get(
            events[
                schedule
            ].activity_task_scheduled_event_attributes.workflow_task_completed_event_id
        )
        if (
            not ack < schedule < w.cancel_event_id
            or cause is None
            or not cause.HasField("workflow_execution_cancel_requested_event_attributes")
            or issuing_wft is None
            or issuing_wft.event_id >= ack
            or not issuing_wft.HasField("workflow_task_completed_event_attributes")
        ):
            continue
        cancel = cause.workflow_execution_cancel_requested_event_attributes
        if cancel.cause != cancel.identity or cancel.identity != "gridcrew-command:" + command:
            continue
        completed = []
        updates = []
        for e in events.values():
            if e.HasField("activity_task_completed_event_attributes"):
                activity_result = e.activity_task_completed_event_attributes
                start = events.get(activity_result.started_event_id)
                if (
                    activity_result.scheduled_event_id == schedule
                    and activity_result.result == response_wire
                    and start is not None
                    and schedule < start.event_id < e.event_id
                    and start.HasField("activity_task_started_event_attributes")
                    and start.activity_task_started_event_attributes.scheduled_event_id == schedule
                ):
                    completed.append(e.event_id)
            elif e.HasField("workflow_execution_update_completed_event_attributes"):
                update = e.workflow_execution_update_completed_event_attributes
                if (
                    update.accepted_event_id == ack
                    and update.meta.update_id == command
                    and update.outcome.HasField("success")
                    and update.outcome.success == response_wire
                ):
                    updates.append(e.event_id)
        if (
            len(completed) != 1
            or len(updates) != 1
            or not w.cancel_event_id < completed[0] < updates[0]
        ):
            continue
        bindings = {
            ack: WithdrawalEvent(
                w,
                (
                    "protocol_instance_id",
                    "accepted_request_message_id",
                    "accepted_request_sequencing_event_id",
                    "Meta.update_id",
                    "Input.name",
                ),
                "temporal.api.update.v1.Input.args",
                message,
            ),
            schedule: WithdrawalEvent(
                w,
                carrier="temporal.api.history.v1.ActivityTaskScheduledEventAttributes.input",
                value=message,
            ),
            w.cancel_event_id: WithdrawalEvent(
                w,
                (
                    "WorkflowExecutionCancelRequestedEventAttributes.cause",
                    "WorkflowExecutionCancelRequestedEventAttributes.identity",
                ),
            ),
            completed[0]: WithdrawalEvent(
                w,
                carrier="temporal.api.history.v1.ActivityTaskCompletedEventAttributes.result",
                value=outcome,
            ),
            updates[0]: WithdrawalEvent(
                w,
                ("accepted_event_id", "Meta.update_id"),
                "temporal.api.update.v1.Outcome.success",
                outcome,
            ),
        }
        last = events.get(run.event_count)
        if last and last.HasField("workflow_execution_canceled_event_attributes"):
            end = last.workflow_execution_canceled_event_attributes
            closing = events.get(end.workflow_task_completed_event_id)
            if (
                not end.HasField("details")
                and closing is not None
                and updates[0] < last.event_id
                and closing.HasField("workflow_task_completed_event_attributes")
                and closing.event_id < last.event_id
            ):
                bindings[last.event_id] = WithdrawalEvent(w)
        if result.keys() & bindings.keys():
            raise InvalidMutation("Withdrawal history has multiple original owners")
        result.update(bindings)
    return result
